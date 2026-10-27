# -*- coding: utf-8 -*-
"""
下发一条搬运命令给 Sim IPT 里的孪生脚本（**只写命令，不碰反馈码**）。

【为什么单独写这个】
`scripts/verify_command_loop.py` 的第 5 步会**代平台写反馈码**
（模拟"从站已受理"）⇒ 会污染归因：
一旦它写了 HR204=4001，就无法判断这个 4001 是
  · Sim IPT 脚本真的执行成功了，还是
  · 验证脚本自己写的
⇒ 违背我们的归因原则（反馈码必须唯一来源 = 孪生脚本）。

本脚本**只做主站该做的事**：
  1. 清反馈码 HR204 = 0
  2. 写命令码 HR200 = <命令码>
  3. 写命令附加值 HR202
  4. 拉高触发位 Coil5 = 1
  5. 等待孪生脚本回写 HR204（**只读，不写**）
  6. 打印反馈码 + **HR210 归因判据** + 关节角变化

【★ 归因判据（2026-10-27 实测踩坑）】
2026-10-27 第一次跑，反馈码 0.5 秒就回来了 —— 但 `pickplace_log.txt`
根本没更新 ⇒ 那个 4001 **不是孪生脚本写的**，是从站抢答的。
根因：1502 端口的从站启动时**漏了 `--no-command-worker`**，
      而且**每个端口跑了两个实例** ⇒ 反馈码来源随机。

⇒ 所以本脚本额外监控 **HR210（从站受理计数）**：
   · HR210 保持 0 ⇒ 从站没受理 ⇒ 反馈码**只能**来自孪生脚本 ✔
   · HR210 ≠ 0    ⇒ 从站也受理了 ⇒ 归因不干净 ⚠

【用法】
    .venv/Scripts/python.exe scripts/send_pick_cmd.py
    .venv/Scripts/python.exe scripts/send_pick_cmd.py 4001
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
HR_SLAVE_ACCEPTED = 210      # 从站受理计数（归因判据）
COIL_CMD_EXECUTING = 5

CMD_PICK_PLACE = 4001
CMD_GO_HOME = 4002


def read_joints(cli):
    """读六关节角（HR0~11，REAL 各占 2 寄存器，ABCD 字节序）。"""
    regs = cli.read_holding_registers(0, count=12, device_id=SLAVE_ID).registers
    out = []
    for i in range(6):
        hi = regs[i * 2]
        lo = regs[i * 2 + 1]
        out.append(struct.unpack('>f', struct.pack('>HH', hi, lo))[0])
    return out


def main() -> int:
    code = int(sys.argv[1]) if len(sys.argv) > 1 else CMD_PICK_PLACE
    payload = int(sys.argv[2]) if len(sys.argv) > 2 else 0

    print("=" * 68)
    print("下发搬运命令 -> Sim IPT 孪生脚本")
    print("=" * 68)
    print("目标端口 %d  从站 %d  命令码 %d" % (PORT, SLAVE_ID, code))

    try:
        cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        cli.connect()
    except Exception as e:
        print("!! 连不上从站 %d: %s" % (PORT, e))
        print("   请先运行 scripts\\3b_start_twin_slave_nocmd.bat")
        print("   ★ 必须带 --no-command-worker，否则从站会抢答反馈码")
        return 1

    try:
        j0 = read_joints(cli)
        print("  下发前关节角 = %s" % ", ".join("%.2f" % v for v in j0))

        # ---- 1. 清反馈码（保证后面读到的 4001 一定来自孪生脚本）----
        cli.write_register(HR_CMD_FEEDBACK, 0, device_id=SLAVE_ID)
        cli.write_register(HR_CMD_DONE, 0, device_id=SLAVE_ID)
        cli.write_register(HR_SLAVE_ACCEPTED, 0, device_id=SLAVE_ID)
        cli.write_coil(COIL_CMD_EXECUTING, False, device_id=SLAVE_ID)
        time.sleep(0.2)

        # ---- 2~4. 写命令 + 拉触发位 ----
        cli.write_register(HR_CMD_CODE, code, device_id=SLAVE_ID)
        cli.write_register(HR_CMD_PAYLOAD, payload, device_id=SLAVE_ID)
        time.sleep(0.2)
        cli.write_coil(COIL_CMD_EXECUTING, True, device_id=SLAVE_ID)
        print("  已写 HR200=%d, HR202=%d, Coil5=1" % (code, payload))
        print()
        print("  ★★ 现在到 Sim IPT 点【启动】跑一次脚本 ★★")
        print("     （脚本是单次执行模式：命令已就位，点一次即可）")
        print()

        # ---- 5. 等待反馈码（只读！）----
        fb = 0
        hr210 = 0
        for i in range(120):
            time.sleep(0.5)
            fb = cli.read_holding_registers(
                HR_CMD_FEEDBACK, count=1, device_id=SLAVE_ID).registers[0]
            trig = cli.read_coils(
                COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
            hr210 = cli.read_holding_registers(
                HR_SLAVE_ACCEPTED, count=1, device_id=SLAVE_ID).registers[0]
            j = read_joints(cli)
            d = max(abs(j[k] - j0[k]) for k in range(6))
            if i % 4 == 0 or fb == code:
                print("  [%5.1fs] HR204=%-6d HR210=%-3d Coil5=%-5s 关节角变化=%.3f"
                      % ((i + 1) * 0.5, fb, hr210, trig, d))
            if fb == code:
                print()
                print("  孪生脚本回写了反馈码 %d" % fb)
                if hr210 != 0:
                    print("  [X] HR210=%d != 0 => **从站也受理了**，"
                          "归因不干净！" % hr210)
                else:
                    print("  [OK] HR210=0 => 从站未受理 => "
                          "**这个反馈码确实来自孪生脚本**")
                # 再等一会，看机器人动完
                for _ in range(30):
                    time.sleep(0.5)
                    j2 = read_joints(cli)
                    d2 = max(abs(j2[k] - j0[k]) for k in range(6))
                    if d2 > d:
                        d = d2
                print("  最终关节角最大变化 = %.3f 度" % d)
                if d > 0.05:
                    print("  [OK] 机器人**确实动了** => 驱动链 + 闭环都成立")
                else:
                    print("  [!] 关节角几乎没变 —— 反馈码回了但机器人没动")
                return 0
            if i == 8:
                print("  (还没收到反馈码 —— 请到 Sim IPT 点【启动】跑一次脚本)")

        print()
        print("  [X] 超时：没收到反馈码（HR204 仍是 %d）" % fb)
        print("    可能原因：")
        print("      1) 没在 Sim IPT 里点【启动】")
        print("      2) 脚本卡在某个 API（看 D:\\机器人大赛\\pickplace_log.txt）")
        return 1
    finally:
        cli.close()


if __name__ == "__main__":
    sys.exit(main())
