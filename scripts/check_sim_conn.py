# -*- coding: utf-8 -*-
"""
诊断 Sim IPT ↔ 自研从站的连接状态（**只读，不改任何东西**）。

【为什么需要】
2026-10-27 实测发现 Sim IPT（PID 18052）**一个 TCP 连接都没有** ——
它根本没连上 1502 从站 ⇒ 六轴读出来全是 0、命令通道也读不到。
而症状（读数为 0）与「信号没绑好」**完全一样**，极易误判。

⇒ 这个脚本把「Sim IPT 到底连没连、面板参数对不对」一次性查清。

【查什么】
1. 1502 端口谁在监听（从站起没起）
2. **Sim IPT 进程有没有连到 1502**（这是最关键的一条）
3. 后端 uvicorn 有没有连（对照）
4. 从站里六轴寄存器是否有非零值（Sim IPT 在推数据的话会有值）
5. 命令通道寄存器的状态

【怎么跑】
    .venv/Scripts/python.exe scripts/check_sim_conn.py
"""
from __future__ import annotations

import struct
import subprocess
import sys
import time
from pathlib import Path

from pymodbus.client import ModbusTcpClient

PORT = 1502
SLAVE_ID = 1


def ps_lines(cmd: list) -> list:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20)
        return [l for l in (r.stdout or "").splitlines() if l.strip()]
    except Exception:
        return []


def find_simipt_pids() -> list:
    """
    找 Sim IPT 进程（返回 PID 列表）。

    ⚠️ 本机 **wmic 不可用**（FileNotFoundError）⇒ 改用 `tasklist`。
    ⚠️ 也不能用 tasklist 的表格格式（进程名 `Sim IPT.exe` 含空格会错位）
    ⇒ 用 CSV 格式 `/FO CSV /NH`，按 `","` 切分，第 1 个是映像名、第 2 个是 PID。
    """
    pids = []
    for line in ps_lines(["tasklist", "/FO", "CSV", "/NH"]):
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) < 2:
            continue
        image, pid = parts[0], parts[1]
        if "sim" in image.lower() and pid.isdigit():
            pids.append(int(pid))
    return pids


def tcp_conns(port: int) -> list:
    """列出连到该端口的连接（本地端口=port 表示监听方）。"""
    out = []
    for line in ps_lines(["netstat", "-ano"]):
        if ":%d " % port in line or ":%d\t" % port in line:
            out.append(line.strip())
    return out


def read_joints(cli):
    regs = cli.read_holding_registers(0, count=12, device_id=SLAVE_ID).registers
    return [struct.unpack('>f', struct.pack('>HH', regs[i * 2], regs[i * 2 + 1]))[0]
            for i in range(6)]


def main() -> int:
    print("=" * 70)
    print("Sim IPT 连接诊断")
    print("=" * 70)

    # ---- 1. 从站在不在 ----
    print()
    print("[1] 1502 端口")
    try:
        cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
        cli.connect()
        print("    从站在监听 ✔")
    except Exception as e:
        print("    [X] 从站没起来: %s" % str(e)[:70])
        print("        运行 scripts\\3b_start_twin_slave_nocmd.bat")
        return 1

    try:
        # ---- 2. 谁连着 1502 ----
        print()
        print("[2] 谁连着 1502（netstat 实测）")
        conns = tcp_conns(PORT)
        if not conns:
            print("    没有任何连接")
        for c in conns[:10]:
            print("    %s" % c[:110])

        # ---- 3. Sim IPT 进程 ----
        print()
        print("[3] Sim IPT 进程")
        pids = find_simipt_pids()
        if not pids:
            print("    [X] 没找到 Sim IPT 进程（是不是没开着？）")
        else:
            print("    PID: %s" % pids)
            connected = False
            for pid in pids:
                sub = [c for c in ps_lines(
                    ["netstat", "-ano", "-p", "tcp"]) if c.rstrip().endswith(str(pid))]
                for c in sub:
                    if ":%d" % PORT in c and "ESTABLISHED" in c.upper():
                        connected = True
                        print("    [OK] Sim IPT 已连上 1502：%s" % c.strip()[:100])
            if not connected:
                print("    [X] Sim IPT **没有连上 1502**")
                print("        ⇒ 这就是六轴读到全 0 的原因")
                print("        修：左下角 Modbus 面板填 127.0.0.1 / %d / "
                      "Slave 00001，然后点【开始】" % PORT)

        # ---- 4. 六轴有没有数据 ----
        print()
        print("[4] 六轴寄存器 HR0~11")
        j = read_joints(cli)
        print("    %s" % ", ".join("A%d=%.3f" % (i + 1, v) for i, v in enumerate(j)))
        if any(abs(v) > 0.001 for v in j):
            print("    ==> 有非零值 ⇒ Sim IPT 在往从站写数据 ✔")
        else:
            print("    ==> 全是 0 ⇒ 没数据进来")
            print("        查：① 面板点【开始】了吗 ② 读写模式是 write 吗")
            print()
            print("    ⚠ 注意：这条读数链路目前是断的")
            print("    ⇒ 六轴恒为 0 **不能用来判断机器人动没动**")
            print("    ⇒ 判断机器人动没动，要看探针6（probe_drive.py）的输出：")
            print("       它在 Sim IPT 进程内直接读关节角，不依赖从站回传。")

        # ---- 5. 命令通道 ----
        print()
        print("[5] 命令通道")
        for name, addr in (("HR200 命令码", 200), ("HR202 附加值", 202),
                           ("HR204 反馈码", 204), ("HR206 完成码", 206),
                           ("HR210 从站受理计数", 210)):
            v = cli.read_holding_registers(addr, count=1, device_id=SLAVE_ID).registers[0]
            print("    %-22s = %d" % (name, v))
        print("    %-22s = %s" % ("Coil5 触发位",
                                  cli.read_coils(5, count=1, device_id=SLAVE_ID).bits[0]))

        print()
        print("=" * 70)
        print("下一步：")
        print("  ① Sim IPT 面板点【开始】（先让它连上 1502）")
        print("  ② 再跑 scripts\\send_pick_cmd.py 下发命令")
        print("  ③ 到 Sim IPT 点【启动】跑 aiplc_pickplace_v5.py")
        print("=" * 70)
        return 0
    finally:
        cli.close()


if __name__ == "__main__":
    sys.exit(main())
