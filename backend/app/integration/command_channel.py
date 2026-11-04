"""
命令下发通道 —— 复刻孪生软件的命令握手协议

【为什么单独一个模块】
赛题 2.2.3 要求「接收前端交互模块的控制指令，解析后转发至对应工业设备」
并「确保 PLC 与机器人的动作时序精准匹配」。转发不是写个寄存器就完事 ——
孪生软件侧的脚本是按一套固定握手协议收命令的：

    下发命令码 → 下发附加值 → 等待参数落稳 → 拉高执行标志
    → 轮询反馈直到与命令码一致 → 撤销执行标志

少了任何一步，命令要么不执行，要么执行了但平台不知道结果。
本模块把这套时序收在一处，调用方只需要说「发命令 4001，附加值 5」。

【协议来源】
握手时序与信号名来自 Sim IPT 自带脚本库的实际调用
（backend/app/integration/contract.py 的 command_protocol()），
不是推测值。那里同时记录了已观察到的命令码分组。

【设计取舍】
  - 用 ModbusDeviceClient 的高层写方法，不直接调 pymodbus：
    地址解析、字节序、异常封装、耗时统计都已在那一层完成。
  - 轮询有上限（默认 5s）：现场设备不应让页面无限等待，
    超时返回明确失败，由调用方决定重试或提示。
  - 全程只追加日志不吞异常：链路哪一环断了一眼能看到。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from backend.app.integration import contract

logger = logging.getLogger(__name__)

#: 轮询反馈的默认上限（秒）。超过即判定命令失败。
DEFAULT_TIMEOUT = 5.0

#: 轮询间隔（秒）。100ms 兼顾响应速度与总线占用。
POLL_INTERVAL = 0.1


@dataclass
class CommandResult:
    """一次命令下发的结果。"""

    ok: bool
    command_code: int
    payload: int
    steps: List[Dict[str, Any]] = field(default_factory=list)
    elapsed_ms: float = 0.0
    feedback: Optional[int] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "command_code": self.command_code,
            "payload": self.payload,
            "steps": self.steps,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "feedback": self.feedback,
            "error": self.error,
        }


def _read_feedback(client: Any) -> Optional[int]:
    """读一次命令反馈寄存器，失败返回 None（不抛异常）。"""
    try:
        # 反馈走命令码同一个寄存器区，用业务名寻址
        value = client.read_register_named(contract.CMD_SIGNAL_FEEDBACK)
        return None if value is None else int(value)
    except Exception as exc:  # noqa: BLE001 - 轮询期间任何读失败都继续尝试
        logger.debug("读命令反馈失败: %s", exc)
        return None


def send_command(
    client: Any,
    command_code: int,
    payload: int = 0,
    timeout: float = DEFAULT_TIMEOUT,
) -> CommandResult:
    """
    按孪生软件的握手协议下发一条命令。

    参数：
        client       ModbusDeviceClient（需已连接）
        command_code 命令码，如 4001
        payload      命令附加值，默认 0
        timeout      轮询反馈的上限秒数

    返回：
        CommandResult —— ok 为 False 时 error 说明卡在哪一步，
        steps 记录每一步的实际结果，便于现场复盘。

    时序与 contract.command_protocol() 声明的六步一致。
    """
    started = time.perf_counter()
    steps: List[Dict[str, Any]] = []

    def record(step: int, action: str, ok: bool, detail: str = "") -> None:
        steps.append({"step": step, "action": action, "ok": ok,
                      "detail": detail})
        logger.info("命令 %s 步骤%d %s: %s%s",
                    command_code, step, action, "成功" if ok else "失败",
                    f"（{detail}）" if detail else "")

    if client is None:
        return CommandResult(False, command_code, payload, steps, 0.0,
                             error="尚未配置设备客户端")

    try:
        # ---- 步骤 0：清触发位 + 清反馈寄存器（防卡沿 + 防秒过）----
        #
        # ★【2026-11-04 v31 常驻守护配套】守护线程按「Coil5 0→1 上升沿」
        #   判定新命令。若上一次握手异常中断（如后端重启导致步骤6没跑），
        #   Coil5 会残留 1 ⇒ 下一次握手没有上升沿 ⇒ 命令被吞。
        #   ⇒ 每次握手前先显式拉低触发位，保证「每点一次按钮 =
        #     恰好一个上升沿」。0.2s 间隔让守护轮询（0.2s）必然看到 0。
        #
        # ★★【2026-11-04 晚 补丁：HR204 残留导致「第二次同类命令被吞」】
        #   【现象】装刀成功后第二次点换刀/闭环，时好时坏，平台显示成功
        #           但机器人没动。
        #   【根因】孪生执行完写 HR204=命令码后**从不清零**。第二次点
        #           同类命令时，步骤5 第一次轮询立即读到**残留的旧反馈**
        #           ⇒ 秒判成功 ⇒ 步骤6 立刻清 Coil5 ⇒ 上升沿窗口从
        #           「几十秒」塌缩到 <100ms，守护轮询（0.2s）大概率
        #           整段错过 ⇒ 命令被吞，而平台已经认为命令成功了。
        #   【修复】拉高触发位**之前**必须清 HR204=0 ⇒ 步骤5 只能等到
        #           **本次执行**的真实反馈 ⇒ Coil5=1 自然保持到动作完成。
        try:
            client.write_coil_named(contract.CMD_SIGNAL_EXECUTING, False)
            record(0, "clear_channel", True, f"{contract.CMD_SIGNAL_EXECUTING}=0")
        except Exception as exc:  # noqa: BLE001 - 清失败不阻断握手（守护有兜底）
            record(0, "clear_channel", False, f"{type(exc).__name__}: {exc}")
        try:
            client.write_register_named(contract.CMD_SIGNAL_FEEDBACK, 0)
            record(0.5, "clear_feedback", True,
                   f"{contract.CMD_SIGNAL_FEEDBACK}=0（清残留反馈防秒过）")
        except Exception as exc:  # noqa: BLE001 - 清失败下次仍可能秒过，但不阻断
            record(0.5, "clear_feedback", False, f"{type(exc).__name__}: {exc}")
        time.sleep(0.2)

        # ---- 步骤 1：下发命令码 ----
        client.write_register_named(contract.CMD_SIGNAL_CODE, command_code)
        record(1, "set_command_code", True, f"{contract.CMD_SIGNAL_CODE}={command_code}")

        # ---- 步骤 2：下发命令附加值 ----
        client.write_register_named(contract.CMD_SIGNAL_PAYLOAD, payload)
        record(2, "set_command_payload", True, f"{contract.CMD_SIGNAL_PAYLOAD}={payload}")

        # ---- 步骤 3：等待参数落稳 ----
        time.sleep(0.5)
        record(3, "settle", True, "0.5s")

        # ---- 步骤 4：拉高执行标志，触发执行 ----
        client.write_coil_named(contract.CMD_SIGNAL_EXECUTING, True)
        record(4, "trigger", True, f"{contract.CMD_SIGNAL_EXECUTING}=1")

        # ---- 步骤 5：轮询反馈，与命令码一致才算成功 ----
        deadline = time.perf_counter() + timeout
        feedback: Optional[int] = None
        while time.perf_counter() < deadline:
            feedback = _read_feedback(client)
            if feedback is not None and feedback == command_code:
                break
            time.sleep(POLL_INTERVAL)

        if feedback is None:
            record(5, "poll_feedback", False, "无响应")
            return CommandResult(
                False, command_code, payload, steps,
                (time.perf_counter() - started) * 1000,
                error=f"反馈寄存器无响应（{contract.CMD_SIGNAL_FEEDBACK}）")

        if feedback != command_code:
            record(5, "poll_feedback", False,
                   f"反馈 {feedback} != 命令码 {command_code}")
            return CommandResult(
                False, command_code, payload, steps,
                (time.perf_counter() - started) * 1000,
                feedback=feedback,
                error=f"反馈 {feedback} 与命令码 {command_code} 不一致")

        record(5, "poll_feedback", True, f"反馈={feedback}")

        # ---- 步骤 6：撤销执行标志，复位通道 ----
        client.write_coil_named(contract.CMD_SIGNAL_EXECUTING, False)
        record(6, "reset", True, f"{contract.CMD_SIGNAL_EXECUTING}=0")

        return CommandResult(
            True, command_code, payload, steps,
            (time.perf_counter() - started) * 1000, feedback=feedback)

    except Exception as exc:  # noqa: BLE001 - 统一转成失败结果，不向上抛
        logger.error("命令 %s 下发异常: %s: %s",
                     command_code, type(exc).__name__, exc)
        return CommandResult(
            False, command_code, payload, steps,
            (time.perf_counter() - started) * 1000,
            error=f"{type(exc).__name__}: {exc}")


def describe_protocol() -> Dict[str, Any]:
    """协议描述（供前端展示与答辩取证）。"""
    return contract.command_protocol()
