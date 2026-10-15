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
  HR 0~1         temp_1 (REAL)
  HR 2~3         voltage_1 (REAL)
  HR 4~5         current_1 (REAL)

运行方式：双击 D:\\ai-robot-competition\\start_simulator.bat
"""

import math
import struct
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
SLAVE_ID = 1

BYTE_ORDER = "ABCD"

# 各区大小
COUNT = 10000


def encode_real(value, order=BYTE_ORDER):
    """把浮点数编码成 2 个保持寄存器。ABCD=[高字,低字]，CDAB=[低字,高字]"""
    raw = struct.pack(">f", float(value))
    hi, lo = struct.unpack(">HH", raw)
    return [lo, hi] if order == "CDAB" else [hi, lo]


def main():
    print("=" * 62)
    print("本地 Modbus 从站模拟器（pymodbus 版，全功能码）")
    print("=" * 62)
    print(f"监听: {HOST}:{PORT}   从站 ID: {SLAVE_ID}   字节序: {BYTE_ORDER}")
    print()
    print("支持功能码: FC01/02/03/04/05/06/15/16")
    print("地址表:")
    print("  Coil 0     读  material_arrived 物料到位")
    print("  Coil 1     写  robot_running    机器人启停")
    print("  Coil 2     写  gripper_close    夹爪闭合")
    print("  HR 0~1读  temp_1     温度 C")
    print("  HR 2~3         voltage_1  电压 V")
    print("  HR 4~5         current_1  电流 A")
    print()

    # ---------- 构造设备与四个数据区 ----------
    # 注意：ModbusSequentialDataBlock 的起始地址会内部 -1，
    #      所以想从地址 0 开始必须传 1，传 0 会触发 "0 <= address < 65535" 报错。
    # 四区分别对应：线圈(FC01,05,15) / 离散输入(FC02) / 保持寄存器(FC03,06,16) / 输入寄存器(FC04)
    #
    # 关键：初值必须在构造时就写进列表。服务器启动时会对上下文做 deepcopy，
    #      之后再改原对象的values 不会影响服务器读到的那份副本。
    init_hr = [0] * COUNT
    init_hr[0:6] = encode_real(25.0) + encode_real(220.0) + encode_real(3.5)
    init_di = [0] * COUNT
    init_di[0] = 1# 物料到位信号，初始为 1

    coils = ModbusSequentialDataBlock(1, [0] * COUNT)
    discrete_inputs = ModbusSequentialDataBlock(1, init_di)
    holding_regs = ModbusSequentialDataBlock(1, init_hr)
    input_regs = ModbusSequentialDataBlock(1, list(init_hr))

    device_ctx = ModbusDeviceContext(
        di=discrete_inputs,
        co=coils,
        hr=holding_regs,
        ir=input_regs,
    )
    server_ctx = ModbusServerContext(devices={SLAVE_ID: device_ctx}, single=True)

    print("[初始化] temp=25.0C  voltage=220.0V  current=3.5A 已写入 HR 0~5")
    print(f"[初始化] material_arrived=1 已写入 Coil 0")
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
    FLUCT_ADDR = 8

    stop_flag = {"stop": False}

    def fluctuation_worker():
        """
        模拟传感器数据波动，让实时曲线看起来像真的在工作。
        温度在 25 度附近缓慢上下浮动，电压电流做小幅正弦波动。
        写入空闲区 HR 8~13，不干扰地址表。
        """
        from pymodbus.client import ModbusTcpClient

        writer = ModbusTcpClient(HOST, port=PORT, timeout=3)
        if not writer.connect():
            print("[后台] 波动线程连不上自己，已跳过数据波动（静态值仍可读）")
            return

        t = 0.0
        while not stop_flag["stop"]:
            t += 0.5
            temp = 25.0 + 3.0 * math.sin(t / 10.0)
            volt = 220.0 + 2.0 * math.sin(t / 5.0)
            curr = 3.5 + 0.8 * math.sin(t / 3.0)
            # 一次写全6 个寄存器：温度2 + 电压2 + 电流2，
            # 不能拆成两次写，否则两次之间读数会错位。
            regs = (encode_real(temp) + encode_real(volt)
                    + encode_real(curr))
            try:
                writer.write_registers(FLUCT_ADDR, regs, device_id=SLAVE_ID)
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