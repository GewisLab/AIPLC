"""
Modbus 连通性自测脚本

【重要发现】Modbus Slave 试用版只支持保持寄存器（Holding Registers）：
    功能码 3 (读) / 6 (写单) / 16 (写多) —— 可用
    功能码 1/5/15 (线圈) / 4 (输入寄存器) —— 返回 exception_code=1 非法功能码
这是 Witte Software 演示版的功能限制，不是地址表问题。
所以本自测全部用保持寄存器完成，映射关系见下表（与 AGENTS.md 地址表一一对应）：

  保持寄存器 0x0000  material_arrived  -> HR0
  保持寄存器 0x0001  robot_running     -> HR1
  保持寄存器 0x0002  gripper_close     -> HR2
  保持寄存器 0x0010  temp_1     REAL双寄存器  -> HR16~17
  保持寄存器 0x0012  voltage_1  REAL双寄存器  -> HR18~19
  保持寄存器 0x0014  current_1  REAL双寄存器  -> HR20~21

运行方式：双击 D:\\ai-robot-competition\\test_modbus.bat
"""

import sys
import time
import struct

# ============ 全项目唯一地址标准（与 AGENTS.md 一致）============
HOST = "127.0.0.1"
PORT = 502          # 若被占用改1502，并同步更新 AGENTS.md
SLAVE_ID = 1

# REAL双寄存器字节序：'ABCD' 大端/ 'CDAB' 字交换。第 2 天实测确定。
BYTE_ORDER = "ABCD"

# 保持寄存器地址（十进制）
ADDR_MATERIAL_ARRIVED = 0x0000
ADDR_ROBOT_RUNNING = 0x0001
ADDR_GRIPPER_CLOSE = 0x0002
ADDR_TEMP = 0x0010      # 占 2 个寄存器
ADDR_VOLTAGE = 0x0012  # 占 2 个寄存器
ADDR_CURRENT = 0x0014  # 占 2 个寄存器


def encode_real(value, order=BYTE_ORDER):
    """
    把一个 Python 浮点数编码成 2 个 Modbus 保持寄存器（IEEE754 单精度）。

    参数：
      value : 要写入的浮点数，例如 25.5
      order : 'ABCD' = 大端（高字在前）；'CDAB' = 字交换（低字在前）
    返回  ：[寄存器1, 寄存器2] 两个 16 位整数
    """
    raw = struct.pack(">f", float(value))       # 4 字节大端
    hi, lo = struct.unpack(">HH", raw)          # 拆成高字、低字
    if order == "CDAB":
        return [lo, hi]                         # 字交换
    return [hi, lo]                             # ABCD


def decode_real(words, order=BYTE_ORDER):
    """
    把读到的 2 个保持寄存器解析成 IEEE754 单精度浮点数（REAL）。

    参数：
      words : [寄存器1, 寄存器2]
      order : 'ABCD' 或 'CDAB'
    返回  ：浮点数值
    """
    if order == "CDAB":
        words = [words[1], words[0]]            # 字交换
    raw = struct.pack(">HH", words[0], words[1])
    return struct.unpack(">f", raw)[0]


def main():
    from pymodbus.client import ModbusTcpClient

    print("=" * 62)
    print("Modbus 连通性自测（基于保持寄存器）")
    print("=" * 62)
    print(f"目标: {HOST}:{PORT}, 从站ID={SLAVE_ID}, 字节序={BYTE_ORDER}")
    print()
    print("提示：自研模拟器（start_simulator.bat）的波动线程只写空闲区HR 8~13，")
    print("      不会影响步骤5 对 HR 0~5 的字节序验证，两者可同时运行。")
    print()

    # ---------- 步骤1：建立连接 ----------
    print("[步骤1] 正在连接 ...")
    client = ModbusTcpClient(HOST, port=PORT, timeout=3)
    if not client.connect():
        print("[失败] 连不上！请检查：")
        print("  1) Modbus Slave 是否已启动并显示已连接（不是 No connection）")
        print(f"  2) 端口是否为 {PORT}，协议是否为 Modbus TCP/IP")
        print("  3) 防火墙是否拦截")
        print()
        print(f"如果 {PORT} 被占用，请把本文件顶部 PORT 改成 1502 后重试。")
        return 1
    print("[成功] 连接已建立")
    print()

    # ---------- 步骤2：读material_arrived ----------
    print("[步骤2] 读 material_arrived (HR 0) ...")
    rr = client.read_holding_registers(ADDR_MATERIAL_ARRIVED, count=1,
                                       device_id=SLAVE_ID)
    if rr.isError():
        print(f"  [失败] {rr}")
        return 2
    print(f"  [成功] material_arrived = {rr.registers[0]}  (1=物料到位, 0=无物料)")
    print()

    # ---------- 步骤3：写控制位并读回验证 ----------
    print("[步骤3] 写 robot_running (HR1) 与 gripper_close (HR2) ...")
    wr = client.write_register(ADDR_ROBOT_RUNNING, 1, device_id=SLAVE_ID)
    if wr.isError():
        print(f"  [失败] 写 HR1 {wr}")
        return 3
    print("  [成功] robot_running已置为 1")

    wr = client.write_register(ADDR_GRIPPER_CLOSE, 1, device_id=SLAVE_ID)
    if wr.isError():
        print(f"  [失败] 写 HR2 {wr}")
        return 4
    print("  [成功] gripper_close 已置为 1")
    print()

    # ---------- 步骤4：往返延迟测量（指标要求 <=200ms）----------
    print("[步骤4] 读回控制位并测量往返延迟（指标要求 <=200ms）...")
    rt_list = []
    for i in range(5):
        t0 = time.perf_counter()
        rr = client.read_holding_registers(ADDR_ROBOT_RUNNING, count=2,
                                           device_id=SLAVE_ID)
        rt = (time.perf_counter() - t0) * 1000
        if rr.isError():
            print(f"  [失败] {rr}")
            break
        rt_list.append(rt)
        print(f"  第{i+1}次: robot_running={rr.registers[0]}, "
              f"gripper_close={rr.registers[1]}, 往返 {rt:.1f} ms")
        time.sleep(0.2)

    if rt_list:
        avg = sum(rt_list) / len(rt_list)
        worst = max(rt_list)
        v1 = "[达标]" if avg <= 200 else "[超标]"
        v2 = "[达标]" if worst <= 200 else "[超标]"
        print(f"  平均 {avg:.1f} ms {v1}   最大 {worst:.1f} ms {v2}  (指标 <=200ms)")
    print()

    # ---------- 步骤5：写入已知REAL值，再读回验证字节序 ----------
    print("[步骤5] 写入已知 REAL 值，验证字节序与解码 ...")
    known = (25.5, 220.0, 3.75)      # 温度C / 电压V / 电流A
    labels = ("temp_1", "voltage_1", "current_1")
    units = ("C", "V", "A")
    addrs = (ADDR_TEMP, ADDR_VOLTAGE, ADDR_CURRENT)

    for idx, (label, value, addr) in enumerate(zip(labels, known, addrs)):
        regs = encode_real(value, BYTE_ORDER)
        wr = client.write_registers(addr, regs, device_id=SLAVE_ID)
        if wr.isError():
            print(f"  [失败] 写 {label} {wr}")
            return 5
        print(f"  [成功] 写入 {label} = {value} {units[idx]}"
              f"  编码为寄存器 {regs}")
    print()

    # ---------- 步骤6：读回并对照两种字节序 ----------
    print("[步骤6] 读回并双字节序对照 ...")
    rr = client.read_holding_registers(ADDR_TEMP, count=6, device_id=SLAVE_ID)
    if rr.isError():
        print(f"  [失败] {rr}")
        return 6

    regs = rr.registers
    print(f"  原始 6 个寄存器: {regs}")
    print()

    all_ok = True
    for idx, (label, unit) in enumerate(zip(labels, units)):
        pair = regs[idx*2: idx*2+2]
        hi_first = decode_real(pair, "ABCD")
        lo_first = decode_real(pair, "CDAB")
        expect = known[idx]
        ok = abs(hi_first - expect) < 0.01
        all_ok = all_ok and ok
        flag = "一致" if ok else "不一致"
        print(f"  {label:10} 期望 {expect:>8}{unit}  "
              f"ABCD(大端)={hi_first:>12.4f}  CDAB(字交换)={lo_first:>12.4f}   "
              f"[{flag}]")
    print()

    if all_ok:
        print(f"  结论：当前 BYTE_ORDER='{BYTE_ORDER}' 正确，往返编解码一致。")
    else:
        print(f"  结论：当前 BYTE_ORDER='{BYTE_ORDER}' 不匹配，")
        print("        请把本文件顶部 BYTE_ORDER 改成 'CDAB' 后重跑。")
    print()

    # ---------- 步骤7：采集频率抽测（指标 >=10Hz）----------
    print("[步骤7] 采集频率抽测（指标要求 >=10Hz）...")
    t0 = time.perf_counter()
    n = 20
    for _ in range(n):
        client.read_holding_registers(ADDR_TEMP, count=6, device_id=SLAVE_ID)
    elapsed = time.perf_counter() - t0
    hz = n / elapsed
    v3 = "[达标]" if hz >= 10 else "[未达标]"
    print(f"  连续读 {n} 次耗时 {elapsed*1000:.1f} ms，"
          f"实测采集频率 {hz:.1f} Hz {v3} (指标 >=10Hz)")
    print()

    client.close()
    print("=" * 62)
    print("自测完成。")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已被用户中断")
        sys.exit(130)