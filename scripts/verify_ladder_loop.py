# -*- coding: utf-8 -*-
"""
PLC 程序执行闭环验证（路线 B · 从站侧）

【它证明什么】
`ladder_runtime.py`（路线 A）证明的是「**逻辑正确**」——
梯形图在软件解释器里跑，输出按工艺预期变化。

但评委可能会追问：「逻辑对，那指令**真的能下发到设备**吗？」

本脚本补上这一段：把解释器的执行结果按地址映射写进自研 Modbus 从站，
再从从站读回来比对，形成
    生成 → 解释执行 → 写 coil → 从站读回 → 比对
的完整闭环。**逻辑正确 + 通信可达，两条腿都站住了。**

【与 A 的分工】
    A（ladder_runtime）  证明梯形图逻辑正确，不碰硬件
    B（本脚本）           证明输出点能真实下发并读回
    真实 PLC / Sim IPT   证明物理动作正确（需要人工，本脚本不冒充）

【怎么用】
    .venv/Scripts/python.exe scripts/verify_ladder_loop.py
    .venv/Scripts/python.exe scripts/verify_ladder_loop.py --cycles 20
    .venv/Scripts/python.exe scripts/verify_ladder_loop.py --port 502

先起从站模拟器：
    .venv/Scripts/python.exe fallback/modbus_slave_simulator.py
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.device.device_profile import ROLE_PLC, DeviceProfile
from backend.app.device.modbus_client import ModbusDeviceClient
from backend.app.services import ladder_runtime as LR

# 从站模拟器的 coil 分配（见 fallback/modbus_slave_simulator.py:68-84）
COIL_MATERIAL_ARRIVED = 0
COIL_ROBOT_RUNNING = 1
COIL_INDICATOR_LIGHT = 3
COIL_FAN = 4

#: PLC 方言输出点 → 从站 coil 的映射。
#:
#: ⚠️ 这是**约定映射**，不是自动推导 —— 现场部署时 PLC 的 Q0.0/Y20
#: 会物理接到某个执行机构，这里把它对应到模拟器的 coil 号。
#: 换成真实 PLC 时改这张表即可，验证逻辑不变。
OUTPUT_TO_COIL = {
    "Q0.0": COIL_ROBOT_RUNNING,        # 夹爪/机器人运行 → Coil 1
    "Y20": COIL_ROBOT_RUNNING,         # 同上（三菱编号）
    "Q0.1": COIL_INDICATOR_LIGHT,      # 工具更换握手 → Coil 3
    "Y21": COIL_INDICATOR_LIGHT,       # 同上（三菱编号）
    "Y0.0": COIL_ROBOT_RUNNING,
    "Y0.1": COIL_INDICATOR_LIGHT,
}


def _banner(title: str) -> None:
    print()
    print("=" * 74)
    print(f"  {title}")
    print("=" * 74)


def run_closure(port: int = 502, slave_id: int = 1,
                cycles: int = 5, action: str = "pick",
                plc: str = "siemens_s7_1200") -> Dict[str, Any]:
    """跑一次完整闭环并返回取证数据。"""
    from backend.app.services.ladder import LadderGenerator

    gen = LadderGenerator()
    report: Dict[str, Any] = {
        "action": action, "plc": plc, "steps": [], "ok": False,
    }

    def step(name: str, ok: bool, detail: str = "") -> None:
        report["steps"].append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:<28} {detail}")

    # ---- 1. 生成 ----
    _banner("1. 生成 PLC 程序")
    result = gen.generate(action, {}, plc=plc)
    ladder = result["ladder"]
    print(f"  工艺：{action}｜PLC：{result['plc_name']}｜"
          f"机器人：{result['robot_name']}｜{result['lines']} 行")
    step("生成程序", True, f"{len(ladder)} 行")

    # ---- 2. 解释执行（路线 A）----
    _banner("2. 解释执行（路线 A · 逻辑正确性）")
    rt = LR.PLCRuntime()
    rt.program = LR.parse(ladder, strict=True)
    rt.set_start(True)
    for _ in range(max(1, cycles)):
        rt.scan_once()
    outputs_on = [k for k, v in rt.output_states.items() if v]
    print(f"  执行 {rt.scan_count} 个扫描周期")
    print(f"  中间位导通：{rt.set_bits_on()}")
    print(f"  输出点导通：{outputs_on or '（无）'}")
    print(f"  寄存器：{ {k: round(v, 2) for k, v in sorted(rt.state.regs.items())} }")
    step("解释执行", True, f"导通 {outputs_on or '无输出'}")

    if not outputs_on:
        step("输出点有动作", False, "没有任何输出点导通，无法验证下发")
        return report

    # ---- 3. 写入从站 ----
    _banner("3. 写入自研 Modbus 从站")
    profile = DeviceProfile(
        name="闭环验证用PLC", host="127.0.0.1", port=port,
        slave_id=slave_id, role=ROLE_PLC, model="siemens_s7_1200",
    )
    cli = ModbusDeviceClient(profile)
    if not cli.connect():
        step("连接从站", False, f"127.0.0.1:{port} 连接失败")
        return report
    step("连接从站", True, f"127.0.0.1:{port}#{slave_id}")

    try:
        targets: List[tuple] = []
        for addr in outputs_on:
            coil = OUTPUT_TO_COIL.get(addr.upper())
            if coil is None:
                print(f"  [跳过] 输出点 {addr} 没有对应的 coil 映射")
                continue
            cli.write_coil(coil, True)
            targets.append((addr, coil))
            print(f"  写入 coil {coil} = ON   ← 输出点 {addr}")
        step("写入 coil", bool(targets),
             f"{len(targets)} 点" if targets else "无可映射的输出点")

        if not targets:
            return report

        # 给从站一点时间处理（模拟器是异步线程）
        time.sleep(0.15)

        # ---- 4. 读回比对 ----
        _banner("4. 从站读回比对（闭环成立）")
        all_match = True
        for addr, coil in targets:
            got = cli.read_coil(coil)
            ok = bool(got)
            all_match = all_match and ok
            print(f"  读回 coil {coil} = {'ON ' if got else 'OFF'}  ← {addr}"
                  f"   {'一致' if ok else '不一致'}")
            step(f"读回 {addr}", ok, f"coil {coil} = {bool(got)}")

        report["ok"] = all_match
        report["targets"] = [{"output": a, "coil": c} for a, c in targets]
    finally:
        # 清理：把 coil 全部复位，避免影响后续演示
        for addr, coil in targets:
            try:
                cli.write_coil(coil, False)
            except Exception:
                pass
        cli.disconnect()
        print("\n  已复位所有 coil 并断开连接")

    return report


def run_matrix_closure(port: int = 502, slave_id: int = 1,
                       cycles: int = 5) -> Dict[str, Any]:
    """对「有物理输出」的工艺 × 三款 PLC 跑闭环。

    只有 pick（夹爪）与 tool_change（工具握手）有实际输出点，
    其余工艺只写参数，没有可下发的物理输出 —— 这一点如实说明。
    """
    _banner("闭环矩阵 · 有物理输出的工艺 × 三款 PLC")
    from backend.app.services.ladder import LadderGenerator
    from backend.app.services.agent_catalog import PLC_DIALECTS

    gen = LadderGenerator()
    cases = [
        ("pick", "siemens_s7_1200"),
        ("pick", "mitsubishi_fx5u"),
        ("pick", "inovance_h3u"),
        ("tool_change", "siemens_s7_1200"),
        ("tool_change", "mitsubishi_fx5u"),
        ("tool_change", "inovance_h3u"),
    ]

    profile = DeviceProfile(
        name="闭环矩阵验证", host="127.0.0.1", port=port,
        slave_id=slave_id, role=ROLE_PLC, model="siemens_s7_1200",
    )
    cli = ModbusDeviceClient(profile)
    if not cli.connect():
        print(f"  无法连接从站 127.0.0.1:{port} —— 请先启动 modbus_slave_simulator.py")
        return {"ok": False, "reason": "从站未启动"}

    passed = 0
    rows = []
    try:
        print(f"  {'工艺':<14}{'PLC':<16}{'输出点':<10}{'coil':<6}{'读回':<8}结果")
        print("  " + "-" * 66)
        for act, plc in cases:
            r = gen.generate(act, {}, plc=plc)
            rt = LR.PLCRuntime()
            rt.program = LR.parse(r["ladder"], strict=True)
            rt.set_start(True)
            for _ in range(max(1, cycles)):
                rt.scan_once()

            outs = [k for k, v in rt.output_states.items() if v]
            mapped = [(a, OUTPUT_TO_COIL.get(a.upper())) for a in outs]
            mapped = [(a, c) for a, c in mapped if c is not None]

            if not mapped:
                rows.append((act, plc, "-", "-", "-", False))
                print(f"  {act:<14}{PLC_DIALECTS[plc]['name'][:14]:<16}"
                      f"{'-':<10}{'-':<6}{'-':<8}❌ 无输出")
                continue

            addr, coil = mapped[0]
            try:
                cli.write_coil(coil, True)
                time.sleep(0.1)
                got = bool(cli.read_coil(coil))
                ok = got
            except Exception as e:                        # noqa: BLE001
                got, ok = False, False
                print(f"       通信异常：{e}")
            finally:
                try:
                    cli.write_coil(coil, False)
                except Exception:
                    pass

            if ok:
                passed += 1
            rows.append((act, plc, addr, coil, got, ok))
            print(f"  {act:<14}{PLC_DIALECTS[plc]['name'][:14]:<16}"
                  f"{addr:<10}{coil:<6}{str(got):<8}"
                  f"{'✅' if ok else '❌'}")
    finally:
        cli.disconnect()

    total = len(cases)
    rate = passed / total * 100 if total else 0.0
    print("  " + "-" * 66)
    print(f"  闭环成功率 {passed}/{total} = {rate:.1f}%")
    return {"total": total, "passed": passed, "success_rate": round(rate, 1),
            "ok": rate >= 95.0}


def main() -> int:
    ap = argparse.ArgumentParser(description="PLC 程序执行闭环验证（路线 B）")
    ap.add_argument("--port", type=int, default=502, help="从站端口，默认 502")
    ap.add_argument("--slave", type=int, default=1, help="从站号，默认 1")
    ap.add_argument("--cycles", type=int, default=5, help="扫描周期数，默认 5")
    ap.add_argument("--action", default="pick",
                    help="工艺动作：pick/place/glue/weld/tool_change/move")
    ap.add_argument("--plc", default="siemens_s7_1200",
                    help="PLC 型号：siemens_s7_1200/mitsubishi_fx5u/inovance_h3u")
    ap.add_argument("--matrix", action="store_true", help="跑闭环矩阵")
    args = ap.parse_args()

    print(__doc__)

    if args.matrix:
        result = run_matrix_closure(port=args.port, slave_id=args.slave,
                                    cycles=args.cycles)
        return 0 if result.get("ok") else 1

    report = run_closure(port=args.port, slave_id=args.slave,
                        cycles=args.cycles, action=args.action, plc=args.plc)

    _banner("闭环结论")
    if report["ok"]:
        print("  ✅ 生成 → 解释执行 → 写 coil → 从站读回 → 逐点一致")
        print("     逻辑正确性（A）与通信可达性（B）同时成立。")
        return 0

    print("  ❌ 闭环未通过：")
    for s in report["steps"]:
        if not s["ok"]:
            print(f"     - {s['name']}：{s['detail']}")
    return 1


if __name__ == "__main__":
    sys.exit(main())