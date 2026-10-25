# -*- coding: utf-8 -*-
"""
孪生联调实时监测 —— 边操作边看，不用截图回报

【为什么需要这个】
孪生闭环有 3 件事要在 Sim IPT 界面里点（开场景、设面板、点【开始】、跑脚本）。
每做一件就要回报一次「做完了」，来回慢且容易漏看细节。

这个脚本**持续刷新**当前状态，把 4 个关键信号直接显示在屏幕上：
  ① Sim IPT 是否已连上 1502        （点【开始】后才连）
  ② 六关节角回传有没有值            （Sim IPT 是否在推）
  ③ 搬运脚本日志是否生成、内容到哪
  ④ 从站是否处于「不抢答」模式      （否则归因判据失效）

操作完看一眼屏幕就知道成了没成，不用等。

【用法】
    双击 scripts\twin_watch.bat
    按 Ctrl+C 或关闭窗口退出。
"""
from __future__ import annotations

import struct
import sys
import time
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PORT = 1502
SLAVE_ID = 1

#: 搬运脚本日志（脚本运行后会写）
PICKPLACE_LOG = Path(r"D:\机器人大赛\pickplace_log.txt")

#: 刷新间隔（秒）
INTERVAL = 1.0


def _clear() -> None:
    """清屏（Windows 控制台）。"""
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def read_joints(cli) -> Optional[List[float]]:
    """读六关节角；失败返回 None。"""
    try:
        regs = cli.read_holding_registers(0, count=12,
                                         device_id=SLAVE_ID).registers
        return [struct.unpack(">f", struct.pack(">HH",
                                                 regs[i * 2],
                                                 regs[i * 2 + 1]))[0]
                for i in range(6)]
    except Exception:
        return None


def read_reg(cli, addr: int) -> Optional[int]:
    try:
        return cli.read_holding_registers(addr, count=1,
                                          device_id=SLAVE_ID).registers[0]
    except Exception:
        return None


def main() -> int:
    from pymodbus.client import ModbusTcpClient

    try:
        cli = ModbusTcpClient("127.0.0.1", port=PORT, timeout=2)
        cli.connect()
    except Exception as e:  # noqa: BLE001
        print(f"! 连不上 127.0.0.1:{PORT} —— {type(e).__name__}")
        print("  请确认已双击 scripts\\3b_start_twin_slave_nocmd.bat")
        print("  （该脚本以「不抢答」模式起从站，把命令通道留给 Sim IPT）")
        return 1

    print("孪生联调实时监测 —— Ctrl+C 退出")
    print("在另一个窗口操作 Sim IPT，这里会实时显示状态。")
    print()

    last_log_mtime = 0.0
    try:
        while True:
            _clear()
            print("=" * 66)
            print("孪生联调实时监测")
            print("=" * 66)
            print(f"时间: {time.strftime('%H:%M:%S')}")
            print()

            # ---- ① 六关节角回传 ----
            joints = read_joints(cli)
            if joints is None:
                print("  [FAIL] 从站读不到数据")
            elif any(abs(v) > 0.001 for v in joints):
                print("  [PASS] 六关节角有回传值")
                print("         A1~A6 = " +
                      ", ".join(f"{v:.3f}" for v in joints))
            else:
                print("  [----] 六关节角全为 0")
                print("         → Sim IPT 没在推。检查：")
                print("           ① 是否已打开 产线搭建2.hemz")
                print("           ② Modbus 面板 127.0.0.1 / 1502 / Slave 00001 / FC 03")
                print("           ③ 是否点过左下角【开始】")

            # ---- ② 命令通道归因状态 ----
            cnt = read_reg(cli, 210)
            fb = read_reg(cli, 204)
            print()
            if cnt == 0:
                print("  [PASS] 从站未受理过命令（HR210 = 0）")
                print("         → 归因判据成立：反馈码若出现，只可能来自孪生侧")
            else:
                print(f"  [WARN] HR210 = {cnt} —— 从站受理过命令！")
                print("         → 从站抢答了，归因失效。请用")
                print("           scripts\\3b_start_twin_slave_nocmd.bat 重启从站")
            if fb:
                print(f"  [INFO] HR204 反馈码当前 = {fb}")

            # ---- ③ 脚本日志 ----
            print()
            if PICKPLACE_LOG.exists():
                mtime = PICKPLACE_LOG.stat().st_mtime
                try:
                    txt = PICKPLACE_LOG.read_text(encoding="utf-8",
                                                 errors="replace")
                except Exception:
                    txt = ""
                lines = [l for l in txt.splitlines() if l.strip()]
                if "(skip)" in txt and len(lines) > 3:
                    print(f"  [FAIL] 日志有内容但全是 (skip) —— 落盘编码有问题")
                else:
                    print(f"  [PASS] 脚本日志已生成（{len(txt)} 字符，"
                          f"{len(lines)} 行）")
                if mtime != last_log_mtime:
                    last_log_mtime = mtime
                    print("         末尾 6 行：")
                    for line in lines[-6:]:
                        print(f"           {line}")
            else:
                print("  [----] 脚本日志尚未生成")
                print("         → 在 Sim IPT 内置脚本编辑器里打开")
                print("           PyCommand\\aiplc_pickplace.py 并运行")

            print()
            print("-" * 66)
            print("下一步：")
            print("  1) Sim IPT 打开场景 产线搭建2.hemz")
            print("  2) Modbus 面板设 127.0.0.1 / 1502 / Slave 00001 / FC 03")
            print("  3) 点左下角【开始】")
            print("  4) 内置脚本编辑器打开 PyCommand\\aiplc_pickplace.py → 运行")
            print("  5) 本窗口应全部变绿 → 再双击 scripts\\verify_twin_closed_loop.bat")
            sys.stdout.flush()
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print()
        print("已退出监测。")
    finally:
        try:
            cli.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
