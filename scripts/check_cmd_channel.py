# -*- coding: utf-8 -*-
"""
检查 Sim IPT 侧「命令通道」信号是否已绑定。

【为什么需要】
Sim IPT 的信号绑定**存在 GUI 里**，本地脚本看不到。
⇒ 只能通过**外部观察**来判断绑没绑：
   Sim IPT 是 Modbus **Server**（从站），它把信号值写进 1502 从站。
   ⇒ 若下行信号绑对了，**我们写 HR200 之后，
     Sim IPT 会读到并（按 write 语义）继续持有/回写**；
     反之，Sim IPT 根本不碰 HR200 这段。

【能查到什么】
1. 1502 从站各命令通道寄存器的当前值（我们写进去的）
2. **孪生脚本是否回写了反馈码**（HR204）+ 归因判据（HR210）
3. 关节角（HR0~11）是否在动 —— 这才是 Sim IPT 真的在推送的证据
4. 结论：上行/下行/驱动 各自通没通

【怎么跑】
    .venv/Scripts/python.exe scripts/check_cmd_channel.py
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


def read_joints(cli):
    regs = cli.read_holding_registers(0, count=12, device_id=SLAVE_ID).registers
    out = []
    for i in range(6):
        hi, lo = regs[i * 2], regs[i * 2 + 1]
        out.append(struct.unpack('>f', struct.pack('>HH', hi, lo))[0])
    return out


def main() -> int:
    print("=" * 70)
    print("Sim IPT 命令通道检查")
    print("=" * 70)

    try:
        cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        cli.connect()
    except Exception as e:
        print("!! 连不上 1502 从站: %s" % e)
        print("   请先运行 scripts\\3b_start_twin_slave_nocmd.bat")
        return 1

    try:
        j = read_joints(cli)
        print()
        print("[1] 六关节（上行，HR0~11）")
        for i, v in enumerate(j):
            print("    Axis%d = %9.3f" % (i + 1, v))
        moving = any(abs(v) > 0.001 for v in j)
        if moving:
            print("    ==> 有非零值 ⇒ Sim IPT 在往从站写数据 ✔")
        else:
            print("    ==> 全是 0 ⇒ Sim IPT **没在推送**")
            print("        查：① 面板点【开始】了吗")
            print("            ② 六轴信号的读写模式是 write 吗")
            print("            ③ 面板的 Slave ID / 地址对吗")

        print()
        print("[2] 命令通道（下行，HR200+ / Coil5）")
        rows = [
            ("HR200 命令码", HR_CMD_CODE, 'HR'),
            ("HR202 命令附加值", HR_CMD_PAYLOAD, 'HR'),
            ("HR204 反馈码（孪生脚本回写）", HR_CMD_FEEDBACK, 'HR'),
            ("HR206 完成标志", HR_CMD_DONE, 'HR'),
            ("HR210 从站受理计数（归因判据）", HR_CMD_COUNT, 'HR'),
        ]
        vals = {}
        for name, addr, typ in rows:
            v = cli.read_holding_registers(addr, count=1, device_id=SLAVE_ID).registers[0]
            vals[addr] = v
            print("    %-34s = %d" % (name, v))
        coil = cli.read_coils(COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
        print("    %-34s = %s" % ("Coil5 触发位", coil))

        print()
        print("[3] 判定")
        if vals[HR_CMD_FEEDBACK] == 0:
            print("    反馈码 = 0 ⇒ 孪生脚本**还没执行过**命令")
            print("    下一步：跑 send_pick_cmd.py 下发命令，再到 Sim IPT 点【启动】")
        elif vals[HR_CMD_COUNT] != 0:
            print("    [!] 反馈码有值但 HR210≠0 ⇒ **从站抢答了**，归因不干净")
            print("        查：从站启动是否带 --no-command-worker")
        else:
            print("    [OK] 反馈码=%d 且 HR210=0 ⇒ **反馈码确实来自孪生脚本**"
                  % vals[HR_CMD_FEEDBACK])
            if moving:
                print("    [OK] 关节角有值 ⇒ 机器人动过 ⇒ 上行+驱动都通")
            else:
                print("    [!] 但关节角全 0 ⇒ 上行没通（面板没推数据）")
        return 0
    finally:
        cli.close()


if __name__ == "__main__":
    sys.exit(main())
