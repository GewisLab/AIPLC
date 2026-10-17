"""
孪生链路实时验证 —— 位置 + 速度 + 加速度（Step44）

【这个脚本解决什么】
昨天已经打通位置通道（能读到六关节角），今天补了速度/加速度。
现在要把三者串起来做端到端验证：

    Sim IPT 拖动机械臂
        ↓ Modbus write
    1502 从站 HR 0~11
        ↓ 后端读+ 差分解算
    速度 / 加速度 数值是否合理

【怎么用】
1. 双击 3_start_twin_slave.bat（起 1502 从站）
2. Sim IPT 里点「开始」
3. 双击本脚本
4. **然后去 Sim IPT 里拖动机械臂的 A1 滑块**，看速度数字变化

运行：
  .venv\\Scripts\\python.exe tools\\check_twin_motion.py
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from pymodbus.client import ModbusTcpClient   # noqa: E402
from backend.app.device.codec import decode_real   # noqa: E402
from backend.app.device import config# noqa: E402
from backend.app.services.motion_calc import (  # noqa: E402
    NOMINAL_DT,
    MotionSolver,
)

PORT = 1502
HOST = "127.0.0.1"
SLAVE_ID = 1
DURATION = 60.0          # 观察 60 秒，够你慢慢拖

OK = "\033[92m✓\033[0m"
BAD = "\033[91m✗\033[0m"


def line(msg: str = "") -> None:
    print(msg)


def main() -> int:
    line("=" * 76)
    line("  孪生链路验证 —— 位置 / 速度 / 加速度")
    line("=" * 76)
    line()

    cli = ModbusTcpClient(HOST, port=PORT, timeout=3)
    if not cli.connect():
        line(f"{BAD} 连不上 {HOST}:{PORT}")
        line()
        line("请检查：")
        line("  1)3_start_twin_slave.bat 的黑窗口是否还开着")
        line("  2) Sim IPT 里是否点了「开始」")
        return 1

    line(f"{OK} 已连接 {HOST}:{PORT} #{SLAVE_ID}")
    line()
    line("现在去 Sim IPT 里拖动机械臂的 A1 / A2 滑块，")
    line("下面每行的速度数值应该跟着变。")
    line()
    line("  时刻  " + "".join(f"{'A' + str(i + 1):>8}" for i in range(6))
         + f"{'最大速度':>11}{'最大加速度':>12}  状态")
    line("  " + "-" * 76)

    solver = MotionSolver()
    samples = 0
    valid = 0
    moving_frames = 0
    peak_speed = 0.0
    first_angles = None
    last_angles = None
    t_end = time.time() + DURATION

    try:
        while time.time() < t_end:
            rr = cli.read_holding_registers(
                address=config.ADDR_JOINT_BASE,
                count=config.JOINT_COUNT * 2,
                device_id=SLAVE_ID)
            angles = [round(decode_real(rr.registers[i * 2:i * 2 + 2],
                                        config.BYTE_ORDER), 2)
                      for i in range(config.JOINT_COUNT)]
            m = solver.solve(angles)
            samples += 1

            if first_angles is None:
                first_angles = list(angles)
            last_angles = list(angles)

            if m["speeds"]:
                valid += 1
                sp = "".join(f"{v:8.2f}" for v in m["speeds"])
                mx = f"{m['speed_max']:11.2f}"
                ac = f"{m['accel_max']:12.2f}"
                state = "运动中" if m["moving"] else "静止"
                line(f"  {samples:4d} {sp}{mx}{ac}  {state}")
                if m["moving"]:
                    moving_frames += 1
                    peak_speed = max(peak_speed, m["speed_max"])
            else:
                line(f"  {samples:4d}  {''.join(f'{v:8.2f}' for v in angles)}"
                     f"{'--':>11}{'--':>12}  首帧")

            time.sleep(NOMINAL_DT)
    except KeyboardInterrupt:
        line()
        line("已手动停止")
    finally:
        cli.close()

    line()
    line("=" * 76)
    line("  验证结论")
    line("=" * 76)
    line()

    # 位置是否变化过
    changed = (first_angles != last_angles)
    line(f"  起始关节角{'':<4}{first_angles}")
    line(f"  结束关节角{'':<4}{last_angles}")
    line()
    if changed:
        line(f"  {OK} 位置通道正常 —— 关节角随Sim IPT 操作发生了变化")
    else:
        line(f"  {BAD} 位置全程没变化")
        line("      → 你可能没拖动滑块，或者信号没绑上")
    line()

    # 速度是否解算出来
    if valid > 0:
        line(f"  {OK} 速度通道正常 —— {valid}/{samples} 帧解算出有效速度")
    else:
        line(f"  {BAD} 没有任何一帧解算出速度")
    line()

    # 是否捕捉到运动
    if moving_frames > 0:
        line(f"  {OK} 捕捉到运动 {moving_frames} 帧，峰值速度 "
             f"{peak_speed:.2f} °/s")
        line(f"      换算成人工拖动速度：约 {peak_speed / NOMINAL_DT:.1f} °/s"
             f"（每 0.5s 变化 {peak_speed / 2:.1f}°）")
    else:
        line(f"  {BAD} 全程没捕捉到运动 —— 请去 Sim IPT 拖动关节滑块")
    line()

    st = solver.get_stats()
    line(f"  解算帧数 {st['total_frames']}，异常丢弃 {st['skipped_frames']} 帧")
    line(f"  解算方法 {st['method']}")
    line()
    line("=" * 76)

    if changed and valid > 0 and moving_frames > 0:
        line("全部通过：位置、速度、加速度三个通道端到端打通。")
        line("=" * 76)
        return 0

    line("有项目未通过，请按上面的提示检查。")
    line("=" * 76)
    return 1


if __name__ == "__main__":
    sys.exit(main())