"""
孪生守护自动代点启动（方案B）—— 平台发现守护未武装时，代点一次【启动】。

【背景 —— 为什么需要这个模块】
孪生侧 v31 起是「常驻守护」架构：点一次 Sim IPT 的【启动】= 武装，
之后平台按钮直接驱动机器人。但如果**连这一次都没点**（比如换机器、
Sim IPT 重启过），命令写进寄存器也没人消费。
本模块就是补这个缺口：

    平台下发命令前 → 读 HR214 心跳判活
      ├─ 已武装   → 直接下发（零干预）
      └─ 未武装   → 自动找 Sim IPT 的脚本编辑器窗口，
                    代点一次【启动】→ 等心跳出现 → 下发

【判活原理】
守护线程的独立连接每秒把 HR214 +1。前后两次读数变化 ⇒ 在跳 ⇒ 已武装。

【代点原理】
复用 scripts/sim_automation.py 的实测能力（win32 枚举控件几何 + SendInput）：
  · 脚本编辑器窗口 = 标题以 .py 结尾（可含脚本名关键字）
  · 工具栏三个按钮 文件/保存/启动，「启动」= 第 3 个
依赖 pywin32 + pillow（venv 已装）；缺依赖/找不到窗口时**返回失败原因**，
绝不抛异常、绝不阻塞命令下发（退化为请用户手动点一次）。

【开关】
环境变量 AIPLC_TWIN_AUTOARM=0 关闭（默认开）；
AIPLC_TWIN_SCRIPT_KEYWORD 可改编辑器窗口匹配关键字（默认 aiplc_pickplace）。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

#: 项目根（backend/app/integration/ 往上三级）
PROJECT_ROOT = Path(__file__).resolve().parents[3]

#: 脚本编辑器窗口标题关键字（编辑器窗口标题 = 脚本文件名，以 .py 结尾）
SCRIPT_KEYWORD = os.environ.get("AIPLC_TWIN_SCRIPT_KEYWORD", "aiplc_pickplace")

#: 全量判活的双读间隔（秒）—— 略大于守护心跳周期 1s
ALIVE_PROBE_GAP = 1.3

#: 代点后等武装出现的超时（秒）
ARM_WAIT_TIMEOUT = 20.0

#: 快速判活缓存的有效期（秒）：心跳确认过「在跳」后，
#: 这段时间内不再重复探测，避免每条命令都多等 1.3s
ARMED_TTL = 5.0

#: 进程内互斥：并发命令不会重复代点
_lock = threading.Lock()

#: 心跳观测缓存：last = 上次读到的 HR214 值；armed_until = 已确认在线的截止时刻
_hb_state: Dict[str, Any] = {"last": None, "ts": 0.0, "armed_until": 0.0}


def autoarm_enabled() -> bool:
    """开关：环境变量 AIPLC_TWIN_AUTOARM=0 关闭，默认开。"""
    return os.environ.get("AIPLC_TWIN_AUTOARM", "1") != "0"


def read_heartbeat_once(client: Any) -> Optional[int]:
    """读一次 HR214；失败返回 None（不抛异常）。"""
    try:
        from backend.app.integration import contract
        return int(client.read_register(contract.HR_DAEMON_HEARTBEAT))
    except Exception as exc:  # noqa: BLE001
        logger.debug("读守护心跳失败: %s", exc)
        return None


def quick_armed(client: Any) -> Optional[bool]:
    """
    快速判活：读一次心跳，与上次观测比对。

    返回 True  = 心跳在跳（确认武装，并刷新 TTL）
           False = 与上次观测同值 ⇒ 没在跳（离线）
           None  = 读失败 / 首次观测无法判定
    前端「孪生状态」每 ~2s 轮询本函数 ⇒ 缓存始终新鲜，
    命令路径复用它时通常 0 等待。
    """
    hb = read_heartbeat_once(client)
    if hb is None:
        return None
    last = _hb_state["last"]
    _hb_state["last"] = hb
    _hb_state["ts"] = time.time()
    if last is None:
        return None                       # 首次观测，无法判定
    if hb != last:
        _hb_state["armed_until"] = time.time() + ARMED_TTL
        return True
    if time.time() < _hb_state["armed_until"]:
        return True                       # TTL 内免检
    return False


def is_armed(client: Any) -> Optional[bool]:
    """全量判活：双读 HR214（间隔 1.3s），变化 ⇒ 武装。慢但准。"""
    a = read_heartbeat_once(client)
    if a is None:
        return None
    time.sleep(ALIVE_PROBE_GAP)
    b = read_heartbeat_once(client)
    if b is None:
        return None
    if a != b:
        _hb_state["last"] = b
        _hb_state["ts"] = time.time()
        _hb_state["armed_until"] = time.time() + ARMED_TTL
        return True
    return False


def _click_start_button() -> Dict[str, Any]:
    """
    找到 Sim IPT 的脚本编辑器窗口并点【启动】。

    返回 {ok: bool, error?: str, title?: str}，绝不抛异常。
    """
    try:
        import sys as _sys
        scripts_dir = str(PROJECT_ROOT / "scripts")
        if scripts_dir not in _sys.path:
            _sys.path.insert(0, scripts_dir)
        import sim_automation as sa  # noqa: PLC0415 - 按需导入（依赖 pywin32）
    except ImportError as exc:
        return {"ok": False,
                "error": ("后端缺 GUI 自动化依赖（pywin32/pillow）："
                          ".venv\\Scripts\\pip.exe install pywin32 pillow "
                          f"（{exc}）")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"加载 sim_automation 失败：{exc}"}

    try:
        ed = sa.find_editor(SCRIPT_KEYWORD) or sa.find_editor()
        if not ed:
            return {"ok": False,
                    "error": ("未找到脚本编辑器窗口 —— 请在 Sim IPT 里"
                              "【文件】→【打开】一次 v31 守护脚本"
                              "（只需打开一次，之后全程自动）")}
        btns = sa.find_buttons(ed)
        if len(btns) < 3:
            return {"ok": False,
                    "error": "识别不到编辑器工具栏按钮（窗口被遮挡？）"}
        title = ""
        try:
            import win32gui
            title = win32gui.GetWindowText(ed)
        except Exception:
            pass
        sa.click_at(*btns[2][2:])   # 第 3 个按钮 = 启动（实测偏移 +137px）
        logger.info("自动代点：已点击【启动】（窗口 %r）", title)
        return {"ok": True, "title": title}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"代点【启动】失败：{type(exc).__name__}: {exc}"}


def ensure_armed(client: Any) -> Dict[str, Any]:
    """
    确保守护已武装；未武装则自动代点一次【启动】并等心跳出现。

    返回 {ok, clicked, armed?, error?, cached?} —— ok=False 时 error 说明原因，
    调用方应把提示转给用户（手动点一次【启动】即可恢复）。
    """
    if not autoarm_enabled():
        return {"ok": False, "skipped": True,
                "error": "自动代点已关闭（AIPLC_TWIN_AUTOARM=0）"}
    with _lock:
        # 1) TTL 内免检
        if time.time() < _hb_state["armed_until"]:
            return {"ok": True, "clicked": False, "armed": True, "cached": True}
        # 2) 快速判活（0 等待）
        q = quick_armed(client)
        if q:
            return {"ok": True, "clicked": False, "armed": True}
        # 3) 全量判活（1.3s 双读，排除「刚巧读到同值」的假阴性）
        if is_armed(client):
            return {"ok": True, "clicked": False, "armed": True}
        # 4) 确实未武装 ⇒ 代点
        res = _click_start_button()
        if not res.get("ok"):
            return res
        # 5) 等武装出现（场景解析 + 起线程约需 2~5s）
        deadline = time.time() + ARM_WAIT_TIMEOUT
        while time.time() < deadline:
            if quick_armed(client) or is_armed(client):
                _hb_state["armed_until"] = time.time() + 30.0
                return {"ok": True, "clicked": True, "armed": True,
                        "title": res.get("title", "")}
            time.sleep(0.5)
        return {"ok": False, "clicked": True,
                "error": ("代点后 %.0fs 内未检测到守护心跳 —— "
                          "脚本可能武装失败，请看 pickplace_log.txt"
                          % ARM_WAIT_TIMEOUT)}
