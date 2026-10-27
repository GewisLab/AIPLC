# -*- coding: utf-8 -*-
"""
**全自动**跑一次孪生闭环：下发命令 → 点 Sim IPT 的【启动】→ 判定结果。

【为什么需要】
之前每次联调都要人守着点【启动】。现在已实测能**直接操作 Sim IPT 界面**
（见 sim_automation.py），于是整条链可以一条命令跑完。

【流程】
1. 检查 1502 从站在不在（不在就报错提示）
2. 清命令通道
3. 写 HR200=<命令码> + Coil5=1
4. 把 Sim IPT 的脚本编辑器置顶，**点【启动】**
5. 等反馈码 HR204 + 关节角变化，打印判定

【用法】
    .venv/Scripts/python.exe scripts/auto_closed_loop.py
    .venv/Scripts/python.exe scripts/auto_closed_loop.py 4001
"""
from __future__ import annotations

import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pymodbus.client import ModbusTcpClient

import sim_automation as sa

PORT = 1502
SLAVE_ID = 1
HR_CMD_CODE = 200
HR_CMD_FEEDBACK = 204
HR_CMD_DONE = 206
HR_CMD_COUNT = 210
COIL_CMD_EXECUTING = 5

CMD_PICK_PLACE = 4001

# Sim IPT 里显示六轴角度的 6 个 EDIT 控件
JOINT_EDITS = (68672, 68674, 68676, 68678, 68680, 68682)


def read_joints_cli(cli):
    regs = cli.read_holding_registers(0, count=12, device_id=SLAVE_ID).registers
    return [struct.unpack('>f', struct.pack('>HH', regs[i * 2], regs[i * 2 + 1]))[0]
            for i in range(6)]


def read_joints_gui():
    """从 Sim IPT 界面读六轴显示值（进程外也能读到它在显示什么）。"""
    import win32gui
    out = []
    for h in JOINT_EDITS:
        try:
            t = win32gui.GetWindowText(h)
            out.append(float(t) if t else 0.0)
        except Exception:
            out.append(0.0)
    return out


def main() -> int:
    code = int(sys.argv[1]) if len(sys.argv) > 1 else CMD_PICK_PLACE

    print("=" * 68)
    print("全自动闭环：下发命令 -> 点【启动】-> 判定")
    print("=" * 68)

    # ---- 1. 从站 ----
    try:
        cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        cli.connect()
    except Exception as e:
        print("[X] 连不上 1502 从站: %s" % str(e)[:60])
        print("    先起从站：scripts\\3b_start_twin_slave_nocmd.bat")
        return 1
    print("[1] 1502 从站 ✔")

    # ---- 2. 找编辑器 ----
    ed = sa.find_editor()
    if not ed:
        print("[X] 没找到 Sim IPT 的脚本编辑器窗口")
        print("    请先在 Sim IPT 里【文件】->【打开】选一个 .py")
        return 1
    import win32gui
    print("[2] 编辑器：%s" % win32gui.GetWindowText(ed))

    # ---- 3. 清通道 + 下发 ----
    print("[3] 下发命令 HR200=%d + Coil5=1" % code)
    cli.write_register(HR_CMD_FEEDBACK, 0, device_id=SLAVE_ID)
    cli.write_register(HR_CMD_DONE, 0, device_id=SLAVE_ID)
    cli.write_register(HR_CMD_COUNT, 0, device_id=SLAVE_ID)
    cli.write_coil(COIL_CMD_EXECUTING, False, device_id=SLAVE_ID)
    time.sleep(0.2)
    cli.write_register(HR_CMD_CODE, code, device_id=SLAVE_ID)
    time.sleep(0.2)
    cli.write_coil(COIL_CMD_EXECUTING, True, device_id=SLAVE_ID)
    time.sleep(0.3)
    print("    已下发 ✔")

    # ---- 4. 点【启动】----
    print("[4] 点 Sim IPT 的【启动】...")
    sa.bring_to_front(ed)
    # 「启动」是工具栏第 3 个文字块（文件/保存/启动）
    btn = None
    for _ in range(6):
        btns = sa.find_buttons(ed)
        if len(btns) >= 3:
            btn = btns[2]
            break
        time.sleep(0.5)
    if not btn:
        print("    [X] 识别不到【启动】按钮")
        print("        工具栏按钮数 = %d" % len(btns))
        print("        （需要 Sim IPT 窗口在前台可见）")
        return 1
    print("    按钮位置 (%d, %d) → 点击" % (btn[2], btn[3]))
    sa.click_at(btn[2], btn[3])
    print("    已点击")

    # ---- 5. 等结果 ----
    print("[5] 等待反馈码与关节角...")
    j0_cli = read_joints_cli(cli)
    j0_gui = read_joints_gui()
    print("    点击前 六轴(从站) = %s" % ["%.2f" % v for v in j0_cli])
    print("    点击前 六轴(界面) = %s" % ["%.2f" % v for v in j0_gui])

    fb = 0
    hr210 = 0
    for i in range(60):
        time.sleep(0.5)
        fb = cli.read_holding_registers(HR_CMD_FEEDBACK, count=1, device_id=SLAVE_ID).registers[0]
        hr210 = cli.read_holding_registers(HR_CMD_COUNT, count=1, device_id=SLAVE_ID).registers[0]
        j1 = read_joints_cli(cli)
        d = max(abs(j1[k] - j0_cli[k]) for k in range(6))
        if i % 4 == 0 or fb == code:
            print("    [%4.1fs] HR204=%-6d HR210=%-3d 六轴变化=%.3f"
                  % ((i + 1) * 0.5, fb, hr210, d))
        if fb == code:
            break

    print()
    print("=" * 68)
    j1_gui = read_joints_gui()
    j1_cli = read_joints_cli(cli)
    print("最终六轴(从站) = %s" % ["%.2f" % v for v in j1_cli])
    print("最终六轴(界面) = %s" % ["%.2f" % v for v in j1_gui])
    print()
    if fb == code:
        print("[OK] 孪生脚本回写反馈码 %d ⇒ 命令下行通道成立" % fb)
        if hr210 == 0:
            print("[OK] HR210=0 ⇒ 从站未受理 ⇒ 反馈码**唯一来源是孪生脚本**")
        else:
            print("[!] HR210=%d ⇒ 从站也受理了，归因不干净" % hr210)
        return 0
    print("[X] 没收到反馈码（HR204=%d）" % fb)
    print("    看 D:\\机器人大赛\\pickplace_log.txt 找卡在哪一步")
    return 1


if __name__ == "__main__":
    sys.exit(main())
