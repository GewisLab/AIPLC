# -*- coding: utf-8 -*-
"""
实时监控搬运执行（后台跑，用户在 Sim IPT 点【启动】时能看到实时反馈）。

【为什么需要】
搬运是多步的（移到工件上方 → 下降 → 抓取 → 抬升 → 移到工位 → 放下 → 回原点），
单看最终结果不知道卡在哪一步。
⇒ 本脚本持续打印：六轴角度变化 + 反馈码 + 日志文件里的关键行。

【怎么跑】
    .venv/Scripts/python.exe scripts/watch_pickplace.py
"""
from __future__ import annotations

import re
import struct
import sys
import time
from pathlib import Path

from pymodbus.client import ModbusTcpClient

PORT = 1502
SLAVE_ID = 1
LOG = Path(r"D:\机器人大赛\pickplace_log.txt")

KEY = re.compile(r"(\[motion\]|尝试 |OK |Reach|Move|grab|release|收到命令码|"
                 r"驱动成功|最大关节变化|执行后关节角|工件|!!)")


def main() -> int:
    try:
        cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        cli.connect()
    except Exception as e:
        print("!! 连不上 1502 从站: %s" % str(e)[:70])
        return 1

    print("=" * 66)
    print("搬运执行监控（60 秒）")
    print("=" * 66)
    print("  现在到 Sim IPT 点【启动】跑 aiplc_pickplace_single_v8.py")
    print()

    log_pos = 0
    j_prev = None
    t0 = time.time()
    fb = 0
    while time.time() - t0 < 60:
        # 日志新增行
        try:
            if LOG.exists():
                txt = LOG.read_text(encoding='utf-8', errors='replace')
                lines = txt.split('\n')
                if len(lines) > log_pos:
                    for ln in lines[log_pos:]:
                        if ln.strip() and KEY.search(ln):
                            print("  [日志] %s" % ln.strip()[:88])
                    log_pos = len(lines)
        except Exception:
            pass

        # 六轴
        try:
            r = cli.read_holding_registers(0, count=12, device_id=SLAVE_ID).registers
            j = [struct.unpack('>f', struct.pack('>HH', r[i * 2], r[i * 2 + 1]))[0]
                 for i in range(6)]
            if j != j_prev:
                d = (max(abs(j[k] - j_prev[k]) for k in range(6))
                     if j_prev else 0.0)
                print("  [%4.1fs] 六轴 = %s   (变化 %.2f 度)"
                      % (time.time() - t0,
                         ' '.join('%7.2f' % v for v in j), d))
                j_prev = j
        except Exception:
            pass

        fb = cli.read_holding_registers(204, count=1, device_id=SLAVE_ID).registers[0]
        if fb:
            print()
            print("  ★ 收到反馈码 %d ⇒ 孪生脚本执行完毕" % fb)
            time.sleep(1.5)
            try:
                txt = LOG.read_text(encoding='utf-8', errors='replace')
                print()
                print("  ---- 日志末尾 ----")
                for ln in txt.strip().split('\n')[-18:]:
                    print("  " + ln[:88])
            except Exception:
                pass
            cli.close()
            return 0
        time.sleep(0.6)

    print()
    print("  (60 秒到，没有收到反馈码)")
    print("  看 D:\\机器人大赛\\pickplace_log.txt 找卡在哪一步")
    cli.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
