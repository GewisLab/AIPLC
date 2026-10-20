# -*- coding: utf-8 -*-
"""
闭环验证 · 路线 A（平台侧执行握手）

按backend/app/integration/contract.py::command_protocol() 定义的六步时序，
以主站身份复刻Sim IPT 脚本的下发流程，验证命令通道双向连通。

与Sim IPT 脚本版的区别：
  脚本版  第5 步由孪生脚本回写反馈码
  本版本  第 5 步由平台代写反馈码（模拟从站已受理）

接口与命令码完全一致，明天把执行端换成Sim IPT 脚本即可无缝替换。

用法：
    ./.venv/Scripts/python.exe scripts/verify_command_loop.py [命令码]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.device.device_profile import ROLE_ROBOT, DeviceProfile
from backend.app.device.modbus_client import ModbusDeviceClient
from backend.app.integration.contract import (
    COIL_CMD_EXECUTING,
    COMMAND_CODES,
    HR_CMD_CODE,
    HR_CMD_DONE,
    HR_CMD_FEEDBACK,
    HR_CMD_PAYLOAD,
)

PORT = 1502
SLAVE_ID = 1

# 状态机阶段
S_IDLE = "idle"
S_CODE_SENT = "code_sent"
S_PAYLOAD_SENT = "payload_sent"
S_TRIGGERED = "triggered"
S_ACKED = "acked"
S_RESET = "reset"


class _Timings:
    """逐步记录时延，用于向评委证明「指令下发<=100ms」。"""

    def __init__(self) -> None:
        self.marks: list[tuple[str, float]] = []
        self._t0 = time.perf_counter()

    def mark(self, name: str) -> None:
        self.marks.append((name, (time.perf_counter() - self._t0) * 1000.0))

    def since_last(self) -> float:
        if len(self.marks) < 2:
            return 0.0
        return self.marks[-1][1] - self.marks[-2][1]

    @property
    def total(self) -> float:
        return self.marks[-1][1] if self.marks else 0.0


def _log(stage: str, text: str) -> None:
    print("  [%-13s] %s" % (stage, text))


def run_command(
    client: ModbusDeviceClient,
    code: int,
    payload: int = 0,
    auto_ack: bool = False,
    timeout: float = 5.0,
) -> dict:
    """
    跑一遍六步握手。

    参数：
        client   : 已连接的从站客户端
        code     : 命令码（如4001）
        payload  : 命令附加值
        auto_ack : True 则平台代写反馈码（路线 A）
        timeout  : 轮询反馈的���时上限（秒）

    返回执行记录，供接口层直接返回给前端。
    """
    t = _Timings()
    steps: list[dict] = []

    # ---------- 步骤 0：清空上一次残留 ----------
    client.write_register(HR_CMD_FEEDBACK, 0)
    client.write_coil(COIL_CMD_EXECUTING, False)
    t.mark("clear")
    steps.append({"step": 0, "name": "清理通道",
                  "desc": "反馈码清零、执行标志复位",
                  "elapsed_ms": round(t.since_last(), 2),
                  "state": S_IDLE})

    # ---------- 步骤 1：下发命令码 ----------
    client.write_register(HR_CMD_CODE, code)
    t.mark("code")
    readback = client.read_register(HR_CMD_CODE)
    steps.append({"step": 1, "name": "下发命令码",
                  "signal": f"HR {HR_CMD_CODE} / minglingma",
                  "value": code, "readback": readback,
                  "verified": readback == code,
                  "elapsed_ms": round(t.since_last(), 2),
                  "state": S_CODE_SENT})
    _log("1-下发命令", f"HR{HR_CMD_CODE} <- {code}  回读 {readback} "
                      f"{'✅一致' if readback == code else '❌不一致'}")

    # ---------- 步骤 2：下发附加值 ----------
    client.write_register(HR_CMD_PAYLOAD, payload)
    t.mark("payload")
    readback_p = client.read_register(HR_CMD_PAYLOAD)
    steps.append({"step": 2, "name": "下发附加值",
                  "signal": f"HR {HR_CMD_PAYLOAD} / minglingfujiazhi",
                  "value": payload, "readback": readback_p,
                  "verified": readback_p == payload,
                  "elapsed_ms": round(t.since_last(), 2),
                  "state": S_PAYLOAD_SENT})
    _log("2-附加值", f"HR{HR_CMD_PAYLOAD} <- {payload}  回读 {readback_p} "
                     f"{'✅一致' if readback_p == payload else '❌不一致'}")

    # ---------- 步骤 3：等待参数落稳（赛题要求 0.5s）----------
    time.sleep(0.5)
    t.mark("settle")
    steps.append({"step": 3, "name": "等待落稳",
                  "desc": "赛题规定 500ms，确保从站读到完整的参数",
                  "elapsed_ms": round(t.since_last(), 2),
                  "state": S_PAYLOAD_SENT})
    _log("3-等待", "500ms 参数落稳")

    # ---------- 步骤 4：拉高执行标志 ----------
    client.write_coil(COIL_CMD_EXECUTING, True)
    coil_rb = client.read_coil(COIL_CMD_EXECUTING)
    t.mark("trigger")
    steps.append({"step": 4, "name": "拉高执行标志",
                  "signal": f"Coil {COIL_CMD_EXECUTING} / minglingzhixing",
                  "value": 1, "readback": int(coil_rb),
                  "verified": bool(coil_rb),
                  "elapsed_ms": round(t.since_last(), 2),
                  "state": S_TRIGGERED})
    _log("4-触发", f"Coil{COIL_CMD_EXECUTING} <- 1  回读 {int(coil_rb)} "
                   f"{'✅已拉高' if coil_rb else '❌未拉高'}")

    # ---------- 步骤 5：轮询反馈 ----------
    deadline = time.perf_counter() + timeout
    fb = 0
    polls = 0
    while time.perf_counter() < deadline:
        fb = client.read_register(HR_CMD_FEEDBACK)
        polls += 1
        if fb == code:
            break
        if auto_ack and polls >= 2:
            # 路线 A：平台代写反馈码，模拟从站受理
            client.write_register(HR_CMD_FEEDBACK, code)
            _log("5-反馈", f"平台代写反馈码 {code}（模拟从站受理）")
            fb = client.read_register(HR_CMD_FEEDBACK)
            break
        time.sleep(0.1)

    t.mark("feedback")
    acked = (fb == code)
    steps.append({"step": 5, "name": "轮询反馈码",
                  "signal": f"HR {HR_CMD_FEEDBACK} / minglingmafankui",
                  "expected": code, "readback": fb,
                  "polls": polls,
                  "verified": acked,
                  "elapsed_ms": round(t.since_last(), 2),
                  "state": S_ACKED if acked else S_TRIGGERED})
    _log("5-反馈", f"HR{HR_CMD_FEEDBACK} 回读 {fb}  期望 {code}  "
                   f"{'✅一致' if acked else '❌超时'}  轮询 {polls} 次")

    # ---------- 步骤 6：复位通道 ----------
    client.write_coil(COIL_CMD_EXECUTING, False)
    client.write_register(HR_CMD_DONE, code)
    t.mark("reset")
    coil_end = client.read_coil(COIL_CMD_EXECUTING)
    steps.append({"step": 6, "name": "复位通道",
                  "signal": f"Coil {COIL_CMD_EXECUTING} -> 0",
                  "readback": int(coil_end),
                  "verified": not coil_end,
                  "elapsed_ms": round(t.since_last(), 2),
                  "state": S_RESET})
    _log("6-复位", f"Coil{COIL_CMD_EXECUTING} <- 0  回读 {int(coil_end)} "
                   f"{'✅已复位' if not coil_end else '❌未复位'}")

    all_ok = all(s.get("verified", True) for s in steps)
    return {
        "ok": all_ok,
        "command_code": code,
        "payload": payload,
        "ack": acked,
        "steps": steps,
        "total_ms": round(t.total, 2),
        "protocol_source": "backend/app/integration/contract.py::command_protocol()",
        "executor": "platform(auto_ack)" if auto_ack else "slave(auto)",
    }


def main() -> int:
    code = int(sys.argv[1]) if len(sys.argv) > 1 else 4001
    if code not in COMMAND_CODES:
        print("! 警告：命令码 %d 不在已观察取值列表内，仍继续" % code)

    profile = DeviceProfile(
        name="闭环验证-孪生", host="127.0.0.1", port=PORT,
        slave_id=SLAVE_ID, role=ROLE_ROBOT, model="abb_irb2600",
    )
    client = ModbusDeviceClient(profile)
    if not client.connect():
        print("! 无法连接 %s:%d#%d —— 请先启动 1502 孪生从站"
              % (profile.host, profile.port, profile.slave_id))
        return 1

    print("=" * 66)
    print("AIPLC 命令闭环验证 · 路线 A（平台侧执行握手）")
    print("=" * 66)
    print("目标从站: %s" % client._connected_target)
    print("命令码  : %d" % code)
    print("-" * 66)

    try:
        results = []
        for c in ([code] if code != 4001 else [4001, 4002, 4306]):
            print()
            print("▶ 命令码 %d" % c)
            r = run_command(client, c)
            results.append(r)
            print("  %s 总耗时 %.2fms" % ("✅ 全部步骤通过" if r["ok"]
                                          else "⚠ 有步骤未通过", r["total_ms"]))
            time.sleep(0.4)

        print()
        print("=" * 66)
        ok = sum(1 for r in results if r["ok"])
        print("汇总：%d/%d 条命令握手成功" % (ok, len(results)))
        for r in results:
            print("  命令码 %-6d %-6s 耗时 %6.2fms  反馈码=%s"
                  % (r["command_code"], "OK" if r["ok"] else "FAIL",
                     r["total_ms"], r["ack"]))
        print("=" * 66)
        return 0 if ok == len(results) else 1
    finally:
        client.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())