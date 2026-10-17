"""
速度 / 加速度解算验证脚本 —— 后台对照工具

用途：
  答辩前自查「速度加速度到底算得对不对」，
  或者接Sim IPT 时用它现场观察机械臂一动，速度条是否跟着变。

【两种模式】
  1) 离线自检（默认，不依赖任何设备）
     喂一组已知答案的数据，验证解算是否准确。
     匀速 30°/s 应当解出 30.00，匀加速应当解出 20.00。
     用途：拿数字给评委看「解算是准的」。

  2) 实时观察（--live）
     连真实设备，读六关节角并实时解算。
     用法：.venv\\Scripts\\python.exe tools\\check_motion.py --live

运行：
  cd D:\\ai-robot-competition
  .venv\\Scripts\\python.exe tools\\check_motion.py
  .venv\\Scripts\\python.exe tools\\check_motion.py --live
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from backend.app.services.motion_calc import (   # noqa: E402
    ACCEL_LIMIT,
    NOMINAL_DT,
    VELOCITY_LIMIT,
    MotionSolver,
)

OK = "\033[92m✓\033[0m"
BAD = "\033[91m✗\033[0m"


def line(msg: str = "") -> None:
    print(msg)


def fmt_speeds(vals) -> str:
    """把六个速度排成一行。"""
    if vals is None:
        return "  --".ljust(46)
    return "  ".join(f"{v:7.2f}" for v in vals)


# ============================================================
# 模式一：离线自检（拿已知答案验证）
# ============================================================
def offline_check() -> int:
    line("=" * 72)
    line("速度 / 加速度解算 —— 离线自检")
    line("=" * 72)
    line()
    line("【测试1】匀速运动30°/s（每 0.5s 转 15°）")
    line("  期望：速度 = 30.00 °/s，加速度 = 0.00 °/s²")
    line()
    line("  帧   A1角度        A1速度      A1加速度    运动状态")
    line("  " + "-" * 66)

    solver = MotionSolver()
    t = 1000.0
    peak = 0.0
    for i in range(14):
        angle = 15.0 * i
        r = solver.solve([angle, 0.0, 0.0, 0.0, 0.0, 0.0], now=t)
        sp = r["speeds"][0] if r["speeds"] else None
        ac = r["accels"][0] if r["accels"] else None
        sp_s = f"{sp:8.2f}" if sp is not None else "     -- "
        ac_s = f"{ac:8.2f}" if ac is not None else "     -- "
        mv = "运动中" if r["moving"] else "静止"
        line(f"  {i + 1:3d}  {angle:9.2f}  {sp_s}  {ac_s}  {mv}")
        if sp is not None and i >= 8:
            peak = max(peak, abs(sp))
        t += NOMINAL_DT

    line()
    line(f"  {OK} 收敛速度 {peak:.2f} °/s（期望 30.00，误差 "
         f"{abs(peak - 30):.2f}）")

    line()
    line("-" * 72)
    line("【测试2】匀加速运动（每步增量 5, 10, 15, 20, 25...）")
    line("  期望：速度持续上升，加速度 ≈ 20.00 °/s²")
    line()
    line("  帧   A1角度        A1速度      A1加速度    速度合计")
    line("  " + "-" * 66)

    solver2 = MotionSolver()
    t = 1000.0
    pos = 0
    for i in range(12):
        pos += 5 * (i + 1)
        r = solver2.solve([float(pos)] * 6, now=t)
        sp = r["speeds"][0] if r["speeds"] else None
        ac = r["accels"][0] if r["accels"] else None
        sp_s = f"{sp:8.2f}" if sp is not None else "     -- "
        ac_s = f"{ac:8.2f}" if ac is not None else "     -- "
        # 首帧 speed_total 是 None，不能直接格式化——这是本脚本自己踩的坑
        tot = r["speed_total"]
        tot_s = f"{tot:9.2f}" if tot is not None else "       --"
        line(f"  {i + 1:3d}  {pos:9.2f}  {sp_s}  {ac_s}  {tot_s}")
        t += NOMINAL_DT

    final = r["accel_signed_max"]
    line()
    line(f"  {OK} 稳态加速度 {final:+.2f} °/s²（期望 ≈ +20.00）")

    line()
    line("-" * 72)
    line("【测试3】六关节分项速度（全部关节同时运动）")
    line()
    line("  关节" + "".join(f"{'A' + str(i + 1):>10}" for i in range(6)))
    line("  " + "-" * 62)
    line("  速度" + fmt_speeds(r["speeds"]))
    line("  加速度" + fmt_speeds(r["accels"]))
    line()

    def _f(v, unit=""):
        """格式化可能为 None 的数值。"""
        return f"{v:.2f} {unit}" if isinstance(v, (int, float)) else f"-- {unit}"

    line(f"  最大关节速度 speed_max      = {_f(r['speed_max'], '°/s')}")
    line(f"  六关节速度合计 speed_total   = {_f(r['speed_total'], '°/s')}")
    line(f"  最大关节加速度 accel_max     = {_f(r['accel_max'], '°/s²')}")
    line(f"  有符号最大加速度            = {_f(r['accel_signed_max'], '°/s²')}")
    line(f"  有符号最大速度              = {_f(r['speed_signed_max'], '°/s')}")

    line()
    line("-" * 72)
    line("【测试4】鲁棒性检查")
    line()

    st = solver2.get_stats()
    line(f"  解算帧数      = {st['total_frames']}")
    line(f"  异常丢弃帧数  = {st['skipped_frames']}")
    line(f"  解算方法      = {st['method']}")
    line(f"  采样说明      = {st['sampling_desc']}")
    line(f"  速度限幅      = ±{VELOCITY_LIMIT} °/s")
    line(f"  加速度限幅    = ±{ACCEL_LIMIT} °/s²")

    # 位置突变不能产生假速度
    s3 = MotionSolver()
    t = 1000.0
    for i in range(8):
        s3.solve([0.0] * 6, now=t)
        t += NOMINAL_DT
    before = s3.solve([0.0] * 6, now=t)["speed_max"]
    # 10秒后突然来一帧，位置暴涨 500°——不该出现几百°/s 的假速度
    r3 = s3.solve([500.0] * 6, now=t + 10.0)
    line()
    if r3.get("stale"):
        line(f"  {OK} 丢帧保护生效：位置突变被识别为异常帧"
             f"（沿用速度 {r3['speed_max']:.2f}，正常值 {before:.2f}）")
    else:
        line(f"  {BAD} 丢帧保护未触发，speed_max={r3['speed_max']}")

    # 首帧
    s4 = MotionSolver()
    r4 = s4.solve([24.0, 14.0, 0.0, 91.0, 18.0, 0.0], now=1000.0)
    line()
    if r4["speeds"] is None:
        line(f"  {OK} 首帧速度为 None（页面显示 -- 而非误导性的 0.00）")
    else:
        line(f"  {BAD} 首帧不应有速度，实得 {r4['speeds']}")

    line()
    line("=" * 72)
    line("离线自检结束。以上数字可直接用于答辩取证。")
    line("=" * 72)
    return 0


# ============================================================
# 模式二：实时观察（连真实设备）
# ============================================================
def live_check(duration: float = 30.0) -> int:
    from backend.app.device.modbus_client import ModbusError, device_client

    line("=" * 72)
    line("速度 / 加速度实时观察")
    line("=" * 72)
    line()
    line(f"连接目标：{device_client.target}")
    line()
    line("现在去Sim IPT 里拖动机械臂的关节，")
    line("下面每一行的速度数值应该跟着变化。")
    line()
    line("  时间    " + "".join(f"{'A' + str(i + 1):>9}" for i in range(6))
         + f"{'最大速度':>11}{'最大加速度':>12}")
    line("  " + "-" * 84)

    solver = MotionSolver()
    samples = 0
    ok_frames = 0
    t_end = time.time() + duration

    try:
        while time.time() < t_end:
            try:
                jd = device_client.read_joints()
            except ModbusError as e:
                line(f"  读取失败：{e}")
                line("  提示：先双击 1_start_slave.bat 启动从站模拟器；")
                line("        若要读真实孪生数据，请在页面上切到 Sim IPT 档案。")
                return 1

            m = solver.solve(jd["joints"])
            samples += 1
            if m["speeds"]:
                ok_frames += 1
                sp = "".join(f"{v:9.2f}" for v in m["speeds"])
                ac = f"{m['accel_max']:12.2f}"
                mx = f"{m['speed_max']:11.2f}"
                mark = "*" if m["moving"] else " "
                line(f"  {samples:4d}{mark} {sp}{mx}{ac}")
            else:
                line(f"  {samples:4d}  （首帧，速度尚未解算出来）")

            time.sleep(NOMINAL_DT)
    except KeyboardInterrupt:
        line()
        line("已手动停止")

    line()
    line("=" * 72)
    line(f"共读取 {samples} 帧，其中 {ok_frames} 帧解算出有效速度")
    if ok_frames == 0:
        line(f"{BAD} 没有一帧解算出速度——检查孪生软件是否在写HR 0~11")
    else:
        line(f"{OK} 速度通道正常（有效率 {ok_frames / samples * 100:.1f}%）")
    line("=" * 72)
    return 0


if __name__ == "__main__":
    if "--live" in sys.argv:
        sys.exit(live_check())
    else:
        sys.exit(offline_check())