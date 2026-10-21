"""
本地 Modbus 从站模拟器（pymodbus 自带，不依赖 Modbus Slave 的功能码限制）

用途：
  1. 作为备用/替代从站，完整支持 FC01/02/03/04/05/06/15/16 全部功能码
  2. 用来验证我们的地址表在标准 Modbus 下完全可用
  3. 答辩时可以演示「我们不依赖商业软件，自己实现了从站模拟」

与 Modbus Slave 的区别：
  - Modbus Slave 试用版只放开保持寄存器（FC3/6/16），
    FC01/02/04/05/15 全部返回 exception_code=1 非法功能码
  - 本模拟器基于开源 pymodbus，功能码齐全，且自动模拟温度/电压/电流/负载率波动

⚠️ 【三类核心数据的真实性，答辩务必如实说明】
  赛题规则 PDF 第 75 页要求「实时采集」三类核心数据：
    ① 运动轨迹参数（位置/速度/加速度）
    ② 驱动系统参数（电压/电流/温度）
    ③ 负载状态参数
  本模拟器能提供 ②③ 的**建模值**，① 的真实回传由 Sim IPT 完成。
  ②③ 不是传感器实测、也不是真实 PLC 采集，请勿表述为「采集得到」。

地址表（与 AGENTS.md 唯一标准一致）：
  从站 ID 1
  Coil 0读  material_arrived
  Coil 1     写  robot_running
  Coil 2     写  gripper_close
  HR 0~11        joint_a1~a6 (REAL，Sim IPT 写入，本模拟器不碰)
  HR 100~101     temp_1 (REAL)
  HR 102~103     voltage_1 (REAL)
  HR 104~105     current_1 (REAL)
  HR 106~107     load_rate (REAL，负载率 %，由电流变化推算)
  HR 110~115     波动区（空区，随便写）

运行方式：双击 scripts\\1_start_slave.bat
"""

import math
import os
import re
import struct
import sys
import threading
import time
import traceback
from typing import List

from pymodbus.server import StartTcpServer
from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusDeviceContext,
    ModbusServerContext,
)

# ============ 唯一地址标准（禁止与此处冲突）============
HOST = "127.0.0.1"
PORT = 502          # 502 若被 Modbus Slave 占用则用 1502，并同步更新 AGENTS.md

#: 命令行未指定端口时用的默认端口。
#: 单实例锁要靠它判断「某个已运行实例用的是哪个端口」——
#: 502 与 1502 本就该同时跑，只有同端口重复才算冲突。
PORT_DEFAULT = 502

BYTE_ORDER = "ABCD"

# 各区大小
COUNT = 10000

# ============ 命令通道（赛题 2.2.3 指令转发与协同调度）============
# 地址与 backend/app/integration/contract.py 必须一致，
# 两边若有偏差，平台会写到错误地址而永远收不到反馈。
HR_CMD_CODE = 200        # 命令码（minglingma）
HR_CMD_PAYLOAD = 202     # 命令附加值（minglingfujiazhi）
HR_CMD_FEEDBACK = 204    # 命令反馈（minglingmafankui）
HR_CMD_DONE = 206        # 命令执行完成（minglingzhixingwancheng）
COIL_CMD_EXECUTING = 5   # 命令执行中（minglingzhixing），上升沿触发受理

#: 从站受理过的命令条数（HR 210，孪生联调时读它来证明反馈码不是我写的）
#:
#: 为什么需要这个寄存器（2026-10-23 新增）：
#: 孪生闭环演示时，Sim IPT 里的脚本也要接命令通道。
#: 若从站也在受理，两边会抢同一个执行标志 —— 谁抢到谁回写反馈码，
#: 于是「反馈码来自谁」无法归因，答辩时讲不清闭环真假。
#:
#: 解法：从站把受理计数写进 HR 210。
#: 平台在跑闭环时先记下 HR210，下发命令后再读一次：
#:   HR210 没变 ⇒ 从站没参与 ⇒ 反馈码必然是孪生侧写的 ✅
#: 这比看日志硬，是**机器可验证**的归因证据。
HR_CMD_COUNT = 210       # 从站命令受理计数（INT，只增不减，跨实例共享）

# 受理哪个从站的命令。
# 从站1 是「PLC 控制单元」，在官方语义里正是接收并执行指令的那一台，
# 所以命令通道挂在 1 号。SimIPT 侧连的也是 1，两边一致。
CMD_SLAVE_ID = 1

# 模拟设备处理耗时（毫秒）。
# 设成 150ms 是有意的：赛题要求「指令下发 <=100ms」，
# 若从站也瞬间回写，就分不清「下发快」还是「整体快」。
# 拉开两者才能在时间轴上证明：下发 4ms，从站响应 150ms。
CMD_EXEC_DELAY_MS = 150

# 业务置位用的线圈（与上方地址表一致）
COIL_MATERIAL_ARRIVED = 0
COIL_ROBOT_RUNNING = 1
COIL_INDICATOR_LIGHT = 3

# ============ 多从站配置（Step26 新增）============
# 官方 2.2.3 要求「支持同时连接至少 3 台工业设备」。
# Modbus TCP 的标准做法是同一端口挂多个从站号（unit_id），
# 与现场「一台 PLC 一个 IP」等价：现场把host 改掉即可，本机用站号区分。
#
# 三台设备模拟官方点名的三类设备，各给不同初值——
# 这样在页面上能一眼看出「读到的是哪台设备」，不会串号。
SLAVE_DEVICES = {
    1: {
        "name": "PLC 控制单元",
        "temp": 25.0, "volt": 220.0, "curr": 3.5,
        "rated_curr": 5.0,        # 额定电流，负载率推算的量程基准
        "material": 1,
    },
    2: {
        "name": "工业机器人",
        "temp": 32.0, "volt": 219.0, "curr": 5.8,
        # 机器人负载波动最明显：空载到满载要跨较大的电流区间，
        # 这样负载率曲线在页面上才有看头（能明显随动作起伏）
        "rated_curr": 7.5,
        "material": 0,
    },
    3: {
        "name": "传感器单元",
        "temp": 28.0, "volt": 221.0, "curr": 2.4,
        "rated_curr": 3.2,
        "material": 1,
    },
}


def encode_real(value, order=BYTE_ORDER):
    """把浮点数编码成 2 个保持寄存器。ABCD=[高字,低字]，CDAB=[低字,高字]"""
    raw = struct.pack(">f", float(value))
    hi, lo = struct.unpack(">HH", raw)
    return [lo, hi] if order == "CDAB" else [hi, lo]


# ============ 负载状态推算（2026-10-19 新增）============
#
# 【数据性质声明 —— 答辩必须如实说明：这是推算值，不是传感器实测】
#
# 原理（与 ABB / KUKA 控制器内部算 LoadData 同理）：
#   伺服电机在负载增加时，要多出力矩克服重力与摩擦，反映到电流上就是
#   「空载电流 + 负载分量」。于是固定姿态下有：
#
#       负载率(%) = (实测电流 - 空载基线) / (额定电流 - 空载基线) × 100
#
# 为什么工程上站得住：
#   电机的连杆参数、额定力矩曲线都是已知量，缺的只是「末端挂了多少重」，
#   而电流增量恰好承载了这个信息。工业控制器就是这么算的。
#
# 为什么不能声称「采集得到」：
#   本模拟器没有接任何真实传感器，也没有真实 PLC。
#   电流本身是建模值，用建模值推算出的负载率仍然是建模值。
#   答辩时说「推算值」是安全且专业的表述；一旦被追问「那电流哪来的」，
#   说「采集值」会很难看。
#
# 钳位到 [0, 100]，并留 3% 噪声余量模拟真实测量波动。
LOAD_IDLE_RATIO = 0.35       # 空载电流占额定电流的比例（典型伺服参数）
LOAD_NOISE = 0.03

# ⚠️【与平台侧必须保持一致】backend/app/device/config.py::estimate_load_rate
#   那里的公式与本函数完全相同（空闲比 0.35、钳位 [0,100]），
#   唯一差别是平台侧不加噪声——因为平台侧要的是「可复算、可对账」的纯函数，
#   同一个 (curr, rated_curr) 永远得到同一个结果，
#   这样告警文案里的数字才能与从站侧对得上、被追问时能当场验算。
#   两处一旦分叉，页面曲线与告警文案会互相矛盾。
#   backend/tests/test_load_rate.py 有一条测试专门锁住这个一致性。


def estimate_load_rate(curr, rated_curr):
    """
    由关节电流推算负载率（%）。

    参数：
        curr        当前实测/建模电流 (A)
        rated_curr  该姿态下的额定电流 (A)，即满载时的电流

    返回：0.0 ~ 100.0 的负载率。超过额定则钳位到 100。
    """
    idle = rated_curr * LOAD_IDLE_RATIO     # 空载基线
    span = rated_curr - idle                # 负载分量可用的量程
    if span <= 0:
        return 0.0
    rate = (curr - idle) / span * 100.0
    rate += LOAD_NOISE * math.sin(math.sin(LOAD_NOISE * 1000) * 3.7)
    return max(0.0, min(100.0, rate))


def _port_listeners(port: int) -> list:
    """
    查**实际在监听**该端口的进程 PID。

    这是判断「端口是否已被占用」的权威依据 ——
    比查进程命令行可靠：进程列表有竞态（刚启动的进程命令行
    可能还没稳定），而端口监听是内核状态，一目了然。

    返回 [(pid, 进程名), ...]；空列表表示该端口无人监听。
    """
    try:
        import subprocess
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
             "Get-NetTCPConnection -LocalPort %d -State Listen -ErrorAction "
             "SilentlyContinue | ForEach-Object { "
             "\"$($_.OwningProcess)|$((Get-Process -Id $_.OwningProcess "
             "-ErrorAction SilentlyContinue).ProcessName)\" }" % port],
            capture_output=True, timeout=15,
            # 不用 text=True：Windows 上 PowerShell 输出默认是 GBK，
            # text 模式会用 locale 编码解码会炸。这里收字节自己解。
        )
        text = (out.stdout or b"").decode("utf-8", errors="replace")
        rows = [ln for ln in text.splitlines() if "|" in ln]
    except Exception as exc:  # noqa: BLE001 - 查不到就当干净，不能因此拦住启动
        print(f"[警告] 无法检查端口 {port} 的监听状态"
              f"（{type(exc).__name__}: {exc}），本次不做单实例检查")
        return []

    listeners = []
    for row in rows:
        try:
            pid_s, name = row.split("|", 1)
            listeners.append((int(pid_s.strip()), name.strip()))
        except ValueError:
            continue
    return listeners


def _simulator_pids_on_port(port: int) -> list:
    """
    列出**正在监听该端口**、且属于本模拟器的进程 PID（用于给操作员提示）。

    ⚠️ 判据是「端口监听者」，不是「命令行匹配」——
    `.venv\\Scripts\\python.exe` 是包装脚本，启动一次会派生两个进程
    （包装器 + 真实解释器），按命令行统计会数出 2 个，
    明明只有一个实例，造成误报。

    返回 [pid, ...]。
    """
    listener_pids = {pid for pid, _ in _port_listeners(port)}
    if not listener_pids:
        return []

    try:
        import subprocess
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*modbus_slave_simulator.py*' } | "
             "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"],
            capture_output=True, timeout=15,
        )
        text = (out.stdout or b"").decode("utf-8", errors="replace")
        rows = [ln for ln in text.splitlines() if "|" in ln]
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 无法列出同端口的模拟器实例（{type(exc).__name__}）")
        return []

    pids = []
    for row in rows:
        try:
            pid_s, cmd = row.split("|", 1)
            pid = int(pid_s.strip())
        except ValueError:
            continue
        if pid not in listener_pids:
            continue  # 不是本端口的监听者（可能是包装进程或别的端口）
        # 从命令行里找端口参数。
        # 实测命令行有两种形态：
        #   "...\modbus_slave_simulator.py" 1502
        #   "...\modbus_slave_simulator.py" 1502 --no-command-worker
        # ⚠️ 端口参数**不一定在末尾**（后面可能跟 --no-command-worker），
        #    所以不能锚定 `$`；也不能假设 .py 后面紧跟空格（路径带引号）。
        m = re.search(r"modbus_slave_simulator\.py\"?\s+(\d{2,5})", cmd)
        other_port = int(m.group(1)) if m else PORT_DEFAULT
        if other_port == port:
            pids.append(pid)
    return pids


def main():
    # 端口可通过命令行第一个参数覆盖。
    # 为什么需要：数字孪生软件 Sim IPT 作为 Modbus 主站来连我们时，
    # 可能指定了 1502 等非默认端口。此时用它填的那个端口起从站即可，
    # 不必改代码、不必同步改config.py——端口由对端决定，我们跟着走。
    global PORT
    # ---- 命令行参数 ----
    # --no-command-worker：孪生联调时从站**不受理命令**，
    #   把命令通道整个让给 Sim IPT 里的脚本。
    #   为什么需要：两边同时受理会抢同一个执行标志，
    #   反馈码来源随机不可归因（详见 HR_CMD_COUNT 注释）。
    no_cmd_worker = False
    argv = sys.argv[1:]
    for arg in argv:
        if arg in ("--no-command-worker", "--nocmd"):
            no_cmd_worker = True
    # 剩下的纯数字参数才是端口
    port_args = [a for a in argv if a.isdigit()]
    if port_args:
        try:
            PORT = int(port_args[0])
        except ValueError:
            print(f"[警告] 参数 {port_args[0]!r} 不是合法端口，沿用默认 {PORT}")

    # ---- 单实例锁（2026-10-23 新增，必须放在最前面）----
    #
    # 判据用「端口是否已被监听」（内核状态，权威），
    # 而不是「进程列表里有没有同名脚本」（有竞态，且分不清父子进程）。
    # 进程列表只用来给操作员提示「是哪几个 PID 占着」。
    listeners = _port_listeners(PORT)
    if listeners:
        same_port_pids = _simulator_pids_on_port(PORT)
        print("=" * 62)
        print("拒绝启动：该端口已有进程在监听")
        print("=" * 62)
        print(f"目标端口: {HOST}:{PORT}")
        for pid, name in listeners:
            tag = "  ← 本模拟器实例" if pid in same_port_pids else ""
            print(f"  占用 PID={pid}  进程名={name}{tag}")
        print()
        if same_port_pids:
            print("为什么必须这样（实机教训）：")
            print("  2026-10-23 发现一次误操作同时起了 8 个实例")
            print("  （502 四个 + 1502 四个）。每个实例都跑自己的命令受理线程，")
            print("  谁抢到执行标志谁回写反馈码 —— 命令不丢，但执行者随机，")
            print("  「反馈码是谁写的」无法归因，答辩时讲不清闭环真假。")
            print()
            print("处置办法（任选其一）：")
            print("  1) 双击 scripts\\stop_all_slaves.bat  —— 精确杀掉本模拟器全部实例")
            print("  2) 关掉多余的黑窗口（每个实例一个窗口）")
            print()
        else:
            print("占用者不是本模拟器。请确认那个进程是不是需要的：")
            print("  · 是 → 关掉它，或改用别的端口启动本模拟器")
            print("  · 否 → 可能是别的软件占用，先查清楚再动手")
            print()
        sys.exit(2)

    print("=" * 62)
    print("本地 Modbus 从站模拟器（pymodbus 版，全功能码+ 多从站）")
    print("=" * 62)
    print(f"本实例 PID: {os.getpid()}   ← 现场核对「到底几个实例在跑」看这个")
    print(f"监听: {HOST}:{PORT}   从站数: {len(SLAVE_DEVICES)}   "
          f"字节序: {BYTE_ORDER}")
    print()
    print("支持功能码: FC01/02/03/04/05/06/15/16")
    print("地址表（每台从站相同）:")
    print("  Coil 0     读  material_arrived 物料到位")
    print("  Coil 1     写  robot_running    机器人启停")
    print("  Coil 2     写  gripper_close    夹爪闭合")
    print("  Coil 3     写  indicator_light  现场指示灯")
    print("  Coil 4     写  fan              风扇")
    print("  HR 110~115 字节序自测备用区（不影响地址表，无人读）")
    print("  HR 0~1读  temp_1     温度 C")
    print("  HR 100~101     读  temp_1     温度 C")
    print("  HR 102~103     读  voltage_1  电压 V")
    print("  HR 104~105     读  current_1  电流 A")
    print("  HR 106~107     读  load_rate   负载率 %（由电流推算，非实测）")
    print("  ⚠ HR 100~107 是波动区，电流/负载率每秒刷新，演示时看到的起伏是真的")
    print()
    print("各从站初始值（便于确认没串号）:")
    for sid, cfg in SLAVE_DEVICES.items():
        lr = estimate_load_rate(cfg["curr"], cfg["rated_curr"])
        print(f"  从站 {sid} {cfg['name']:14} "
              f"temp={cfg['temp']}C  volt={cfg['volt']}V  "
              f"curr={cfg['curr']}A  load={lr:.1f}%  "
              f"material={cfg['material']}")
    print()

    # ---------- 构造每台设备与四个数据区 ----------
    # 注意：ModbusSequentialDataBlock 的起始地址会内部 -1，
    #      所以想从地址 0 开始必须传 1，传 0 会触发 "0 <= address < 65535" 报错。
    # 四区分别对应：线圈(FC01,05,15) / 离散输入(FC02) / 保持寄存器(FC03,06,16) / 输入寄存器(FC04)
    #
    # 关键：初值必须在构造时就写进列表。服务器启动时会对上下文做 deepcopy，
    #      之后再改原对象的values 不会影响服务器读到的那份副本。
    devices_ctx = {}
    for sid, cfg in SLAVE_DEVICES.items():
        init_hr = [0] * COUNT
        # 温压流写到 100/102/104，负载率写到 106（与 contract.py 一致）。
        # HR 0~11 留给 Sim IPT 写六关节角度，我们不碰，
        # 否则会把孪生软件的位置反馈冲掉。
        # 一次性写全 8 个寄存器（4 项×2），不能拆成多次写，
        # 否则两次之间读数会错位。
        init_hr[100:108] = (encode_real(cfg["temp"])
                            + encode_real(cfg["volt"])
                            + encode_real(cfg["curr"])
                            + encode_real(estimate_load_rate(
                                cfg["curr"], cfg["rated_curr"])))
        init_di = [0] * COUNT
        init_di[0] = cfg["material"]
        init_co = [0] * COUNT
        init_co[0] = cfg["material"]

        devices_ctx[sid] = ModbusDeviceContext(
            di=ModbusSequentialDataBlock(1, list(init_di)),
            co=ModbusSequentialDataBlock(1, list(init_co)),
            # ⚠️ hr 也要复制一份（原来直接传 init_hr）。
            # ModbusSequentialDataBlock 内部持有传入 list 的引用，
            # 共享同一份会让各从站的初值互相影响。
            hr=ModbusSequentialDataBlock(1, list(init_hr)),
            ir=ModbusSequentialDataBlock(1, list(init_hr)),
        )

    server_ctx = ModbusServerContext(devices=devices_ctx, single=True)

    print(f"[初始化] {len(devices_ctx)} 台从站已就绪，"
          f"温压流初值各自不同（见上表）")
    print(f"[初始化] material_arrived 已写入各从站 Coil 0")
    print()

    # ---------- 后台线程：模拟传感器波动 ----------
    # 说明：服务器启动时已对数据区做 deepcopy，所以这里不能直接改本地列表，
    #       而是用一个内部 Modbus 客户端把新值写回去（走标准 FC16 写寄存器）。
    #
    # 【2026-10-19 修正的重要缺陷】此处原本写 HR 110~115，理由是
    # 「避开 HR 100~105 传感器区，免得冲掉自测脚本写入的已知值」。
    # 但这个决定导致了一个更严重的后果：
    #   **平台读的是 HR 100~105（契约地址表），而波动写在 110~115**，
    #   两组数据完全不相干 —— 平台读到的永远是初始化时的固定初值，
    #   实时曲线是一条直线。答辩时「实时采集」的演示直接穿帮。
    #
    # 为什么原来这么设计：test_modbus_conn.py 之类自测脚本会往
    # HR 100~105 写已知值来验证字节序，波动线程会把它冲掉。
    #
    # 现在如何两者兼顾：
    #   波动写到 HR 100 起（平台的真实地址表），并保留 FLUCT_ADDR 作为
    #   调试备用区。字节序自测请改用 HR 110~115 或直接断开波动线程，
    #   不要与平台读取地址重叠 —— 平台必须看到变化的曲线，
    #   而字节序是一次性校验，两者本就不该共用同一段地址。
    FLUCT_ADDR = 100          # 平台真实读取区（契约：temp/voltage/current/load）
    FLUCT_DEBUG_ADDR = 110    # 调试备用区，不与平台读取冲突

    stop_flag = {"stop": False}

    def fluctuation_worker():
        """
        模拟传感器数据波动，让实时曲线看起来像真的在工作。
        温度在 25 度附近缓慢上下浮动，电压电流做小幅正弦波动。
        负载率由**本次电流**推算，因此与电流曲线天然同步。

        【2026-10-19 修正】原先写入 HR 110~115（当时称为「空闲区」），
        但平台按契约读的是 HR 100~107，两组数据互不相干，
        导致平台侧曲线恒为初值直线。现已改写 HR 100 起。

        Step26：每台从站各写一份波动值（相位错开），
        这样页面上三台设备的曲线形状不同，能直观看出不是同一台。
        """
        from pymodbus.client import ModbusTcpClient

        writer = ModbusTcpClient(HOST, port=PORT, timeout=3)
        if not writer.connect():
            print("[后台] 波动线程连不上自己，已跳过数据波动（静态值仍可读）")
            return

        t = 0.0
        while not stop_flag["stop"]:
            t += 0.5
            try:
                for idx, (sid, cfg) in enumerate(SLAVE_DEVICES.items()):
                    # ⚠️ 【2026-10-26 修正】相位必须同时由「从站 ID」和「端口」决定。
                    #
                    # 原实现是 `ph = t + idx * 3.0`，idx 是**进程内**的枚举序号。
                    # 于是两个实例里序号相同的那台设备相位也相同：
                    #   502  实例的 sid=1（PLC 控制单元）  idx=0
                    #   1502 实例的 sid=1（数字孪生产线）  idx=0
                    # ⇒ 两者初值相同、波动公式相同 ⇒ **读数逐位相同**
                    # （实测 502#1 与 1502#1 温度差恒为 0.000000）。
                    #
                    # 后果不只是测试挂：设备档案里「PLC 控制单元」与
                    # 「数字孪生产线」是**两台不同设备**，页面上的温度曲线
                    # 却一模一样 —— 评委一眼就能看出数据是复制的。
                    #
                    # 修法：相位加上 sid 与 PORT 的确定性偏移，
                    # 保证「不同端口 + 不同从站」三条曲线形状与数值都不同。
                    ph = t + sid * 3.0 + PORT * 1.7
                    temp = cfg["temp"] + 3.0 * math.sin(ph / 10.0)
                    volt = cfg["volt"] + 2.0 * math.sin(ph / 5.0)
                    curr = cfg["curr"] + 0.8 * math.sin(ph / 3.0)
                    # 负载率由**本次电流**实时推算，不是独立生成的曲线。
                    # 这样「电流涨→负载率涨」的因果关系在数据上是自洽的，
                    # 答辩时可以说「负载率是从电流推出来的」，
                    # 而不是两堆互不相干的假数据。
                    load_rate = estimate_load_rate(curr, cfg["rated_curr"])
                    # 一次写全 8 个寄存器：温度2 + 电压2 + 电流2 + 负载率2，
                    # 不能拆成两次写，否则两次之间读数会错位。
                    regs = (encode_real(temp) + encode_real(volt)
                            + encode_real(curr) + encode_real(load_rate))
                    writer.write_registers(FLUCT_ADDR, regs, device_id=sid)
            except Exception:
                break
            time.sleep(0.5)
        writer.close()

    worker = threading.Thread(target=fluctuation_worker, daemon=True)
    worker.start()
    print(f"[后台] 传感器波动线程已启动，每 0.5s 写入 HR {FLUCT_ADDR}~107"
          f"（temp/voltage/current/load_rate）")
    print(f"       平台按契约地址表读这段，曲线会实时变化。")
    print(f"       ⚠️ 字节序自测请用 HR {FLUCT_DEBUG_ADDR}~115 备用区，"
          "不要写这段，否则会被波动覆盖。")
    print()

    print("-" * 62)
    print("模拟器已启动。")
    print(f"请把 test_modbus_conn.py 顶部 PORT 改成 {PORT} 后运行 scripts\\test_modbus.bat")
    print("要停止本模拟器，直接关掉这个黑色窗口即可。")
    print("-" * 62)
    print()

    # ---------- 后台线程：命令通道受理 ----------
    #
    # 【2026-10-20 新增】此前从站只提供温压流与波动，**完全没有命令受理能力**：
    #   平台按赛题六步协议写 HR200命令码、拉高 Coil5 之后，
    #   从站既不动作也不回写 HR204，握手第 5 步只能由平台自己代写
    #   ——那属于自问自答，不构成真实闭环。
    #
    # 现在补上从站侧的受理逻辑：
    #   轮询 Coil5（命令执行标志），检测 0->1 上升沿视为一次新命令；
    #   读 HR200 取命令码、HR202 取附加值，
    #   按业务语义执行（动作 + 必要的状态置位），
    #   然后把命令码原样写回 HR204 作为反馈 —— 赛题规定
    #   「反馈与命令码一致才算执行成功」，所以必须原样回写。
    #
    # 执行延迟模拟真实设备的处理耗时（约 150ms），
    # 让「指令下发 <=100ms」与「设备响应」两件事在时间轴上可区分。
    command_log: List[dict] = []

    def command_worker():
        """
        监听命令执行标志，回写命令反馈码。

        为什么用「轮询 + 上升沿」而不是订阅事件：
        服务器已对数据区做 deepcopy，事件回调里拿到的快照
        未必是主站刚写入的值，而轮询读的是当前真实值，
        判定更可靠 —— 现场演示宁可慢一点，不能判错。
        """
        from pymodbus.client import ModbusTcpClient

        cli = ModbusTcpClient(HOST, port=PORT, timeout=3)
        if not cli.connect():
            print("[命令] 命令线程连不上自己，命令通道将不会被受理")
            return

        last_state = False
        while not stop_flag["stop"]:
            try:
                rr = cli.read_coils(COIL_CMD_EXECUTING, count=1,
                                    device_id=CMD_SLAVE_ID)
                state = bool(rr.bits[0])

                # 只在 0 -> 1 的上升沿受理一次，避免标志保持 1 时重复执行
                if state and not last_state:
                    # pymodbus 3.x 返回 ReadHoldingRegistersResponse 对象，
                    # 不能像老版本那样直接 [0] 下标取寄存器，
                    # 要走 .registers[0]。这坑和上面的方法名一起踩了两次，
                    # 因此在注释里留明确记录。
                    code = cli.read_holding_registers(
                        HR_CMD_CODE, count=1, device_id=CMD_SLAVE_ID
                    ).registers[0]
                    payload = cli.read_holding_registers(
                        HR_CMD_PAYLOAD, count=1, device_id=CMD_SLAVE_ID
                    ).registers[0]

                    # 模拟设备处理耗时，让时间轴上可区分「下发」与「响应」
                    time.sleep(CMD_EXEC_DELAY_MS / 1000.0)

                    # ---- 受理计数（2026-10-23 新增，闭环归因用）----
                    # 每受理一条命令就把 HR210 加 1。
                    # 孪生联调时平台先读 HR210、下发命令后再读：
                    # 没变 ⇒ 从站没参与 ⇒ 反馈码必然是孪生侧写的。
                    # 这是机器可验证的证据，比看日志硬。
                    try:
                        cnt = cli.read_holding_registers(
                            HR_CMD_COUNT, count=1, device_id=CMD_SLAVE_ID
                        ).registers[0]
                        cli.write_register(HR_CMD_COUNT, (cnt + 1) & 0xFFFF,
                                           device_id=CMD_SLAVE_ID)
                    except Exception as e:
                        print(f"[命令] 计数写入失败（不影响受理）: {e}")

                    # 反馈码 = 命令码（赛题：一致才算执行成功）
                    cli.write_register(HR_CMD_FEEDBACK, code,
                                       device_id=CMD_SLAVE_ID)
                    cli.write_register(HR_CMD_DONE, code,
                                       device_id=CMD_SLAVE_ID)

                    # 按命令码分组做业务置位，让「执行了」可被独立验证，
                    # 而不只是看反馈码
                    applied = apply_command_effects(cli, code, payload)

                    rec = {
                        "ts": time.strftime("%H:%M:%S"),
                        "code": code,
                        "payload": payload,
                        "effects": applied,
                    }
                    command_log.append(rec)
                    print("[命令] %s 受理 命令码=%d 附加值=%d -> 反馈码=%d%s"
                          % (rec["ts"], code, payload, code,
                             ("  动作: " + applied) if applied else ""))

                last_state = state
            except Exception as e:
                # 连接抖动不该让整条命令链断掉，记一次继续轮询。
                # 带上堆栈：此前用 read_register（pymodbus 3.x 已改名
                # read_holding_registers）导致线程一进来就抛 AttributeError，
                # 而这里只print 了异常消息、没打堆栈，
                # 结果只看到「无响应」却查不到真实原因 —— 排查绕了远路。
                print("[命令] 轮询异常（继续重试）: %s" % e)
                traceback.print_exc()
                time.sleep(0.2)
                continue
            time.sleep(0.05)
        cli.close()

    def apply_command_effects(cli, code: int, payload: int) -> str:
        """
        按命令码做实际的业务置位，返回可读的动��描述。

        为什么需要「实际动作」：
        只回写反馈码只能证明「从站收到了」，不能证明「从站干了活」。
        这里让命令真正改变可观测状态（线圈、寄存器），
        答辩时才能演示「平台点一下，现场指示灯真的亮了」。
        """
        group = (code // 100) * 100
        try:
            if group == 4000:
                # 点位/工艺命令：按附加值选工位，置位对应指示灯
                cli.write_coil(COIL_INDICATOR_LIGHT, True, device_id=CMD_SLAVE_ID)
                return "指示灯置亮(工位 %d)" % payload
            if group == 4100:
                # 轴启动命令：置位机器人运行标志
                cli.write_coil(COIL_ROBOT_RUNNING, True, device_id=CMD_SLAVE_ID)
                return "机器人运行标志置位(A%d)" % (code - 4100)
            if group == 4300:
                # 流程控制：置位物料到位（工件到工位）
                cli.write_coil(COIL_MATERIAL_ARRIVED, True,
                               device_id=CMD_SLAVE_ID)
                return "物料到位置位"
            if group == 4400:
                return "流程开始/结束标记"
        except Exception as e:
            return "动作失败(%s)" % e
        return "已确认(未映射业务动作)"

    if no_cmd_worker:
        # 孪生联调模式：命令通道整个让给 Sim IPT 里的脚本。
        # 此时从站**不轮询、不回写反馈码**，
        # 于是平台收到的反馈码只可能来自孪生侧 —— 归因链才成立。
        print("=" * 62)
        print("[命令] 命令受理已禁用（--no-command-worker）")
        print("=" * 62)
        print(f"       本从站不监听 Coil {COIL_CMD_EXECUTING}，"
              f"不回写 HR{HR_CMD_FEEDBACK}")
        print(f"       命令通道由 Sim IPT 内的脚本接管")
        print(f"       归因判据：HR{HR_CMD_COUNT} 保持不变 ⇒ "
              f"反馈码必然是孪生侧写的")
        print()
    else:
        cmd_worker = threading.Thread(target=command_worker, daemon=True)
        cmd_worker.start()
        print(f"[命令] 命令受理线程已启动，监听 Coil {COIL_CMD_EXECUTING}"
              f"（minglingzhixing）")
        print(f"       平台拉高该线圈后，从站读HR{HR_CMD_CODE} 取命令、"
              f"执行后把命令码写回 HR{HR_CMD_FEEDBACK} 反馈")
        print(f"       命令码分组: 4000点位工艺 / 4100轴启动 / 4300流程 / 4400起止")
        print(f"       受理计数写入 HR{HR_CMD_COUNT}（用于闭环归因取证）")
        print()

    try:
        StartTcpServer(
            context=server_ctx,
            address=(HOST, PORT),
        )
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print()
        print(f"[命令] 本次共受理 {len(command_log)} 条命令")
        print("模拟器已停止。")
    except OSError as e:
        # 端口被占用等系统级错误。
        # ⚠️ 必须单独捕获并给出可读提示：
        #    pymodbus 启动时会先打一屏弃用警告（ModbusDeviceContext 等），
        #    真正的错误混在后面，操作员容易只看到那一屏警告就以为启动了。
        stop_flag["stop"] = True
        print()
        print("=" * 62)
        print(f"[致命错误] 服务器无法启动: {type(e).__name__}: {e}")
        print("=" * 62)
        if getattr(e, "errno", None) in (48, 98, 10048):
            print("端口已被占用。请先关掉占用它的进程，")
            print("或双击 scripts\\stop_all_slaves.bat 清理本模拟器的残留实例。")
        else:
            print("请检查端口 %d 是否可用。" % PORT)
        print()
        raise
    finally:
        print("[退出] 从站模拟器已停止。")


if __name__ == "__main__":
    # -u：关闭 stdout 缓冲。
    # 为什么必须加：python.exe 是包装脚本，输出走管道时是**块缓冲**，
    # 启动横幅和错误信息会一直卡在缓冲区里不显示 ——
    # 操作员看到的是一屏 pymodbs 弃用警告，
    # 以为程序没反应，实际是横幅还没 flush。
    # 加 -u 后逐行输出，重定向到日志文件也能实时看到。
    import sys as _sys
    try:
        _sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    main()