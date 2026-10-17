"""
孪生从站探测器—— 自动找出 Sim IPT 等数字孪生软件监听的 Modbus 端口

【为什么需要这个】
对接 Sim IPT 时最大的摩擦是「不知道它监听的端口是多少」。
手动翻界面找容易错，找错了现象是「连不上」，
但看不出到底是没有从站、端口写错、还是站号填错。

本脚本一次性把话说清楚：
  1. 找出 Sim IPT 进程名下所有 LISTENING 端口
  2. 对每个候选端口做真实 Modbus 读操作（读HR0~5）
  3. 试站号 1 / 2 / 3（有的软件默认站号不是 1）
  4. 打印结论：该用哪个 host:port:slave_id，以及读到的传感器值

【用法】
    双击 tools\find_twin_slave.bat
    或命令行：
        .venv\\Scripts\\python.exe tools\\find_twin_slave.py

【只读，不写】
本脚本只发读请求（FC03），不会修改任何寄存器，
不会干扰现场设备，也不会把测试值写进 PLC。
这一点很重要——比赛现场不允许改配置。
"""

import re
import socket
import subprocess
import sys
from pathlib import Path

# 把项目根目录加进 sys.path，才能 import 项目的编解码
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    from pymodbus.client import ModbusTcpClient
    from backend.app.device.codec import decode_real
except ImportError:
    print("[ERROR] 缺少依赖，请先运行 scripts\\install_env.bat")
    sys.exit(1)

HOST = "127.0.0.1"

# 候选站号。Sim IPT 截图里是 1，但现场 PLC 可能是别的。
SLAVE_IDS = [1, 2, 3]

# 除了从进程里查端口，这些也一并探测（软件可能不以自身进程名监听）
FALLBACK_PORTS = [502, 1502, 5020, 5021, 5032, 4800, 8080]


def list_listening_ports(pid: int) -> list[int]:
    """按 PID 查出该进程所有 LISTENING 端口。"""
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True,
            encoding="utf-8", errors="ignore", timeout=10,
        ).stdout
    except Exception as e:                      # noqa: BLE001
        print(f"[警告] netstat 执行失败：{e}")
        return []

    ports: list[int] = []
    for line in out.splitlines():
        if "LISTENING" not in line:
            continue
        parts = line.split()
        if len(parts) < 5 or parts[-1] != str(pid):
            continue
        m = re.search(r":(\d+)\s*$", parts[1])
        if m:
            p = int(m.group(1))
            if p not in ports:
                ports.append(p)
    return ports


def find_sim_processes() -> list[tuple[int, str]]:
    """
    找出名字里带 Sim 或 IPT 的进程（数字孪生软件）。

    ⚠️ 这里踩过一个坑：tasklist 的输出格式**取决于怎么调用**——
      - 用 Bash 直接跑时是 CSV：  "Sim IPT.exe","19868","Console","1","242,388 K"
      - 用 subprocess 在 Windows 上跑时是**表格**：Sim IPT.exe    19868  Console ...
    两边格式不同，且进程名本身含空格（实测 "Sim IPT.exe"），
    不能简单按逗号或空格切分取「第 N 列」。

    稳妥做法：正则匹配「行首进程名 + 其后第一个整数即PID」，
    两种格式都能吃下。
    """
    try:
        out = subprocess.run(
            ["tasklist"], capture_output=True, text=True,
            encoding="utf-8", errors="ignore", timeout=10,
        ).stdout
    except Exception as e:                      # noqa: BLE001
        print(f"[警告] tasklist 执行失败：{e}")
        return []

    found = []
    for line in out.splitlines():
        low = line.lower()
        if "sim" not in low and "ipt" not in low:
            continue
        # 兼容两种格式（引号可有可无，分隔符可有可无）：
        #   CSV    "Sim IPT.exe","19868","Console",...
        #   表格    Sim IPT.exe    19868  Console     ...
        # 用非贪婪匹配取「进程名」+「其后第一个整数即 PID」，
        # 非贪婪是关键——进程名含空格，按空格切会切错。
        m = re.match(r'\"?(.+?)\"?\s*[, ]\s*\"?(\d+)\"?(?:\s*,|\s{2,}|\s+\S)',
                     line)
        if not m:
            continue
        name = m.group(1).strip('"').strip()
        found.append((int(m.group(2)), name))
    return found


def probe_port(port: int) -> list[dict]:
    """
    对单个端口做真实读操作。

    返回该端口上所有有响应的站号及其读数。
    连不上返回空列表——注意「连不上」和「连上了但全是异常码」是两回事，
    前者端口没开，后者协议层有问题，排查方向不同。
    """
    results = []
    for sid in SLAVE_IDS:
        client = ModbusTcpClient(HOST, port=port, timeout=1.5)
        try:
            if not client.connect():
                continue
            r = client.read_holding_registers(0, count=6, device_id=sid)
            if r.isError():
                # 连上了但这个站号不应答——端口在监听，但站号可能不对
                results.append({"sid": sid, "ok": False,
                                "note": f"连上了但站号 {sid} 无响应"})
                continue
            v = r.registers
            results.append({
                "sid": sid, "ok": True,
                "temp": decode_real(v[0:2]),
                "volt": decode_real(v[2:4]),
                "curr": decode_real(v[4:6]),
                "raw": v,
            })
        except Exception as e:                  # noqa: BLE001
            results.append({"sid": sid, "ok": False, "note": str(e)[:40]})
        finally:
            client.close()
    return results


def main() -> None:
    print("=" * 64)
    print("孪生从站探测器—— 找出数字孪生软件的 Modbus 端口")
    print("=" * 64)
    print(f"目标地址：{HOST}")
    print()

    # ---- 第一步：查孪生软件进程及其监听端口 ----
    candidates: list[int] = []
    procs = find_sim_processes()

    if procs:
        print("[1] 找到孪生软件进程：")
        for pid, name in procs:
            ports = list_listening_ports(pid)
            print(f"    {name}（PID {pid}）→ 监听端口：{ports or '无'}")
            candidates.extend(ports)
    else:
        print("[1] 未找到孪生软件进程（软件没开？名称不是 Sim/IPT？）")

    # ---- 第二步：合并候选端口（去重、去噪）----
    for p in FALLBACK_PORTS:
        if p not in candidates:
            candidates.append(p)
    # 过滤明显不是 Modbus 的端口，省时间
    candidates = [p for p in candidates if 300 <= p <= 65535]
    print(f"[2] 待探测端口：{candidates}")
    print()

    # ---- 第三步：逐个端口真实读一次 ----
    print("[3] 逐端口探测（只读 FC03，不写任何寄存器）：")
    hits = []
    for port in candidates:
        # 先用裸 socket 判断端口是否开着，省掉 pymodbus 的连接等待
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            sk.settimeout(0.6)
            if sk.connect_ex((HOST, port)) != 0:
                print(f"    端口 {port:>5}：未监听，跳过")
                continue

        res = probe_port(port)
        good = [r for r in res if r["ok"]]
        if good:
            for r in good:
                print(f"    端口 {port:>5} 站号 {r['sid']}："
                      f"{r['temp']:.1f}C {r['volt']:.1f}V {r['curr']:.2f}A  ← 有数据")
            hits.append((port, good))
        else:
            note = res[0]["note"] if res else "连上但无任何站号响应"
            print(f"    端口 {port:>5}：在监听但不是 Modbus 从站（{note}）")

    # ---- 第四步：给结论 ----
    print()
    print("=" * 64)
    if hits:
        # 多个端口都能读时，优先选有非零读数的——全0 通常是「还没建信号」
        for port, good in hits:
            nonzero = any(abs(r["temp"]) > 0.01 or abs(r["volt"]) > 0.01
                          for r in good)
            tag = "推荐" if nonzero else "可连但读数全 0（信号未绑定？）"
            print(f"【{tag}】host={HOST}  port={port}  slave_id={good[0]['sid']}")
        print()
        print("下一步：把上面的 port / slave_id 填进")
        print("        backend/app/device/config.py 的 PORT 与 SLAVE_ID")
    else:
        print("结论：没有发现可用的 Modbus 从站。")
        print()
        print("请按顺序排查：")
        print("  1. Sim IPT 是否已打开？")
        print("  2. 是否已建组件 → 加信号 → 绑定寄存器？")
        print("     （直接点「开始」会报 The signal is not configured!）")
        print("  3. 端口是否被别的程序占用？")
        print("     本项目自研模拟器占 502，孪生软件建议改用 1502")
    print("=" * 64)


if __name__ == "__main__":
    main()
