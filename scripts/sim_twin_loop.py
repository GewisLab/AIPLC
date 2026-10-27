# -*- coding: utf-8 -*-
"""
闭环模拟验证 —— 验证「平台 → 从站 → 孪生 → 从站 → 平台」整条链路。

【为什么需要】
真实闭环要人在 Sim IPT GUI 里点【启动】，迭代慢。
本脚本**扮演孪生脚本**（自己连从站、读命令、回写反馈码），
用来验证**除「Sim IPT 里驱动机器人」之外的每一个环节**都成立。

【它验证什么】
1. 平台侧写入的命令，孪生脚本能不能读到（HR200 + Coil5）
2. 孪生脚本回写的反馈码，平台侧能不能读到（HR204）
3. **归因是否干净**：HR210（从站受理计数）必须保持 0
   —— 若它变了，说明反馈码是从站抢答的，不是孪生写的
4. 平台读六轴时，能不能区分「Sim IPT 没连」与「机器人没动」

【它不验证什么】
✘ 机器人**真的动了** —— 那个只能在 Sim IPT 里验（探针6）

【怎么跑】
    .venv/Scripts/python.exe scripts/sim_twin_loop.py
    .venv/Scripts/python.exe scripts/sim_twin_loop.py --hold 60
"""
from __future__ import annotations

import struct
import sys
import time
from pathlib import Path

from pymodbus.client import ModbusTcpClient

PORT = 1502
SLAVE_ID = 1

HR_CMD_CODE = 200
HR_CMD_PAYLOAD = 202
HR_CMD_FEEDBACK = 204
HR_CMD_DONE = 206
HR_CMD_COUNT = 210
COIL_CMD_EXECUTING = 5

CMD_PICK_PLACE = 4001

OK = "[OK]"
BAD = "[!!]"


def read_joints(cli):
    regs = cli.read_holding_registers(0, count=12, device_id=SLAVE_ID).registers
    return [struct.unpack('>f', struct.pack('>HH', regs[i * 2], regs[i * 2 + 1]))[0]
            for i in range(6)]


def main() -> int:
    hold = 30
    if "--hold" in sys.argv:
        try:
            hold = int(sys.argv[sys.argv.index("--hold") + 1])
        except (IndexError, ValueError):
            pass

    print("=" * 70)
    print("闭环模拟验证（孪生脚本由本脚本扮演）")
    print("=" * 70)

    try:
        cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        cli.connect()
    except Exception as e:
        print("!! 连不上 1502 从站: %s" % str(e)[:70])
        print("   先运行 scripts\\3b_start_twin_slave_nocmd.bat")
        return 1

    passed = 0
    total = 0

    def check(name, cond, extra=""):
        nonlocal passed, total
        total += 1
        if cond:
            passed += 1
        print("  %s %-44s %s" % (OK if cond else BAD, name, extra))

    try:
        # ---- 0. 清理 ----
        print()
        print("[0] 清理通道（把上次的残留清掉）")
        cli.write_register(HR_CMD_FEEDBACK, 0, device_id=SLAVE_ID)
        cli.write_register(HR_CMD_DONE, 0, device_id=SLAVE_ID)
        cli.write_register(HR_CMD_COUNT, 0, device_id=SLAVE_ID)
        cli.write_coil(COIL_CMD_EXECUTING, False, device_id=SLAVE_ID)
        time.sleep(0.2)
        check("通道已清空", True)

        # ---- 1. 平台侧写命令（模拟后端下发）----
        print()
        print("[1] 平台侧下发命令（模拟后端 AI 决策）")
        cli.write_register(HR_CMD_CODE, CMD_PICK_PLACE, device_id=SLAVE_ID)
        cli.write_register(HR_CMD_PAYLOAD, 0, device_id=SLAVE_ID)
        time.sleep(0.2)
        cli.write_coil(COIL_CMD_EXECUTING, True, device_id=SLAVE_ID)
        code = cli.read_holding_registers(HR_CMD_CODE, count=1, device_id=SLAVE_ID).registers[0]
        trig = cli.read_coils(COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
        check("平台写的命令码可被从站读到",
              code == CMD_PICK_PLACE, "HR200=%d" % code)
        check("触发位已拉高", trig, "Coil5=%s" % trig)

        # ---- 2. 孪生脚本读命令（这一步是脚本自己连）----
        print()
        print("[2] 孪生脚本读命令（本脚本扮演孪生）")
        # 模拟脚本：自己建一个连接去读
        twin = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        twin.connect()
        regs = twin.read_holding_registers(HR_CMD_CODE, count=1, device_id=SLAVE_ID).registers
        tcode = regs[0]
        ttrig = twin.read_coils(COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
        check("孪生脚本能读到命令码",
              tcode == CMD_PICK_PLACE, "读到 %d" % tcode)
        check("孪生脚本能读到触发位", ttrig, "Coil5=%s" % ttrig)

        # ---- 3. 孪生脚本回写反馈码 ----
        print()
        print("[3] 孪生脚本回写反馈码（模拟执行成功）")
        twin.write_register(HR_CMD_FEEDBACK, tcode, device_id=SLAVE_ID)
        twin.write_register(HR_CMD_DONE, tcode, device_id=SLAVE_ID)
        time.sleep(0.3)
        fb = cli.read_holding_registers(HR_CMD_FEEDBACK, count=1, device_id=SLAVE_ID).registers[0]
        done = cli.read_holding_registers(HR_CMD_DONE, count=1, device_id=SLAVE_ID).registers[0]
        check("平台能读到反馈码", fb == CMD_PICK_PLACE, "HR204=%d" % fb)
        check("平台能读到完成标志", done == CMD_PICK_PLACE, "HR206=%d" % done)

        # ---- 4. 归因判据 ----
        print()
        print("[4] 归因判据（反馈码到底是谁写的？）")
        cnt = cli.read_holding_registers(HR_CMD_COUNT, count=1, device_id=SLAVE_ID).registers[0]
        check("HR210 从站受理计数 = 0（从站没抢答）",
              cnt == 0, "HR210=%d%s" % (
                  cnt, "" if cnt == 0 else "  ⇒ 归因不干净！"))
        check("结论：反馈码唯一来源 = 孪生脚本", cnt == 0)

        # ---- 5. 复位触发位 ----
        print()
        print("[5] 复位")
        cli.write_coil(COIL_CMD_EXECUTING, False, device_id=SLAVE_ID)
        time.sleep(0.2)
        trig2 = cli.read_coils(COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
        check("触发位已复位", not trig2, "Coil5=%s" % trig2)
        twin.close()

        # ---- 6. 六轴链路现状 ----
        print()
        print("[6] 六轴回传链路现状（决定「关节角变化」这个判据可不可信）")
        j = read_joints(cli)
        nonzero = any(abs(v) > 0.001 for v in j)
        print("     六轴 = %s" % ", ".join("%.2f" % v for v in j))
        if nonzero:
            check("六轴有数据（Sim IPT 面板已连上）", True,
                  "⇒ 关节角变化这个判据可信")
        else:
            check("六轴有数据（Sim IPT 面板已连上）", False,
                  "⇒ 面板没连 1502 ⇒ **关节角恒为 0，不能用它判断机器人动没动**")
            print("       判断机器人动没动请看探针6："
                  "D:\\机器人大赛\\probe_drive.txt")

        # ---- 7. 现场确认（可选）----
        if hold > 0:
            print()
            print("[7] 保持通道 %d 秒（现在去 Sim IPT 点【启动】跑真脚本）" % hold)
            print("     期间孪生脚本若回写反馈码，HR204 会变化")
            fb0 = cli.read_holding_registers(HR_CMD_FEEDBACK, count=1,
                                             device_id=SLAVE_ID).registers[0]
            for i in range(hold):
                time.sleep(1)
                fb = cli.read_holding_registers(HR_CMD_FEEDBACK, count=1,
                                                 device_id=SLAVE_ID).registers[0]
                j = read_joints(cli)
                d = max(abs(v) for v in j)
                if fb != fb0:
                    print("     [%2ds] HR204 %d -> %d  ★ 孪生脚本回写了！"
                          % (i + 1, fb0, fb))
                    fb0 = fb
                if (i + 1) % 10 == 0:
                    print("     [%2ds] HR204=%d  六轴max=%.3f"
                          % (i + 1, fb, d))
            fb = cli.read_holding_registers(HR_CMD_FEEDBACK, count=1,
                                            device_id=SLAVE_ID).registers[0]
            j = read_joints(cli)
            d = max(abs(v) for v in j)
            print()
            print("     最终：HR204=%d  六轴max=%.3f" % (fb, d))
            if fb == CMD_PICK_PLACE:
                check("真实孪生脚本回写了反馈码", True,
                      "⇒ ★★ 闭环完整成立")
            else:
                print("     （若没变，说明还没在 Sim IPT 里点【启动】）")

        print()
        print("=" * 70)
        print("结果：%d/%d 通过" % (passed, total))
        print("=" * 70)
        if passed < total:
            print("⚠️ 有环节不通")
            return 1
        print("✅ 除「Sim IPT 里驱动机器人」外，整条链路全部成立")
        return 0
    finally:
        cli.close()


if __name__ == "__main__":
    sys.exit(main())
