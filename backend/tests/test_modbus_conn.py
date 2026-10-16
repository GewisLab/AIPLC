"""
Modbus 连通性自测脚本

【重要发现】Modbus Slave 试用版只支持保持寄存器（Holding Registers）：
    功能码 3 (读) / 6 (写单) / 16 (写多) —— 可用
    功能码 1/5/15 (线圈) / 4 (输入寄存器) —— 返回 exception_code=1 非法功能码
这是 Witte Software 演示版的功能限制，不是地址表问题。

【地址表从config.py 导入，不在本文件硬编码】
本文件原先自己写了一套地址（temp=0x10、volt=0x12、curr=0x14），
与 config.py 的（temp=0、volt=2、curr=4）不一致，导致测试把 220V
写到 HR18 而项目读 HR2~3，电压显示 0V并触发紧急停机。
现统一从 config 导入，保证地址永远一致。详见下方注释。

运行方式：双击 D:\\ai-robot-competition\\test_modbus.bat
"""

import os
import sys
import time
import struct

# 保证能import到项目根目录下的 backend 包。
# 本脚本既可能被 `python backend/tests/test_modbus_conn.py` 直接运行，
# 也可能被 test_modbus.bat 从项目根目录运行，两种情况下 sys.path 都不同，
# 所以这里手动把项目根目录加进去。
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# ============ 全项目唯一地址标准（与 AGENTS.md 一致）============
HOST = "127.0.0.1"
PORT = 502          # 若被占用改1502，并同步更新 AGENTS.md
SLAVE_ID = 1

# REAL双寄存器字节序：'ABCD' 大端/ 'CDAB' 字交换。第 2 天实测确定。
BYTE_ORDER = "ABCD"

# ============ 关键：地址一律从 config 导入，禁止在本文件硬编码 ============
# 【踩过的坑】本文件原先自己写了一套地址（temp=0x10、volt=0x12、curr=0x14），
# 而 config.py 里是 temp=0、volt=2、curr=4。两者不一致导致：
#   本测试把 220V 写到 HR18，项目读 HR2~3 拿到的是 0
#   → 电压显示 0V → 触发紧急级报警自动停机。
# 项目原则是「全项目地址表只在 config.py 定义一处」，测试脚本也不例外。
# 现在直接导入，保证永远一致。
from backend.app.device import config as _cfg
from backend.app.device.codec import encode_real as _encode_real_cfg

ADDR_MATERIAL_ARRIVED = _cfg.ADDR_MATERIAL_ARRIVED
ADDR_ROBOT_RUNNING = _cfg.ADDR_ROBOT_RUNNING
ADDR_GRIPPER_CLOSE = _cfg.ADDR_GRIPPER_CLOSE
ADDR_TEMP = _cfg.ADDR_TEMP          # 占 2 个寄存器
ADDR_VOLTAGE = _cfg.ADDR_VOLTAGE    # 占 2 个寄存器
ADDR_CURRENT = _cfg.ADDR_CURRENT    # 占 2 个寄存器
HOST = _cfg.HOST
BYTE_ORDER = _cfg.BYTE_ORDER
# 导入成功即证明地址表一致，无需再断言


def encode_real(value, order=BYTE_ORDER):
    """
    把一个 Python 浮点数编码成 2 个 Modbus 保持寄存器（IEEE754 单精度）。

    直接复用 device/codec.py 的实现，避免两处代码算出不同结果。

    参数：
      value : 要写入的浮点数，例如 25.5
      order : 'ABCD' = 大端（高字在前）；'CDAB' = 字交换（低字在前）
    返回  ：[寄存器1, 寄存器2] 两个 16 位整数
    """
    return _encode_real_cfg(value, order)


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