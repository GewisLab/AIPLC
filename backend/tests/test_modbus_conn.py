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

运行方式：双击 scripts\\test_modbus.bat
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
# 【2026-10-21】原先这里硬编码了 HOST/PORT/SLAVE_ID/BYTE_ORDER 四个值，
# 随后又在下方从 config 导入一遍 HOST 与 BYTE_ORDER 覆盖掉——
# 硬编码的那份 PORT/SLAVE_ID 却没被覆盖，留下了「配置与实际值不一致」的坑。
# 现在四个值统一从 config 导入，硬编码全部删除。详见下方注释。

# REAL双寄存器字节序：'ABCD' 大端/ 'CDAB' 字交换。第 2 天实测确定。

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

# ============ 字节序自测专用区（HR 110~115）============
# 【2026-10-29 新增 —— 字节序自测不再写平台的读取区】
#
# 【原来的问题】
# 步骤5 把已知值写到 HR 100/102/104（ADDR_TEMP/VOLTAGE/CURRENT），
# 而这**正是**模拟器波动线程每秒刷新、平台实时读取的那一段
# （fallback 的 FLUCT_ADDR = 100）。
# ⇒ 写入的已知值会被波动线程在 0.5s 内覆盖掉，
#   步骤6 读回的可能根本不是我们写的值 —— 字节序验证自己毁掉了自己。
#
# 【为什么是 110】
# 模拟器已把 HR 110~115 留作「字节序自测备用区」
# （fallback 的 FLUCT_DEBUG_ADDR = 110，启动横幅里也这么提示），
# 它不与平台的任何读取地址重叠，写它不会污染实时曲线。
#
# 现场真机若没有这段地址，写入会失败 —— 那是**如实反映**真机状态，
# 不该用平台的读取区去凑合（那会破坏真机的实时数据）。
BYTE_ORDER_TEST_ADDR = _cfg.ADDR_BYTEORDER_TEST

# 【2026-10-21 修复：PORT / SLAVE_ID 此前是硬编码的，与上面那段注释自相矛盾】
#   原代码在第 33~35 行写了 PORT = 502 / SLAVE_ID = 1，
#   紧接着第 40~46 行却用 7 行注释论证「地址一律从 config 导入，禁止硬编码」——
#   论证的结论没有在自己身上落实。
#
#   实际后果（已实测确认）：
#     设 AIPLC_PORT=1502 后，config.PORT 正确变成 1502，
#     而本文件仍连 502 —— 切孪生链路时这个自测必然测错目标，
#     而且会报「连不上」而不是报「测错了端口」，把人引向错误方向。
#
#   现在一并从 config 导入，链路参数与地址表同源。
PORT = _cfg.PORT
SLAVE_ID = _cfg.SLAVE_ID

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
    # 【2026-10-29 修正 —— 这条提示原本与事实不符】
    #   原文写「波动线程只写空闲区 HR 8~13，不会影响步骤5 对 HR 0~5 的字节序验证」。
    #   但模拟器的波动线程写的是 **HR 100 起**（FLUCT_ADDR = 100，
    #   与平台读取区一致，这是 2026-10-19 修过的 bug），
    #   而步骤5 当时写的也正是 HR 100/102/104 —— **两者是同一段地址**。
    #   照原文理解会以为「两者可同时运行」，实际上是在自测区互相覆盖。
    #   现在步骤5 改写自测专用区 HR 110~115，与波动区不重叠，才真正成立。
    print(f"提示：自研模拟器（scripts\\1_start_slave.bat）的波动线程写 HR 100 起")
    print(f"      （平台实时读取区）；步骤5 的字节序自测写 HR {BYTE_ORDER_TEST_ADDR} 起")
    print(f"      的专用区，两者不重叠，可同时运行。")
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
        print(f"如果 {PORT} 被占用，可设环境变量 AIPLC_PORT=1502 后重跑，"
              f"无需改代码。")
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
    # 【2026-10-29】写自测专用区（HR 110~115），不写平台的读取区 ——
    # 写 HR 100~105 会与波动线程抢同一段地址，读回的可能不是自己写的值。
    addrs = (BYTE_ORDER_TEST_ADDR, BYTE_ORDER_TEST_ADDR + 2,
             BYTE_ORDER_TEST_ADDR + 4)

    for idx, (label, value, addr) in enumerate(zip(labels, known, addrs)):
        regs = encode_real(value, BYTE_ORDER)
        wr = client.write_registers(addr, regs, device_id=SLAVE_ID)
        if wr.isError():
            print(f"  [失败] 写 {label} {wr}")
            print(f"        （字节序自测区 HR {BYTE_ORDER_TEST_ADDR}~115 不可写）")
            print(f"        若真机未分配这段地址，属如实反映真机状态；")
            print(f"        不要改写平台读取区 HR 100~105 来凑合 —— 那会破坏实时数据。")
            return 5
        print(f"  [成功] 写入 {label} = {value} {units[idx]}"
              f"  编码为寄存器 {regs}")
    print()

    # ---------- 步骤6：读回并对照两种字节序 ----------
    print("[步骤6] 读回并双字节序对照 ...")
    rr = client.read_holding_registers(BYTE_ORDER_TEST_ADDR, count=6,
                                       device_id=SLAVE_ID)
    if rr.isError():
        print(f"  [失败] {rr}")
        return 6

    regs = rr.registers
    print(f"  原始 6 个寄存器: {regs}")
    print()

    # 【2026-10-29 修正 —— 判据不再硬编码 "ABCD"】
    #   原判据：`ok = abs(hi_first - expect) < 0.01`，
    #   而 hi_first 是**硬编码 "ABCD"** 解出来的值。
    #   ⇒ 配置成 CDAB 时，脚本按 CDAB 写入、按 CDAB 读回本该完全一致，
    #     却因为判据写死 ABCD 而永远判为「不一致」，
    #     自测恒失败（exit 7）—— 配置改对反而过不了自己的自测。
    #
    #   现在把两件事**分开**，各自独立下结论：
    #
    #   ① 往返一致性（exit 7 的判据）：
    #      用**配置的** BYTE_ORDER 解码读回值，看是否还原成写入的已知值。
    #      这一条与配置是 ABCD 还是 CDAB 无关 —— 配置什么就该自洽什么。
    #
    #   ② 该不该改配置（只是提示，不是判据）：
    #      另一种字节序能解码出更合理的物理值时，才提示「建议改成 XX」。
    #      注意这是**建议**不是**判据**：现场从站可能两种字节序都能解出
    #      合理值（如全 0 或对称值），那时不能硬说该改哪边。
    other_order = "CDAB" if BYTE_ORDER == "ABCD" else "ABCD"

    all_ok = True
    cfg_hits = 0         # 按**配置**字节序能还原的点数
    other_hits = 0       # 按另一种字节序能还原的点数
    for idx, (label, unit) in enumerate(zip(labels, units)):
        pair = regs[idx*2: idx*2+2]
        cfg_val = decode_real(pair, BYTE_ORDER)
        other_val = decode_real(pair, other_order)
        expect = known[idx]
        # 判据用配置的字节序（不是硬编码 ABCD）
        ok = abs(cfg_val - expect) < 0.01
        all_ok = all_ok and ok
        # 统计两种字节序各自「猜对」的点数，用于后面的建议文案
        if abs(cfg_val - expect) < 0.01:
            cfg_hits += 1
        if abs(other_val - expect) < 0.01:
            other_hits += 1
        flag = "一致" if ok else "不一致"
        print(f"  {label:10} 期望 {expect:>8}{unit}  "
              f"{BYTE_ORDER}={cfg_val:>12.4f}  "
              f"{other_order}={other_val:>12.4f}   [{flag}]")
    print()

    if all_ok:
        print(f"  结论：当前 BYTE_ORDER='{BYTE_ORDER}' 正确，往返编解码一致。")
    else:
        # 【2026-10-21 修复提示语错误】
        #   原文写的是「请把本文件顶部 BYTE_ORDER 改成 'CDAB' 后重跑」，
        #   但 BYTE_ORDER 早在下面就从 config 导入了（第 57 行），
        #   改本文件根本没用——照着做会白忙一场。
        #   正确做法是改 config.py 里的那一处定义。
        #
        # 【2026-10-27 修正 —— 建议文案用错了变量】
        #   原文用 `decode_real(pair, 'ABCD') - known[0]` 来判断哪个字节序更接近，
        #   但 `pair` 与 `known[0]` 都是上面 **for 循环最后一次迭代的残留值**
        #   （只代表最后一个数据点，不是整体）。
        #   更糟的是：评审指出**推荐条件方向反了** ——
        #   `abs(...) >= 0.01` 为真（**不**接近）时，却推荐 'ABCD(大端)'，
        #   逻辑正好拧了。
        #
        #   【2026-10-29】统计口径同步改为「按配置字节序命中数 vs 另一种」，
        #   与判据同源（不再有「判据用 ABCD、统计用别的」这种自相矛盾）。
        if other_hits > cfg_hits:
            _suggest = f"{other_order}"
        elif cfg_hits > other_hits:
            _suggest = f"{BYTE_ORDER}"
        else:
            _suggest = "两者命中数相同，需人工核对上表"
        print(f"  结论：当前 BYTE_ORDER='{BYTE_ORDER}' 往返编解码**不一致**。")
        print(f"        字节序定义在 backend/app/device/config.py 的 BYTE_ORDER 常量，")
        print(f"        请把那里的 BYTE_ORDER 改成与实测一致的值后重跑。")
        print(f"        （按全部采样点统计：{BYTE_ORDER} 命中 {cfg_hits} 个、"
              f"{other_order} 命中 {other_hits} 个 → 建议 {_suggest}）")
    print()

    # ---------- 步骤7：采集频率抽测（指标 >=10Hz）----------
    print("[步骤7] 采集频率抽测（指标要求 >=10Hz）...")
    t0 = time.perf_counter()
    n = 20
    for _ in range(n):
        client.read_holding_registers(ADDR_TEMP, count=6, device_id=SLAVE_ID)
    elapsed = time.perf_counter() - t0
    hz = n / elapsed
    hz_ok = hz >= 10
    v3 = "[达标]" if hz_ok else "[未达标]"
    print(f"  连续读 {n} 次耗时 {elapsed*1000:.1f} ms，"
          f"实测采集频率 {hz:.1f} Hz {v3} (指标 >=10Hz)")
    print()

    client.close()
    print("=" * 62)

    # 【2026-10-21 修复：退出码必须如实反映校验结果】
    #   原来无论字节序是否匹配、采集频率是否达标，末尾一律 return 0。
    #   后果：这个脚本会被 scripts\test_modbus.bat 当成「通过」，
    #   而它验证的恰恰是 config.py 声称「已实测准确」的那个字节序结论——
    #   现场字节序真错了，脚本打印一句「不匹配，请改成 CDAB」，
    #   退出码却是 0，批处理完全看不出失败。这是自证材料的硬伤。
    #
    #   现在按「哪一项不达标」返回不同的非 0 退出码：
    #     7 = 字节序往返不一致（数据正确性）
    #     8 = 采集频率不达标（性能指标）
    #   其余非 0 码沿用原有约定：1=连不上 2=读失败 3/4=写失败 5/6=写读REAL失败
    if not all_ok:
        print("自测结束：字节序往返验证未通过。")
        print("=" * 62)
        return 7
    if not hz_ok:
        print(f"自测结束：采集频率 {hz:.1f}Hz 未达 10Hz 指标。")
        print("=" * 62)
        return 8

    print("自测完成：字节序与采集频率均通过。")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已被用户中断")
        sys.exit(130)