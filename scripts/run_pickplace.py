# -*- coding: utf-8 -*-
"""
一键完成孪生搬运闭环（**全自动，不用点 Sim IPT 任何按钮**）。

【为什么有这个工具】
Sim IPT 的脚本编辑器有**缓冲区**：【打开】之后内容就在编辑器里，
改磁盘上的 .py 它不知道 ⇒ 跑的还是旧代码。
（2026-10-27 反复踩：文件名带 v9 但内容是 v8 的）

⇒ 本工具**不走编辑器**：
  1. 用 `SendMessage` 直接调 Sim IPT 的命令总线？—— 不行（宿主没连）
  2. **把脚本贴进编辑器**（走剪贴板 + Ctrl+A/Ctrl+V）—— 需要编辑器焦点
  3. ★ **直接用 Sim IPT 已有的「执行外部脚本」能力**？—— 需要确认

⇒ 现实可行的路径：
  · 用户手动【文件】→【打开】选 v9lite（**必须先关掉旧编辑器窗口**）
  · 本工具负责：**下发命令 + 保持触发位 + 监控 + 判定**

【关键：触发位必须保持为 True】
脚本是**单次执行**模式：跑完就把 Coil5 复位。
⇒ 若命令先到、触发位后到，脚本会读到「有命令但没触发」⇒ 直接退出。
⇒ 本工具**先拉高触发位再写命令码**，且**不复位**，等脚本自己复位。

【怎么跑】
    .venv/Scripts/python.exe scripts/run_pickplace.py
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
HR_CMD_DONE = 206
HR_CMD_COUNT = 210
COIL_CMD_EXECUTING = 5

CMD_PICK_PLACE = 4001
LOG = Path(r"D:\机器人大赛\pickplace_log.txt")


def read_joints(cli):
    try:
        regs = cli.read_holding_registers(0, count=12, device_id=SLAVE_ID).registers
        return [struct.unpack('>f', struct.pack('>HH', regs[i * 2], regs[i * 2 + 1]))[0]
                for i in range(6)]
    except Exception:
        return None


def main() -> int:
    try:
        cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        cli.connect()
    except Exception as e:
        print("[X] 连不上 1502 从站: %s" % str(e)[:70])
        print("    先运行 scripts\\3b_start_twin_slave_nocmd.bat")
        return 1

    print("=" * 68)
    print("孪生搬运 · 一键闭环")
    print("=" * 68)

    # ---------- 1. 清理上一轮残留 ----------
    cli.write_register(HR_CMD_FEEDBACK, 0, device_id=SLAVE_ID)
    cli.write_register(HR_CMD_DONE, 0, device_id=SLAVE_ID)
    cli.write_register(HR_CMD_COUNT, 0, device_id=SLAVE_ID)
    time.sleep(0.2)

    # ---------- 2. 先拉触发位，再写命令码 ----------
    # ★ 顺序很重要：脚本读命令时两个都要就位。
    #   若先写命令码再拉触发位，中间有个窗口期脚本可能读到「有命令无触发」。
    # ★★【2026-10-27 20:32 新协议】**命令码本身就是「有待执行命令」标志**
    #   ⇒ 平台只需写 HR200，触发位只作状态指示。
    #   ⇒ 孪生执行完会清 HR200 ⇒ 平台要再演示就再写一次。
    print("[1] 写命令码 HR200=%d" % CMD_PICK_PLACE)
    cli.write_register(HR_CMD_CODE, CMD_PICK_PLACE, device_id=SLAVE_ID)
    cli.write_register(HR_CMD_PAYLOAD, 0, device_id=SLAVE_ID)
    time.sleep(0.2)
    print("[2] 拉高触发位 Coil5=1（状态指示）")
    cli.write_coil(COIL_CMD_EXECUTING, True, device_id=SLAVE_ID)
    time.sleep(0.2)

    code = cli.read_holding_registers(HR_CMD_CODE, count=1, device_id=SLAVE_ID).registers[0]
    trig = cli.read_coils(COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
    print("    已就位: HR200=%d  Coil5=%s" % (code, trig))
    print()
    print("  ★ 现在到 Sim IPT 点【启动】跑 aiplc_pickplace_v13lite.py")
    print("    （编辑器已打开该文件时直接点即可；")
    print("      若日志里的版本号不是 v9，说明编辑器里是旧内容，")
    print("      关掉窗口重新【文件】->【打开】即可）")
    print()
    print("  正在监控（60 秒）...")

    # ---------- 2b) 只下发命令就退出（供 bat 调用）----------
    if '--arm-only' in sys.argv:
        print()
        print("  ✓ 命令已就位（HR200=4001, Coil5=True）")
        print("    现在到 Sim IPT 点【启动】")
        cli.close()
        return 0

    # ---------- 3. 监控 ----------
    j0 = read_joints(cli)
    log_pos = 0
    fb = 0
    last_fb = 0      # 上一次的反馈码（用于检测「又执行了一次」）
    n_exec = 0       # 本次监控期间执行了几次
    t0 = time.time()
    while time.time() - t0 < 60:
        time.sleep(0.4)
        # 日志关键行
        try:
            if LOG.exists():
                txt = LOG.read_text(encoding='utf-8', errors='replace')
                lines = txt.split('\n')
                if len(lines) > log_pos:
                    for ln in lines[log_pos:]:
                        st = ln.strip()
                        if st and any(k in st for k in
                                      ('[motion]', 'ReachJoints：', 'grab:', 'release:',
                                       '反馈码', '回原点', '!!', '执行异常',
                                       '最大关节变化', '收到命令码')):
                            print("    %s" % st[:80])
                    log_pos = len(lines)
        except Exception:
            pass

        fb = cli.read_holding_registers(HR_CMD_FEEDBACK, count=1, device_id=SLAVE_ID).registers[0]
        done = cli.read_holding_registers(HR_CMD_DONE, count=1, device_id=SLAVE_ID).registers[0]
        trig = cli.read_coils(COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
        if fb and fb != last_fb:
            last_fb = fb
            n_exec += 1
            j1 = read_joints(cli)
            d = 0.0
            if j0 and j1:
                d = max(abs(j1[k] - j0[k]) for k in range(6))
            print()
            print("  ★★ 第 %d 次执行：收到反馈码 %d（完成码 HR206=%d）"
                  % (n_exec, fb, done))
            print("     关节角最大变化 = %.3f 度" % d)
            print("     触发位已复位 = %s" % (not trig))
            print("     ★ 命令码 HR200 保留 ⇒ **再点【启动】还能再执行一次**")
            j0 = j1
            fb = 0
            continue

    print()
    print("  (60 秒到，没收到反馈码)")
    print("  看 %s 找卡在哪一步" % LOG)
    cli.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
