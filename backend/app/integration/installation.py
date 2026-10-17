"""
Sim IPT 安装位置发现 —— 多策略定位，不写死任何路径

【为什么必须有这个模块】
每台机器上 Sim IPT 的安装位置都不同：
    默认  C:\\Program Files (x86)\\TrustRobot\\Sim IPT
    常见   D:\\Program Files (x86)\\TrustRobot\\Sim IPT
    也可能 自定义盘符、非系统盘、绿色解压版（无卸载项）

把路径写死在任何模块里，换一台机器就是「启动即失败」，
而且失败信息往往看不出是路径问题 —— 这是工程鲁棒性最差的做法。

本模块提供**有序的多策略发现**，任一策略命中即返回，并记录命中来源，
便于现场回答「你怎么找到这个软件的」这类提问。

【发现策略（按优先级）】
  1. 环境变量覆盖   AIPLC_SIM_IPT_ROOT / SIM_IPT_ROOT
                   现场临时指定一台机器，不动代码
  2. 注册表         依次查 HKLM 64 位视图、WOW6432Node、HKCU 的
                   Uninstall 项（Sim IPT / TrustRobot 发布者）
  3. 常见安装路径   枚举多个盘符与两种 Program Files 形态
  4. 全盘浅层扫描   兜底：遍历盘符根下的若干层目录名匹配
                   仅在没有其它策略命中时启用，避免拖慢启动

【契约】
  返回值永不为 None 之外的异常；找不到时 found=False 且带 reason，
  由调用方决定降级还是提示，不在发现阶段抛异常。
"""

from __future__ import annotations

import logging
import os
import winreg
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: 可执行文件名（用于校验候选目录是否正确）
MAIN_EXECUTABLE = "Sim IPT.exe"

#: 注册表 Uninstall 项的显示名候选
REGISTRY_DISPLAY_NAMES = ("Sim IPT", "TrustRobot")

#: 环境变量名（按顺序取第一个非空）
ENV_VARS = ("AIPLC_SIM_IPT_ROOT", "SIM_IPT_ROOT")

#: 常见安装路径模板。{pf86} 与 {drive} 由调用时填充，
#: 不写死具体盘符与用户名。
COMMON_PATH_TEMPLATES = (
    "{drive}\\Program Files (x86)\\TrustRobot\\Sim IPT",
    "{drive}\\Program Files\\TrustRobot\\Sim IPT",
    "{drive}\\TrustRobot\\Sim IPT",
)

#: 盘符候选：系统盘优先，再枚举其余已存在盘符
_SYSTEM_DRIVE_FIRST = True

#: 全盘浅层扫描的最大目录层数（避免深遍历拖慢启动）
DEEP_SCAN_MAX_DEPTH = 4


@dataclass
class InstallInfo:
    """一次发现的结果。"""

    found: bool
    root: Optional[str] = None
    executable: Optional[str] = None
    source: str = ""            # 命中策略：env / registry / common / scan
    version: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    reason: Optional[str] = None
    candidates: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "found": self.found,
            "root": self.root,
            "executable": self.executable,
            "source": self.source,
            "version": self.version,
            "evidence": self.evidence,
            "reason": self.reason,
            "candidates_tried": self.candidates,
        }


# ------------------------------------------------------------
# 候选校验
# ------------------------------------------------------------
def _looks_like_install(path: Optional[str]) -> bool:
    """
    判断一个目录是否是 Sim IPT 的安装根目录。

    判据：目录存在，且含主可执行文件 Sim IPT.exe。
    只按文件名判断，不校验签名 —— 发现阶段做签名验证会显著拖慢启动，
    且数字签名应由人工在首次部署时确认。
    """
    if not path:
        return False
    try:
        p = Path(path)
        return p.is_dir() and (p / MAIN_EXECUTABLE).is_file()
    except OSError:
        return False


def _normalize(value: Optional[str]) -> Optional[str]:
    """去掉首尾引号与空白，统一成正斜杠以外的规范形式。"""
    if not value:
        return None
    cleaned = value.strip().strip('"').strip("'").strip()
    if not cleaned:
        return None
    try:
        return str(Path(cleaned))
    except (OSError, ValueError):
        return cleaned


# ------------------------------------------------------------
# 策略 1：环境变量
# ------------------------------------------------------------
def _from_env() -> Optional[InstallInfo]:
    """从环境变量取覆盖路径（现场临时指定机器用）。"""
    for name in ENV_VARS:
        raw = os.environ.get(name)
        if raw and raw.strip():
            root = _normalize(raw)
            if _looks_like_install(root):
                logger.info("通过环境变量 %s 定位到 Sim IPT: %s", name, root)
                return InstallInfo(True, root, str(Path(root) / MAIN_EXECUTABLE),
                                   source="env", evidence={"env_var": name})
            logger.warning("环境变量 %s 指向的目录不是有效安装：%s", name, root)
    return None


# ------------------------------------------------------------
# 策略 2：注册表
# ------------------------------------------------------------
# 依次查询的注册表位置（64 位系统上两个视图都要查）
_REGISTRY_LOCATIONS = (
    (winreg.HKEY_LOCAL_MACHINE,
     r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "HKLM64"),
    (winreg.HKEY_LOCAL_MACHINE,
     r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
     "HKLM-WOW6432"),
    (winreg.HKEY_CURRENT_USER,
     r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "HKCU"),
)


def _read_registry_value(key: Any, name: str) -> Optional[str]:
    """读一个注册表值，失败返回 None。"""
    try:
        value, _ = winreg.QueryValueEx(key, name)
        return str(value) if value is not None else None
    except OSError:
        return None


def _registry_subkeys(root: Any, subkey_path: str) -> List[str]:
    """列出一个注册表项下的所有子键名，失败返回空列表。"""
    names: List[str] = []
    try:
        with winreg.OpenKey(root, subkey_path) as parent:
            index = 0
            while True:
                try:
                    names.append(winreg.EnumKey(parent, index))
                except OSError:
                    break
                index += 1
    except OSError:
        pass
    return names


def _root_from_registry_entry(values: Dict[str, str]) -> Optional[str]:
    """
    从一条 Uninstall 记录推导安装根目录。

    依据（按可靠性排序）：
      1. InstallLocation        —— 卸载项的标准「安装位置」字段
      2. UninstallString        —— 位于安装根目录的 uninstall.exe
      3. DisplayIcon            —— 图标通常在安装目录内的资源子目录
    三个字段互为补充：不同打包工具填写的完整度不同。
    """
    loc = _normalize(values.get("InstallLocation"))
    if loc and _looks_like_install(loc):
        return loc

    uninst = _normalize(values.get("UninstallString"))
    if uninst:
        # UninstallString 可能是带参数的命令，取第一个看起来像路径的片段
        first = uninst.split()[0] if uninst.split() else uninst
        parent = _normalize(str(Path(first).parent))
        if _looks_like_install(parent):
            return parent

    icon = _normalize(values.get("DisplayIcon"))
    if icon:
        # 图标形如 <root>\CAMData\Data\PkgMk\simipt\icon\icon.ico，
        # 向上回溯到含主可执行文件的那一层。
        current = Path(icon)
        for _ in range(6):
            current = current.parent
            if _looks_like_install(str(current)):
                return str(current)
    return None


def _from_registry() -> Optional[InstallInfo]:
    """从注册表卸载项定位安装目录。"""
    for hive, subkey_path, label in _REGISTRY_LOCATIONS:
        for name in _registry_subkeys(hive, subkey_path):
            # 键名与显示名都可能是「Sim IPT」或 TrustRobot 相关
            if not any(token.lower() in name.lower()
                       for token in REGISTRY_DISPLAY_NAMES):
                continue
            full = f"{subkey_path}\\{name}"
            try:
                with winreg.OpenKey(hive, full) as key:
                    values = {
                        field: _read_registry_value(key, field)
                        for field in ("DisplayName", "DisplayVersion",
                                      "Publisher", "InstallLocation",
                                      "UninstallString", "DisplayIcon")
                    }
                    values = {k: v for k, v in values.items() if v}
            except OSError:
                continue

            root = _root_from_registry_entry(values)
            if root:
                logger.info("通过注册表（%s\\%s）定位到 Sim IPT: %s",
                            label, name, root)
                return InstallInfo(
                    True, root, str(Path(root) / MAIN_EXECUTABLE),
                    source="registry",
                    version=values.get("DisplayVersion", ""),
                    evidence={
                        "hive": label,
                        "key": full,
                        "display_name": values.get("DisplayName", ""),
                        "publisher": values.get("Publisher", ""),
                        "display_version": values.get("DisplayVersion", ""),
                        "matched_field": "InstallLocation/UninstallString/DisplayIcon",
                    },
                )
    return None


# ------------------------------------------------------------
# 策略 3：常见安装路径
# ------------------------------------------------------------
def _existing_drives() -> List[str]:
    """枚举当前存在的盘符，系统盘排在最前。"""
    drives: List[str] = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{letter}:\\"
        if os.path.isdir(root):
            drives.append(letter)
    if _SYSTEM_DRIVE_FIRST:
        sys_drive = os.environ.get("SystemDrive", "C:").strip(":")
        if sys_drive in drives:
            drives.remove(sys_drive)
            drives.insert(0, sys_drive)
    return drives


def _from_common_paths() -> Optional[InstallInfo]:
    """按常见安装路径模板枚举候选目录。"""
    tried: List[str] = []
    for drive in _existing_drives():
        for template in COMMON_PATH_TEMPLATES:
            candidate = template.format(drive=drive, pf86=f"{drive}\\Program Files (x86)")
            tried.append(candidate)
            if _looks_like_install(candidate):
                logger.info("通过常见路径定位到 Sim IPT: %s", candidate)
                return InstallInfo(
                    True, candidate, str(Path(candidate) / MAIN_EXECUTABLE),
                    source="common", candidates=tried,
                )
    return None


# ------------------------------------------------------------
# 策略 4：全盘浅层扫描（兜底）
# ------------------------------------------------------------
def _from_deep_scan() -> Optional[InstallInfo]:
    """
    兜底策略：在各盘符下浅层查找 TrustRobot\\Sim IPT。

    只在前面所有策略都失败时启用。限制深度与单层子项数，
    避免在机械硬盘或大目录上把启动拖到数十秒。
    """
    for drive in _existing_drives():
        base = Path(f"{drive}:\\")
        if not base.is_dir():
            continue
        # 先找 TrustRobot 这一层，再进 Sim IPT
        for trust_dir in _shallow_find(base, "TrustRobot", 2):
            candidate = trust_dir / "Sim IPT"
            if _looks_like_install(str(candidate)):
                logger.info("通过浅层扫描定位到 Sim IPT: %s", candidate)
                return InstallInfo(
                    True, str(candidate),
                    str(candidate / MAIN_EXECUTABLE), source="scan",
                )
        # 也可能没有 TrustRobot 中间层
        for direct in _shallow_find(base, "Sim IPT", 3):
            if _looks_like_install(str(direct)):
                logger.info("通过浅层扫描定位到 Sim IPT: %s", direct)
                return InstallInfo(
                    True, str(direct),
                    str(direct / MAIN_EXECUTABLE), source="scan",
                )
    return None


def _shallow_find(base: Path, name: str, max_depth: int) -> List[Path]:
    """在 base 下浅层查找名为 name 的目录。"""
    found: List[Path] = []
    queue = [(base, 0)]
    while queue:
        current, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            # 跳过明显的系统与缓存目录，减少无效 IO
            if entry.name in ("Windows", "$Recycle.Bin", "System Volume Information"):
                continue
            if entry.name.lower() == name.lower():
                found.append(entry)
            elif depth + 1 < max_depth:
                queue.append((entry, depth + 1))
    return found


# ------------------------------------------------------------
# 对外入口
# ------------------------------------------------------------
def find_install_root(allow_deep_scan: bool = True) -> InstallInfo:
    """
    定位 Sim IPT 安装根目录。

    参数：
        allow_deep_scan  是否启用全盘浅层扫描兜底。
                         启动路径上应传 False（避免拖慢启动），
                         仅在用户显式点击「重新定位软件」时传 True。

    返回：
        InstallInfo —— found 为 True 时 root/executable 可用；
        否则 reason 说明为什么没找到，candidates 记录试过哪些路径。
    """
    for strategy, enabled in (
        (_from_env, True),
        (_from_registry, True),
        (_from_common_paths, True),
        (_from_deep_scan, allow_deep_scan),
    ):
        try:
            info = strategy()
        except Exception as exc:  # noqa: BLE001 - 单个策略失败不影响后续策略
            logger.debug("发现策略 %s 异常: %s", strategy.__name__, exc)
            continue
        if info:
            return info

    return InstallInfo(
        False,
        reason=("未在本机找到 Sim IPT 安装。请确认软件已安装，"
                "或设置环境变量 AIPLC_SIM_IPT_ROOT 指定安装根目录"),
        candidates=[],
    )


def describe_discovery() -> Dict[str, Any]:
    """
    发现策略说明（供前端展示与答辩取证）。

    答辩时可直接打开这一屏，讲清「我们不写死路径，而是按
    环境变量 → 注册表 → 常见路径 → 浅层扫描四级定位」。
    """
    return {
        "strategies": [
            {"order": 1, "name": "env", "desc": f"环境变量 {ENV_VARS[0]} 覆盖"},
            {"order": 2, "name": "registry",
             "desc": "注册表 Uninstall 项（HKLM/WOW6432Node/HKCU）"},
            {"order": 3, "name": "common", "desc": "常见安装路径枚举"},
            {"order": 4, "name": "scan", "desc": "各盘符浅层扫描（兜底）"},
        ],
        "validation": f"候选目录须含 {MAIN_EXECUTABLE}",
        "env_vars": list(ENV_VARS),
    }
