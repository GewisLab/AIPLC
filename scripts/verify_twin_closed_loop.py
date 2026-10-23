# -*- coding: utf-8 -*-
"""
孪生闭环端到端验证 —— 证明「平台 → Sim IPT → 机器人真的动了」

【它解决什么问题】
2026-10-23 之前，命令闭环只验证到「平台 ↔ 自研从站」这一段：
六步握手跑通、反馈码一致。但这只能证明**我们的从站实现了命令受理**，
证明不了 **Sim IPT 里的机器人动了**。

更糟的是，自研从站的 command_worker 会自己受理命令并回写反馈码。
一旦 Sim IPT 里的脚本也接命令通道，两边会抢同一个执行标志 ——
「反馈码是谁写的」变成随机事件，答辩时无法归因。

【本脚本的三条硬判据】
跑一次，必须同时满足：

  判据 1｜归因：HR 210（从站受理计数）下发前后**不变**
      ⇒ 自研从站全程没参与 ⇒ 反馈码只可能来自 Sim IPT 侧

  判据 2｜反馈：HR 204（反馈码）== 命令码
      ⇒ 赛题六步握手第 5 步在真实孪生侧闭环

  判据 3｜★物理可观测量：HR 0~11（六关节角）**发生了变化**
      ⇒ 这是整条链路的最终证据：
         平台下发命令 → Sim IPT 收到 → 机器人动 → 关节角回传 → 平台看到变化
      任何一方都无法伪造这一条（脚本说「我动了」没用，得平台真看到角度变了）

【用法】
    # 前置：从站以「不抢答」模式启动，Sim IPT 内的脚本在跑
    .venv/Scripts/python.exe scripts/verify_twin_closed_loop.py [命令码]

    脚本会自己连 1502；连不上就提示先起哪个脚本。

【为什么判据 3 是核心】
用户确认过：**平台侧可以观测到关节角的变化**。
这条事实让验证从「读脚本日志」（自证）升级为「读物理可观测量」（他证）。
本脚本据此设计 —— 日志只作辅助诊断，不作举证主力。
"""
from __future__ import annotations

import struct
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.device.device_profile import ROLE_ROBOT, DeviceProfile
from backend.app.device.modbus_client import ModbusDeviceClient
from backend.app.integration.contract import (
    COIL_CMD_EXECUTING,
    COMMAND_CODES,
    HR_CMD_CODE,
    HR_CMD_COUNT,
    HR_CMD_DONE,
    HR_CMD_FEEDBACK,
    HR_CMD_PAYLOAD,
    HR_JOINT_BASE,
    JOINT_COUNT,
)

PORT = 1502
SLAVE_ID = 1

#: 六关节角读回占用的寄存器数（6 个 REAL × 2）
JOINT_REGS = JOINT_COUNT * 2

#: 判定「角度变了」的阈值（度）。
#: 为什么要有阈值：Sim IPT 的关节角是小数位浮点，回传可能有 1e-4 量级抖动。
#: 0.05 度远大于抖动，又远小于任何真实动作幅度，不会误判。
ANGLE_EPS = 0.05

#: 等反馈码的超时（秒）
FEEDBACK_TIMEOUT = 20.0

#: 等关节角变化的最长时间（秒）。
#: 机器人要真的动起来，物理上需要时间 —— 给足 25 秒。
MOTION_TIMEOUT = 25.0

#: 轮询间隔
POLL = 0.1


def _decode_joints(regs: List[int]) -> List[float]:
    """把 12 个寄存器解成 6 个 REAL（ABCD 高字在前）。"""
    out = []
    for i in range(JOINT_COUNT):
        hi, lo = regs[i * 2], regs[i * 2 + 1]
        out.append(struct.unpack(">f", struct.pack(">HH", hi, lo))[0])
    return out


def read_joints(client: ModbusDeviceClient) -> Optional[List[float]]:
    """读六关节角；读失败返回 None。"""
    try:
        regs = client.read_registers(HR_JOINT_BASE, JOINT_REGS)
        if not regs:
            return None
        return _decode_joints(list(regs))
    except Exception:
        return None


def read_reg(client: ModbusDeviceClient, addr: int) -> Optional[int]:
    """读单个保持寄存器；读失败返回 None。"""
    try:
        v = client.read_register(addr)
        return None if v is None else int(v)
    except Exception:
        return None


def _fmt(v: Optional[float]) -> str:
    return "None" if v is None else f"{v:.3f}"


def _max_delta(a: List[float], b: List[float]) -> Tuple[float, int]:
    """返回两组关节角的最大差值，以及差在第几轴。"""
    deltas = [abs(x - y) for x, y in zip(a, b)]
    idx = deltas.index(max(deltas)) if deltas else 0
    return (max(deltas) if deltas else 0.0), idx


def run_command(client: ModbusDeviceClient, code: int,
                payload: int = 0) -> dict:
    """按赛题六步握手下发一条命令，并记录每步耗时与结果。"""
    steps = []
    t0 = time.perf_counter()

    def mark(name: str, ok: bool, detail: str = "") -> float:
        el = (time.perf_counter() - t0) * 1000.0
        steps.append({"step": name, "ok": ok, "detail": detail,
                      "elapsed_ms": round(el, 2)})
        return el

    # ---- 步骤 0：清通道 ----
    client.write_register(HR_CMD_FEEDBACK, 0)
    client.write_register(HR_CMD_DONE, 0)
    client.write_coil(COIL_CMD_EXECUTING, False)
    time.sleep(0.2)
    mark("clear", True, "反馈码清零、执行标志复位")

    # ---- 步骤 1：下发命令码 ----
    client.write_register(HR_CMD_CODE, code)
    rb = read_reg(client, HR_CMD_CODE)
    mark("set_code", rb == code, f"HR{HR_CMD_CODE} <- {code} 回读 {rb}")

    # ---- 步骤 2：下发附加值 ----
    client.write_register(HR_CMD_PAYLOAD, payload)
    rb = read_reg(client, HR_CMD_PAYLOAD)
    mark("set_payload", rb == payload, f"HR{HR_CMD_PAYLOAD} <- {payload} 回读 {rb}")

    # ---- 步骤 3：等待参数落稳（赛题规定 500ms）----
    time.sleep(0.5)
    mark("settle", True, "500ms 参数落稳")

    # ---- 步骤 4：拉高执行标志 ----
    client.write_coil(COIL_CMD_EXECUTING, True)
    rb = client.read_coil(COIL_CMD_EXECUTING)
    mark("trigger", bool(rb), f"Coil{COIL_CMD_EXECUTING} <- 1 回读 {int(bool(rb))}")

    return {"steps": steps, "dispatch_ms": mark("_dispatch_done", True, "")}


def wait_feedback(client: ModbusDeviceClient, code: int,
                  timeout: float) -> Tuple[Optional[int], int]:
    """轮询反馈码，返回 (反馈码, 轮询次数)。"""
    deadline = time.perf_counter() + timeout
    polls = 0
    fb = None
    while time.perf_counter() < deadline:
        fb = read_reg(client, HR_CMD_FEEDBACK)
        polls += 1
        if fb == code:
            return fb, polls
        time.sleep(POLL)
    return fb, polls


def wait_joint_change(client: ModbusDeviceClient, before: List[float],
                      timeout: float) -> Tuple[Optional[List[float]],
                                               float, int]:
    """
    等六关节角发生变化。

    返回 (变化后的角度, 最大变化量, 变化所在轴序号)。
    超时未变则返回 (None, 0.0, -1)。
    """
    deadline = time.perf_counter() + timeout
    best: Optional[List[float]] = None
    best_delta = 0.0
    best_axis = -1
    while time.perf_counter() < deadline:
        cur = read_joints(client)
        if cur is not None:
            delta, axis = _max_delta(before, cur)
            if delta > best_delta:
                best, best_delta, best_axis = cur, delta, axis
            if delta > ANGLE_EPS:
                return cur, delta, axis
        time.sleep(POLL)
    return None, best_delta, best_axis


def main() -> int:
    code = int(sys.argv[1]) if len(sys.argv) > 1 else 4001
    if code not in COMMAND_CODES:
        print(f"! 警告：命令码 {code} 不在已观察取值列表内，仍继续")

    print("=" * 70)
    print("AIPLC 孪生闭环端到端验证")
    print("=" * 70)
    print(f"目标从站 : 127.0.0.1:{PORT}#{SLAVE_ID}")
    print(f"命令码   : {code}")
    print()
    print("判据：")
    print("  1 归因   HR210 从站受理计数下发前后不变")
    print("  2 反馈   HR204 反馈码 == 命令码")
    print("  3 物理   HR0~11 六关节角确实变了")
    print()

    profile = DeviceProfile(
        name="孪生闭环验证", host="127.0.0.1", port=PORT,
        slave_id=SLAVE_ID, role=ROLE_ROBOT, model="abb_irb2600",
    )
    client = ModbusDeviceClient(profile)
    if not client.connect():
        print(f"! 无法连接 127.0.0.1:{PORT}#{SLAVE_ID}")
        print("  请确认已启动 scripts\\3b_start_twin_slave_nocmd.bat")
        print("  （该脚本以「不抢答」模式起从站，把命令通道留给 Sim IPT）")
        return 1

    try:
        # ---------- 记录命令前状态 ----------
        count_before = read_reg(client, HR_CMD_COUNT)
        joints_before = read_joints(client)
        print(f"[前置] HR{HR_CMD_COUNT} 从站受理计数 = {count_before}")
        if joints_before:
            print(f"[前置] 六关节角 = [{', '.join(_fmt(v) for v in joints_before)}]")
        else:
            print("[前置] 六关节角读取失败（HR0~11 可能还没被 Sim IPT 写入）")
        print()

        if joints_before is None:
            print("! 六关节角读不到，无法用物理判据取证。")
            print("  请确认：Sim IPT 已打开场景、Modbus 已启用、"
                  "并点过左下角【开始】。")
            print("  （六关节角由 Sim IPT 写入 HR0~11，"
                  "平台读不到就说明这条回传链没通）")
            return 1

        # ---------- 下发命令 ----------
        print("-" * 70)
        res = run_command(client, code)
        for s in res["steps"]:
            flag = "OK  " if s["ok"] else "FAIL"
            print(f"  [{flag}] {s['step']:<14} {s['detail']}  "
                  f"({s['elapsed_ms']}ms)")
        print(f"  纯下发耗时: {res['dispatch_ms']:.2f}ms  "
              f"（赛题要求 ≤100ms）")
        print()

        # ---------- 判据 2：等反馈码 ----------
        fb, polls = wait_feedback(client, code, FEEDBACK_TIMEOUT)
        print("-" * 70)
        print(f"[判据2 反馈] HR{HR_CMD_FEEDBACK} = {fb} "
              f"（期望 {code}，轮询 {polls} 次）")
        feedback_ok = (fb == code)
        print(f"           {'✅ 反馈码一致' if feedback_ok else '❌ 反馈码不一致/超时'}")
        print()

        # ---------- 判据 3：等关节角变化 ----------
        print("-" * 70)
        print(f"[判据3 物理] 等六关节角变化（阈值 {ANGLE_EPS}°，"
              f"最长 {MOTION_TIMEOUT}s）...")
        joints_after, delta, axis = wait_joint_change(
            client, joints_before, MOTION_TIMEOUT)
        if joints_after is not None:
            print(f"           ✅ 六关节角变了，最大变化 {delta:.3f}°"
                  f"（A{axis + 1} 轴）")
            print(f"           前: [{', '.join(_fmt(v) for v in joints_before)}]")
            print(f"           后: [{', '.join(_fmt(v) for v in joints_after)}]")
        else:
            print(f"           ❌ 超时 {MOTION_TIMEOUT}s 内关节角未变化"
                  f"（期间最大波动 {delta:.4f}°）")
            print(f"           前: [{', '.join(_fmt(v) for v in joints_before)}]")
            print("           机器人没动。可能原因：")
            print("             · Sim IPT 里的脚本没在跑")
            print("             · 脚本执行了但驱动 API 在本机不生效")
            print("             · 仿真未启动（Sim IPT 左下角【开始】）")
        print()

        # ---------- 判据 1：归因 ----------
        count_after = read_reg(client, HR_CMD_COUNT)
        print("-" * 70)
        print(f"[判据1 归因] HR{HR_CMD_COUNT} 从站受理计数")
        print(f"           下发前 = {count_before}   下发后 = {count_after}")
        attribution_ok = (count_before == count_after)
        if attribution_ok:
            print("           ✅ 从站全程未参与 ⇒ 反馈码只能来自孪生侧")
        else:
            print("           ❌ 从站参与了！反馈码可能来自从站而非孪生侧")
            print("              请用 scripts\\3b_start_twin_slave_nocmd.bat "
                  "以不抢答模式启动从站")
        print()

        # ---------- 汇总 ----------
        print("=" * 70)
        all_ok = attribution_ok and feedback_ok and (joints_after is not None)
        print(f"  判据1 归因（HR{HR_CMD_COUNT} 未变）: "
              f"{'✅ 通过' if attribution_ok else '❌ 未通过'}")
        print(f"  判据2 反馈（HR{HR_CMD_FEEDBACK}=={code}）: "
              f"{'✅ 通过' if feedback_ok else '❌ 未通过'}")
        print(f"  判据3 物理（六关节角变化）      : "
              f"{'✅ 通过' if joints_after is not None else '❌ 未通过'}")
        print("=" * 70)
        print(f"总判定: {'✅ 孪生闭环成立' if all_ok else '⚠ 有判据未通过'}")
        if all_ok:
            print()
            print("答辩可陈述：")
            print("  「平台通过 Modbus TCP 下发命令码，Sim IPT 内的脚本")
            print("   接收后驱动 IRB 2600 执行动作，机器人六关节角变化")
            print("   经 Modbus 回传平台。整条链路上，从站受理计数保持不变、")
            print("   反馈码由孪生侧回写、关节角实测变化 —— 三条都可现场复现。」")
        return 0 if all_ok else 1
    finally:
        client.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
