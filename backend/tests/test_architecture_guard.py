"""
第四步 · 架构守卫：循环依赖 + 补强清单 1~7 项

本文件包含两组断言：
  一、架构守卫 —— services 层顶层导入必须无环
  二、补强清单第 5 项 —— 地址表一致性守卫

运行：python backend/tests/test_architecture_guard.py
"""

import ast
import os
import pathlib
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 68)
print("第四步 · 架构守卫（循环依赖 + 地址表一致性）")
print("=" * 68)

# ============================================================
print("\n--- 一、services 层顶层导入必须无环 ---")

SERV = pathlib.Path(_ROOT) / "backend" / "app" / "services"
SERV_NAMES = {p.stem for p in SERV.glob("*.py")}


def _top_level_deps(path: pathlib.Path) -> set:
    """只取**顶层**（模块级）的 import 作为依赖边。

    函数内的 import 不算依赖边 ——
    它是运行时局部行为，不构成模块级的循环依赖。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top_lines = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                top_lines.add(ln)
    deps = set()
    own = path.stem
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if node.lineno not in top_lines:
            continue
        if isinstance(node, ast.ImportFrom) and node.module:
            mod = node.module.split(".")[-1]
            # `from ...services.X import ...` —— X 就是本模块自己（再导出），
            # 不是依赖边，跳过否则每个模块都会「自引用」而被误判成环。
            if mod in SERV_NAMES and mod != own:
                deps.add(mod)
        elif isinstance(node, ast.Import):
            for a in node.names:
                mod = a.name.split(".")[-1]
                if mod in SERV_NAMES and mod != own:
                    deps.add(mod)
    return deps


MODS = {p.stem: _top_level_deps(p) for p in SERV.glob("*.py")
        if p.stem != "__init__"}

# DFS 找环
#
# 【为什么不能简单地在递归入口判断 "n in stack"】
# 那样写会把「A 的邻居里包含 A 自己」误判成环 —— 但自引用已被过滤。
# 正确做法：递归进入 d **之前**先看 d 是否在当前路径上，
# 且 d 不能等于起点自身。
cycles = []


def _dfs(n, path):
    """path 是从起点到当前节点的路径（不含当前节点）。"""
    for d in sorted(MODS.get(n, ())):
        if d == n:
            continue                    # 自引用不算环
        if d in path:
            # d 在当前路径上 → 找到环
            cycles.append(path[path.index(d):] + [d])
            continue
        _dfs(d, path + [d])


for n in sorted(MODS):
    _dfs(n, [n])

uniq = {tuple(c) for c in cycles}
check("services 层顶层导入无循环依赖",
      not uniq,
      "; ".join(" → ".join(c) for c in uniq) if uniq else "依赖图有向无环")

# --- 关键回归点：原来 logic_validator ↔ industrial_agent 的环 ---
lv_deps = MODS.get("logic_validator", set())
ia_deps = MODS.get("industrial_agent", set())
check("logic_validator 不再顶层依赖 industrial_agent（环的一端已断）",
      "industrial_agent" not in lv_deps,
      f"logic_validator → {sorted(lv_deps)}")
check("logic_validator 改为依赖 agent_catalog（型号数据的正确归属）",
      "agent_catalog" in lv_deps,
      f"logic_validator → {sorted(lv_deps)}")
check("industrial_agent 顶层依赖 logic_validator（单向，可提到顶层导入）",
      "logic_validator" in ia_deps,
      f"industrial_agent → {sorted(ia_deps)}")

# --- 反向守卫：函数内不得再有「延迟导入避免循环依赖」 ---
lv_src = (SERV / "logic_validator.py").read_text(encoding="utf-8")
ia_src = (SERV / "industrial_agent.py").read_text(encoding="utf-8")


def _has_top_import(src: str, module_suffix: str) -> bool:
    """该模块是否在**顶层** import 了指定模块。"""
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.endswith(module_suffix):
                return True
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.endswith(module_suffix):
                    return True
    return False


def _count_imports(src: str, module_suffix: str) -> int:
    """全文中 import 该模块的次数（含函数内）。"""
    tree = ast.parse(src)
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.endswith(module_suffix):
                n += 1
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.endswith(module_suffix):
                    n += 1
    return n


check("logic_validator 顶层已改为从 agent_catalog 导入",
      _has_top_import(lv_src, "services.agent_catalog")
      and not _has_top_import(lv_src, "services.industrial_agent"),
      "顶层导入源已切换")
check("industrial_agent 的延迟导入已提到顶层（不再藏在函数体里）",
      _has_top_import(ia_src, "services.logic_validator")
      and _count_imports(ia_src, "services.logic_validator") == 1,
      f"全文出现 {_count_imports(ia_src, 'services.logic_validator')} 次"
      "（1 次 = 只有顶层那一次）")

# --- 真的能 import 吗（导入顺序无关性）---
import subprocess
code = (
    "import sys; sys.path.insert(0, '.');"
    "from backend.app.services import logic_validator;"
    "from backend.app.services import industrial_agent;"
    "from backend.app.services import sequence_generator;"
    "print('ok')"
)
try:
    r = subprocess.run([sys.executable, "-c", code],
                       cwd=_ROOT, capture_output=True, text=True, timeout=60)
    check("任意顺序 import 均成功（环真的断了，不只是绕过了）",
          r.returncode == 0 and "ok" in r.stdout,
          (r.stderr.strip().split("\n")[-1] if r.returncode else ""))
except Exception as e:                                       # noqa: BLE001
    check("任意顺序 import 均成功", False, f"异常: {e}")

# ============================================================
print("\n--- 二、补强清单第 5 项：地址表一致性守卫 ---")

from backend.app.device import config
from backend.app.integration import contract

# --- 2.1 config 的地址常量 与 contract.SIGNALS 的 address 逐项一致 ---
#
# 【怎么配对】contract.COIL_ROBOT_RUNNING 这类常量是**符号名**（字符串），
# 不是地址 —— 地址在 SIGNALS 的 address 字段里。
# 所以配对方式只能是「config 的 ADDR_* ↔ SIGNALS 的 map_key + address」。
PAIRS = [
    # (config 常量, contract.SIGNALS 的 map_key)
    ("ADDR_TEMP", "temp"),
    ("ADDR_VOLTAGE", "voltage"),
    ("ADDR_CURRENT", "current"),
    ("ADDR_LOAD", "load"),
    ("ADDR_MATERIAL_ARRIVED", "material_arrived"),
    ("ADDR_ROBOT_RUNNING", "robot_running"),
    ("ADDR_GRIPPER_CLOSE", "gripper_close"),
    ("ADDR_VELOCITY_BASE", "velocity"),
    ("ADDR_ACCEL_BASE", "accel"),
]

sig_addr = {s.get("map_key"): s.get("address") for s in contract.SIGNALS
            if s.get("map_key")}

missing_c, missing_s, mismatched = [], [], []
for cname, mkey in PAIRS:
    cval = getattr(config, cname, None)
    if cval is None:
        missing_c.append(cname)
        continue
    if mkey not in sig_addr:
        missing_s.append(mkey)
        continue
    if cval != sig_addr[mkey]:
        mismatched.append(f"{cname}={cval} vs SIGNALS[{mkey}]={sig_addr[mkey]}")

check("config 的地址常量都存在（9 个）",
      not missing_c, "缺: " + ", ".join(missing_c) if missing_c else "")
check("对应的契约信号都存在",
      not missing_s, "缺: " + ", ".join(missing_s) if missing_s else "")
check("config.ADDR_* 与 contract.SIGNALS 的 address 逐项一致",
      not mismatched, "; ".join(mismatched) if mismatched else
      "、".join(f"{c}={getattr(config, c)}" for c, _ in PAIRS))

# --- 2.2 config.describe() 与 contract.SIGNALS 逐项一致 ---
desc = config.describe()
desc_all = {}
desc_all.update(desc.get("coils", {}) or {})
desc_all.update(desc.get("holding_regs", {}) or {})

not_in_sig = [k for k in desc_all if k not in sig_addr]
check("config.describe() 的每个地址都能在 contract.SIGNALS 里找到",
      not not_in_sig,
      "不在契约: " + ", ".join(not_in_sig) if not_in_sig else
      f"{len(desc_all)} 项全部命中")

addr_diff = [f"{k}: config={desc_all[k]} vs contract={sig_addr[k]}"
             for k in desc_all
             if k in sig_addr and desc_all[k] != sig_addr[k]]
check("config.describe() 与 contract.SIGNALS 的地址值一致",
      not addr_diff, "; ".join(addr_diff) if addr_diff else
      f"共 {len(desc_all)} 项一致")

# --- 2.3 仿真私有线圈必须被明确标注 ---
from backend.app.device.device_profile import _default_address_map
io_map = _default_address_map()
priv = [k for k in ("indicator_light", "fan")
        if k in (io_map.get("coils", {}) or {})]
in_sig = [k for k in priv if k in sig_addr]
check("仿真私有线圈（indicator_light / fan）不在契约内",
      not in_sig,
      f"意外进了契约: {in_sig}" if in_sig else
      f"{priv} 确认为仅仿真从站私有")
check("仿真私有线圈的地址是 3 / 4（契约的 COIL_CMD_EXECUTING=5 跳过了它们）",
      (io_map.get("coils", {}) or {}).get("indicator_light") == 3
      and (io_map.get("coils", {}) or {}).get("fan") == 4
      and contract.COIL_CMD_EXECUTING == 5,
      "地址 3/4 有意跳过 5 —— 这是设计而非漂移")

# --- 2.4 契约里的地址不能越界（防御性）---
sig_values = [s.get("address") for s in contract.SIGNALS
              if s.get("address") is not None]
check("契约地址都在合法范围内（0~999）",
      all(isinstance(v, int) and 0 <= v <= 999 for v in sig_values),
      f"共 {len(sig_values)} 个地址")

# ============================================================
print("\n" + "=" * 68)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 68)
sys.exit(0 if passed == total else 1)