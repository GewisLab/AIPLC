"""
本地 Modbus 从站模拟器（pymodbus 自带，不依赖 Modbus Slave 的功能码限制）

用途：
  1. 作为备用/替代从站，完整支持 FC01/02/03/04/05/06/15/16 全部功能码
  2. 用来验证我们的地址表在标准 Modbus 下完全可用
  3. 答辩时可以演示「我们不依赖商业软件，自己实现了从站模拟」

与 Modbus Slave 的区别：
  - Modbus Slave 试用版只放开保持寄存器（FC3/6/16），
    FC01/02/04/05/15 全部返回 exception_code=1 非法功能码
  - 本模拟器基于开源 pymodbus，功能码齐全，且自动模拟温度/电压/电流波动

地址表（与 AGENTS.md 唯一标准一致）：
  从站 ID 1
  Coil 0读  material_arrived
  Coil 1     写  robot_running
  Coil 2     写  gripper_close
  HR 0~11        joint_a1~a6 (REAL，Sim IPT 写入，本模拟器不碰)
  HR 100~101     temp_1 (REAL)
  HR 102~103     voltage_1 (REAL)
  HR 104~105     current_1 (REAL)
  HR 110~115     波动区（空区，随便写）

运行方式：双击 D:\\ai-robot-competition\\start_simulator.bat
"""

import math
import struct
import sys
import threading
import time

from pymodbus.server import StartTcpServer
from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusDeviceContext,
    ModbusServerContext,
)

# ============ 唯一地址标准（禁止与此处冲突）============
HOST = "127.0.0.1"
PORT = 502          # 502 若被 Modbus Slave 占用则用 1502，并同步更新 AGENTS.md

BYTE_ORDER = "ABCD"

# 各区大小
COUNT = 10000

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
        "material": 1,
    },
    2: {
        "name": "工业机器人",
        "temp": 32.0, "volt": 219.0, "curr": 5.8,
        "material": 0,
    },
    3: {
        "name": "传感器单元",
        "temp": 28.0, "volt": 221.0, "curr": 2.4,
        "material": 1,
    },
}


def encode_real(value, order=BYTE_ORDER):
    """把浮点数编码成 2 个保持寄存器。ABCD=[高字,低字]，CDAB=[低字,高字]"""
    raw = struct.pack(">f", float(value))
    hi, lo = struct.unpack(">HH", raw)
    return [lo, hi] if order == "CDAB" else [hi, lo]


def main():
    # 端口可通过命令行第一个参数覆盖。
    # 为什么需要：数字孪生软件 Sim IPT 作为 Modbus 主站来连我们时，
    # 可能指定了 1502 等非默认端口。此时用它填的那个端口起从站即可，
    # 不必改代码、不必同步改config.py——端口由对端决定，我们跟着走。
    global PORT
    if len(sys.argv) > 1:
        try:
            PORT = int(sys.argv[1])
        except ValueError:
            print(f"[警告] 参数 {sys.argv[1]!r} 不是合法端口，沿用默认 {PORT}")

    print("=" * 62)
    print("本地 Modbus 从站模拟器（pymodbus 版，全功能码+ 多从站）")
    print("=" * 62)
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
    print("  HR 110~115波动区（不影响地址表）")
    print("  HR 0~1读  temp_1     温度 C")
    print("  HR 100~101     读  temp_1     温度 C")
    print("  HR 102~103     读  voltage_1  电压 V")
    print("  HR 104~105     读  current_1  电流 A")
    print()
    print("各从站初始值（便于确认没串号）:")
    for sid, cfg in SLAVE_DEVICES.items():
        print(f"  从站 {sid} {cfg['name']:14} "
              f"temp={cfg['temp']}C  volt={cfg['volt']}V  "
              f"curr={cfg['curr']}A  material={cfg['material']}")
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
        # 温压流写到 100/102/104（与 config.py 一致）。
        # HR 0~11 留给 Sim IPT 写六关节角度，我们不碰，
        # 否则会把孪生软件的位置反馈冲掉。
        init_hr[100:106] = (encode_real(cfg["temp"])
                            + encode_real(cfg["volt"])
                            + encode_real(cfg["curr"]))
        init_di = [0] * COUNT
        init_di[0] = cfg["material"]
        init_co = [0] * COUNT
        init_co[0] = cfg["material"]

        devices_ctx[sid] = ModbusDeviceContext(
            di=ModbusSequentialDataBlock(1, init_di),
            co=ModbusSequentialDataBlock(1, init_co),
            hr=ModbusSequentialDataBlock(1, init_hr),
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
    # 重要：波动值写到 HR 8~13，而不是 HR 0~5。
    #       原因：HR 0~7 是项目地址表区（material_arrived / robot_running /
    #       gripper_close / temp / volt / curr），自测脚本要往这里写已知值来验证字节序，
    #       如果波动线程也往这里写，就会把测试值冲掉，导致读数错位。
    #       HR 8 之后是空闲区，随便写，不影响任何约定。
    # 波动写到 110~115，避开三处占用区：
    # 00000~00011 关节（Sim IPT 写）、00000~00004 线圈、
    # 00100~00105 传感器额定值。
    FLUCT_ADDR = 110

    stop_flag = {"stop": False}

    def fluctuation_worker():
        """
        模拟传感器数据波动，让实时曲线看起来像真的在工作。
        温度在 25 度附近缓慢上下浮动，电压电流做小幅正弦波动。
        写入空闲区 HR 8~13，不干扰地址表。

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
                    # 相位按从站序号错开，三台曲线形状不同
                    ph = t + idx * 3.0
                    temp = cfg["temp"] + 3.0 * math.sin(ph / 10.0)
                    volt = cfg["volt"] + 2.0 * math.sin(ph / 5.0)
                    curr = cfg["curr"] + 0.8 * math.sin(ph / 3.0)
                    # 一次写全 6 个寄存器：温度2 + 电压2 + 电流2，
                    # 不能拆成两次写，否则两次之间读数会错位。
                    regs = (encode_real(temp) + encode_real(volt)
                            + encode_real(curr))
                    writer.write_registers(FLUCT_ADDR, regs, device_id=sid)
            except Exception:
                break
            time.sleep(0.5)
        writer.close()

    worker = threading.Thread(target=fluctuation_worker, daemon=True)
    worker.start()
    print(f"[后台] 传感器波动线程已启动，每 0.5s 写入空闲区 HR {FLUCT_ADDR}~13")
    print("       （不干扰 HR 0~7 的项目地址表，可与自测脚本同时运行）")
    print()

    print("-" * 62)
    print("模拟器已启动。")
    print(f"请把 test_modbus_conn.py 顶部 PORT 改成 {PORT} 后运行 test_modbus.bat")
    print("要停止本模拟器，直接关掉这个黑色窗口即可。")
    print("-" * 62)
    print()

    try:
        StartTcpServer(
            context=server_ctx,
            address=(HOST, PORT),
        )
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print()
        print("模拟器已停止。")


if __name__ == "__main__":
    main()