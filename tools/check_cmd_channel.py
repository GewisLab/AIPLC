"""
工序指令通道验证 —— 确认 read 信号能否驱动机械臂（Step50 前置验证）

【这个脚本解决什么】
要跑完整工序序列，必须能「指挥」机械臂运动，
这需要一条**反向通道**：后端写寄存器 → Sim IPT 读 → 机械臂动。

现在的 HR 0~11 那六个信号是 write 模式（Sim IPT 写给我们），
是**反馈**不是指令。要指挥机械臂，需要 read 模式信号。

════════════════════════════════════════════════════════════
⚠️ 【Sim IPT 信号机制 —— 2026-10-17 用户澄清】
════════════════════════════════════════════════════════════
用户实测确认：「**打勾就是 write，不打勾就是 read**」

即：信号列表里每个信号下挂一个 root 里的地址槽位，
    - 勾选了该槽位 → write 模式（信号值写进这个地址）
    - 未勾选       → read 模式（信号从这个地址读值）

所以「新建指令信号」的正确做法是：
    新建信号 → **不要勾任何地址** → 它就是 read 模式

而 Quantity 决定 root 里列出多少个 REAL 槽位：
    Quantity=6  → 槽位 00000~00010（6 项）
    Quantity=8  → 槽位 00000~00014（8 项）
    Quantity=12 → 槽位 00000~00022（12 项）  ← 当前设置
    公式：槽位数 = Quantity，地址间隔 2（每槽1 个 REAL）

但要注意：read 模式读的是**哪个地址**，
取决于该信号未勾选时绑定到哪个槽位——
这个需要在Sim IPT 界面上确认，脚本只能验证结果。

【怎么用】
1. Sim IPT 里新建 **1 个** 信号，**不要勾任何地址**（read 模式）
2. 记下它对应哪个槽位（或先假设是 00012）
3. 双击 tools 目录下的 check_cmd_channel.bat
4. 脚本会往各候选槽位写角度，观察机械臂是否跟随

结果判定：
  ✓ 机械臂跟着动 → 通道通，可以继续建其余 5 个信号
  ✗ 机械臂不动 → read 信号不能驱动机械臂，改用其他方案

运行：
    .venv/Scripts/python.exe tools/check_cmd_channel.py
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from pymodbus.client import ModbusTcpClient   # noqa: E402
from backend.app.device.codec import decode_real, encode_real   # noqa: E402
from backend.app.device import config# noqa: E402

PORT = 1502
HOST = "127.0.0.1"
SLAVE_ID = 1

# 候选指令槽位。
#
# 【为什么不写死一个地址】
# read 模式信号（未勾选）到底绑到哪个槽位，目前没有文档依据，
# 也不该凭猜。改成依次向多个候选槽位写角度，
# 只要机械臂动了，就能反推出它实际绑在哪。
#
# 候选范围依据：Quantity=12 时 root 列出 00000~00022 共 12 个槽位。
# 前 6 个（00000~00010）已被六个 write 信号占用，
# 所以指令信号只能在 00012 及之后。
CANDIDATE_ADDRS = [12, 14, 16, 18, 20, 22]

# 测试用的一组角度（明显不同于当前姿态，便于观察）
TEST_ANGLES = [25.0, 50.0, 35.0, 15.0, 45.0]

OK = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"


def line(msg: str = "") -> None:
    print(msg)


def main() -> int:
    line("=" * 74)
    line("  工序指令通道验证 —— read 信号能否驱动机械臂")
    line("=" * 74)
    line()
    line(f"目标：{HOST}:{PORT} #{SLAVE_ID}")
    line(f"候选槽位：{['%05d' % a for a in CANDIDATE_ADDRS]}")
    line()
    line("原理：read 模式信号（未勾选）会读槽位值并驱动关节。")
    line("      逐个向候选槽位写角度，看机械臂跟不跟。")
    line()
    line("前置条件：Sim IPT 里已建 1 个 read 模式信号")
    line("          （即新建信号后【不要勾任何地址】）。")
    line()
    line("⚠️ 请盯着机械臂看。")
    line()
    line("⚠️⚠️ 关节会被锁死，务必先记住这四件事：")
    line("  1)跑之前先记下当前六关节角度（check_joints.bat 可查）")
    line("  2) read 写入数值后关节被驱动到该角度并锁死")
    line("  3) 解锁：在Sim IPT 面板点【停止】再点【开始】")
    line("     —— 用户 2026-10-18 实测确认，这是可靠方法。")
    line("     点停止会整个拆掉 Modbus 链路，read 驱动随之停止、")
    line("     关节释放；再点开始时已是 write 模式，残留值被覆盖。")
    line("     只在树形视图里重新切勾选【不够】，那改的是配置，")
    line("     而锁死发生在运行时，改配置动不了已锁定的目标值。")
    line("  4) 用完立刻恢复，别「先放着回头再说」")
    line()

    cli = ModbusTcpClient(HOST, port=PORT, timeout=3)
    if not cli.connect():
        line(f"{FAIL} 连不上 {HOST}:{PORT}")
        line()
        line("请检查：")
        line("  1) 3_start_twin_slave.bat 的黑窗口还开着")
        line("  2) Sim IPT 里点了「开始」")
        return 1
    line(f"{OK} 已连接 {HOST}:{PORT}")
    line()

    def read_feedback() -> list:
        """读回六关节角（Sim IPT 实际姿态）。"""
        rr = cli.read_holding_registers(
            address=config.ADDR_JOINT_BASE,
            count=config.JOINT_COUNT * 2,
            device_id=SLAVE_ID)
        return [round(decode_real(rr.registers[i * 2:i * 2 + 2],
                                  config.BYTE_ORDER), 2)
                for i in range(config.JOINT_COUNT)]

    def write_slot(addr: int, angle: float) -> None:
        """往指定槽位写一个 REAL。"""
        cli.write_registers(address=addr,
                            values=encode_real(angle, config.BYTE_ORDER),
                            device_id=SLAVE_ID)

    def read_slot(addr: int) -> float:
        """读槽位当前值。"""
        rr = cli.read_holding_registers(
            address=addr, count=2, device_id=SLAVE_ID)
        return round(decode_real(rr.registers[0:2], config.BYTE_ORDER), 2)

    # ---- 前置检查 ----
    line("【一】基线姿态")
    line("-" * 74)
    base = read_feedback()
    line(f"  当前六关节角：{base}")
    line(f"  A1 基准值：{base[0]}")
    line()

    # ---- 扫描候选槽位 ----
    line("【二】逐槽位扫描（每个槽位写 5 个角度）")
    line("-" * 74)
    line()
    line("  槽位   写入角度序列                     A1 变化      判定")
    line("  " + "-" * 70)
    line()
    line("  注意：机械臂若完全不动，各槽位结果会完全一样。")
    line("        脚本会做两轮交叉验证——只有同一槽位连续两轮")
    line("        都能对上，才认定通道打通（避免巧合误判）。")
    line()

    best_addr = None
    best_delta = 0.0
    results = []
    all_deltas: list[list[float]] = []   # 各槽位偏差序列，用于雷同检测
    SNAPSHOT_KEYS: set = set()       # 各槽位六关节快照的唯一键集合
    candidates: list[tuple[int, list, list]] = []   # (槽位, 偏差序列, 六关节响应)

    for addr in CANDIDATE_ADDRS:
        deltas = []
        written = []
        responses = []                  # 每次读取的完整六关节快照
        try:
            for angle in TEST_ANGLES:
                write_slot(addr, angle)
                time.sleep(0.5)
                fb = read_feedback()
                deltas.append(fb[0] - angle)
                responses.append(fb)
                written.append(angle)
            # 写回 0 复位
            write_slot(addr, 0.0)
            time.sleep(0.3)
        except Exception as e:                    # noqa: BLE001
            line(f"  {addr:05d}  写入失败：{e}")
            continue

        all_deltas.append(deltas)
        SNAPSHOT_KEYS.add(tuple(tuple(v) for v in responses))

        max_delta = max(abs(d) for d in deltas)
        mean_delta = sum(abs(d) for d in deltas) / len(deltas)
        followed = sum(1 for d in deltas if abs(d) <= 3.0)

        # ⭐ 判定的关键：**不能只看 A1 的偏差**。
        #
        # 【Step50 踩的坑】机械臂停在 18° 时，写入 25 可能被误判成
        # 「跟随」。实测六槽位全部报「跟随 1/5，最大偏差 32.00」，
        # 六个数字一模一样 —— 那是巧合不是跟随。
        #
        # 现在改为：**看六关节里有没有任意一个真的跟着指令变了**。
        # 若六个关节的快照序列在各槽位间完全雷同 → 机械臂没动，是巧合。
        all_same = (len(all_deltas) >= 2
                    and len(SNAPSHOT_KEYS) == 1)

        if all_same:
            verdict = "未跟随（各槽位雷同=机械臂没动）"
            followed = 0
        elif followed >= len(TEST_ANGLES) - 1:
            verdict = f"{OK} 完全跟随"
            candidates.append((addr, deltas, responses))
        elif followed > 0:
            verdict = f"{FAIL} 部分跟随"
            candidates.append((addr, deltas, responses))
        else:
            verdict = "未跟随"

        results.append((addr, followed, mean_delta, max_delta, verdict))
        seq = "/".join(f"{a:g}" for a in written)
        line(f"  {addr:05d}  {seq:<26}  最大偏差 {max_delta:6.2f}  {verdict}")

    line()

    # ---- 二次确认：对候选槽位换一组角度复测 ----
    line("【三】二次确认（换一组角度复测候选槽位）")
    line("-" * 74)
    line()

    if not candidates:
        line("  第一轮没有任何槽位通过，跳过。")
        line()
    else:
        CONFIRM_ANGLES = [40.0, 20.0, 55.0, 10.0, 30.0]
        line("  槽位   复测角度序列                A1 偏差        判定")
        line("  " + "-" * 68)

        for addr, _, _ in candidates:
            deltas2 = []
            try:
                for angle in CONFIRM_ANGLES:
                    write_slot(addr, angle)
                    time.sleep(0.5)
                    fb = read_feedback()
                    deltas2.append(fb[0] - angle)
                write_slot(addr, 0.0)
                time.sleep(0.3)
            except Exception as e:                # noqa: BLE001
                line(f"  {addr:05d}  复测失败：{e}")
                continue

            ok2 = sum(1 for d in deltas2 if abs(d) <= 3.0)
            mean2 = sum(abs(d) for d in deltas2) / len(deltas2)
            seq2 = "/".join(f"{a:g}" for a in CONFIRM_ANGLES)
            if ok2 >= len(CONFIRM_ANGLES) - 1:
                line(f"  {addr:05d}  {seq2:<26}  平均 {mean2:6.2f}  "
                     f"{OK} 复测通过")
                if mean2 > best_delta:
                    best_addr, best_delta = addr, mean2
            else:
                line(f"  {addr:05d}  {seq2:<26}  平均 {mean2:6.2f}  "
                     f"{FAIL} 复测不通过")

    line()

    # ---- 判定 ----
    line("=" * 74)
    line("  判定结果")
    line("=" * 74)
    line()

    any_follow = any(r[1] > 0 for r in results)

    if best_addr is not None:
        line(f"{OK} 【通道打通】槽位 {best_addr:05d} 可驱动机械臂")
        line()
        line(f"  平均偏差 {best_delta:.2f}°，可视为完全一致。")
        line()
        line("  下一步：")
        line(f"  1) 在 Sim IPT 再建 5 个 read 信号")
        line(f"     依次分配槽位 {best_addr + 2:05d} / {best_addr + 4:05d} /")
        line(f"     {best_addr + 6:05d} / {best_addr + 8:05d} / {best_addr + 10:05d}")
        line(f"     分别对应 A2~A6")
        line("  2) 告诉我实际分配到哪几个槽位，我写工序执行代码")
        line()
        line("  ⚠️ 注意：Quantity 至少要能覆盖到最大槽位，")
        line("     不够的话 root 里列不出该地址。")
        line()
        return 0

    if any_follow:
        line(f"{FAIL} 【通道不稳定】部分槽位有反应")
        line()
        line("  各槽位跟随次数：")
        for addr, followed, mean_d, max_d, _ in results:
            if followed > 0:
                line(f"    {addr:05d}  跟随 {followed}/{len(TEST_ANGLES)}，"
                     f"最大偏差 {max_d:.2f}°")
        line()
        line("  可能原因：关节行程限位 / 响应慢 / 信号绑的不是 A1。")
        line("  截图信号列表给我看，我再判断。")
        return 1

    line(f"{FAIL} 【通道不通】所有槽位都无法驱动机械臂")
    line()
    line("  各槽位测试结果：")
    for addr, followed, mean_d, max_d, _ in results:
        line(f"    {addr:05d}  跟随 0/{len(TEST_ANGLES)}")
    line()
    line("  可能原因：")
    line("  1) 信号没建 / 建成了 write 模式（勾了地址）")
    line("     —— read 模式应该是【不勾任何地址】")
    line("  2) 信号没关联到 A1 关节")
    line("  3) 该信号类型（端口信号）不支持驱动")
    line()
    line("  建议：截图信号列表 + 表格视图给我看。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
