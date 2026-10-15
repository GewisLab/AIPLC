"""
Modbus 连通性自测脚本（第 2 天实测用）

用途：验证我们约定的地址表能否真实读写
  - 协议 Modbus TCP / IP 127.0.0.1 / 端口 502（占用则 1502）/ 从站ID 1
  - Coil 0  读  material_arrived  物料到位
  - Coil 1  写  robot_running     机器人启停
  - Coil 2  写  gripper_close    夹爪闭合
  - HR 0~1  读  temp_1     温度℃ (REAL)
  - HR 2~3  读  voltage_1  电压V (REAL)
  - HR 4~5  读  current_1 电流A (REAL)

运行方式（推荐）：双击 D:\\ai-robot-competition\\test_modbus.bat
"""

import sys
import time
import struct

# ============ 全项目唯一地址表标准（禁止与此处冲突）============
HOST = "127.0.0.1"
PORT = 502          # 若被占用改 1502，并同步更新 AGENTS.md 地址表
SLAVE_ID = 1

# REAL 双寄存器字节序：'ABCD' 或 'CDAB'，第 2 天实测确定
BYTE_ORDER = "ABCD"


def decode_real(words, order=BYTE_ORDER):
    """
    把 Modbus 读到的 2 个 16 位寄存器解析成一个 IEEE754 单精度浮点数（REAL）。

    原理：REAL 占 4 字节（2 个寄存器）。两个寄存器的前后顺序由字节序决定。
      ABCD = 大端（高字在前）—— 绝大多数西门子/施耐德设备用这个
      CDAB = 字交换（低字在前）

    参数：
      words  : [reg1, reg2] 两个寄存器值
      order  : 'ABCD' 或 'CDAB'
    返回：
      浮点数值
    """
    if order == "CDAB":
        # 字交换：把两个寄存器前后调换
        words = [words[1], words[0]]
    # 打包成 4 字节（高字在前，大端）
    raw = struct.pack(">HH", words[0], words[1])
    return struct.unpack(">f", raw)[0]


def main():
    from pymodbus.client import ModbusTcpClient

    print("=" * 60)
    print("Modbus 连通性自测")
    print("=" * 60)
    print(f"目标: {HOST}:{PORT}, 从站ID={SLAVE_ID}, 字节序={BYTE_ORDER}")
    print()

    # ---------- 步骤1：建立连接 ----------
    print("[步骤1] 正在连接 ...")
    client = ModbusTcpClient(HOST, port=PORT, timeout=3)

    if not client.connect():
        print("[失败] 连不上！请检查：")
        print("  1) Modbus Slave 是否已启动？")
        print(f"  2) 端口是否是 {PORT}？")
        print("  3) 防火墙是否拦截？")
        print()
        print("如果 502 被占用，请把脚本顶部 PORT 改成 1502 后重试。")
        client.close()
        return 1

    print("[成功] 连接已建立")
    print()

    # ---------- 步骤2：读 Coil 0（物料到位）----------
    print("[步骤2] 读 Coil 0 (material_arrived 物料到位) ...")
    rr = client.read_coils(address=0, count=1, slave=SLAVE_ID)
    if rr.isError():
        print(f"  [失败] {rr}")
        print("  提示：Slave 里可能没开放 0 号线圈，或从站ID 不对")
        client.close()
        return 2
    print(f"  [成功] material_arrived = {rr.bits[0]}  (1=物料到位, 0=无物料)")
    print()

    # ---------- 步骤3：写 Coil 1/2，再读回验证 ----------
    print("[步骤3] 写 Coil 1 (robot_running) 与 Coil 2 (gripper_close) ...")
    wr = client.write_coil(address=1, value=True, slave=SLAVE_ID)
    if wr.isError():
        print(f"  [失败] 写Coil1 {wr}")
        client.close()
        return 3
    print("  [成功] robot_running 已置为 ON")

    wr = client.write_coil(address=2, value=True, slave=SLAVE_ID)
    if wr.isError():
        print(f"  [失败] 写 Coil2 {wr}")
        client.close()
        return 4
    print("  [成功] gripper_close 已置为 ON")
    print()

    # ---------- 步骤4：读回写入值，测量往返延迟 ----------
    print("[步骤4] 读回 Coil 1/2 并测量往返延迟（指标要求 <=200ms）...")
    rt_list = []
    for i in range(5):
        t0 = time.perf_counter()
        rr = client.read_coils(address=1, count=2, slave=SLAVE_ID)
        rt = (time.perf_counter() - t0) * 1000
        if rr.isError():
            print(f"  [失败] {rr}")
            break
        rt_list.append(rt)
        print(f"  第{i+1}次: robot_running={rr.bits[0]}, gripper_close={rr.bits[1]}, "
              f"往返 {rt:.1f} ms")
        time.sleep(0.2)

    if rt_list:
        avg = sum(rt_list) / len(rt_list)
        verdict = "[达标]" if avg <= 200 else "[超标]"
        print(f"  平均往返 {avg:.1f} ms  {verdict} (指标 <=200ms)")
    print()

    # ---------- 步骤5：读 HR 0~5 三个 REAL 值 ----------
    print("[步骤5] 读 HR 0~5 (temp / voltage / current) ...")
    rr = client.read_holding_registers(address=0, count=6, slave=SLAVE_ID)
    if rr.isError():
        print(f"  [失败] {rr}")
        client.close()
        return 5

    regs = rr.registers
    temp = decode_real(regs[0:2])
    volt = decode_real(regs[2:4])
    curr = decode_real(regs[4:6])
    print(f"  原始寄存器值: {regs}")
    print(f"  temp_1    (HR 0~1) = {temp:.3f} C")
    print(f"  voltage_1 (HR 2~3) = {volt:.3f} V")
    print(f"  current_1 (HR 4~5) = {curr:.3f} A")
    print()

    # ---------- 步骤6：双字节序对照，帮第2天定字节序 ----------
    print("[步骤6] 双字节序对照（帮你确认 ABCD 还是 CDAB）...")
    raw_hi_first = struct.unpack(">f", struct.pack(">HH", regs[0], regs[1]))[0]
    raw_lo_first = struct.unpack(">f", struct.pack(">HH", regs[1], regs[0]))[0]
    print(f"  HR0~1 按 ABCD(大端) 解析 = {raw_hi_first:.3f}")
    print(f"  HR0~1 按 CDAB(字交换) 解析 = {raw_lo_first:.3f}")
    print("  哪个数值像真实的温度（20~80 之间），就选哪个字节序，")
    print("  然后把本脚本顶部 BYTE_ORDER 改成对应值。")
    print()

    # ---------- 收尾 ----------
    client.close()
    print("=" * 60)
    print("自测完成。若上面全部 [成功]，说明地址表与通信都没问题。")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        print("\n已被用户中断")
        code = 130
    sys.exit(code)