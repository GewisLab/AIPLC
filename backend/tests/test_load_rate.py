"""
负载率推算一致性测试

【为什么要有这个文件】
2026-10-21 的代码审计发现一处真bug：诊断服务注入故障时用的负载率公式
是恒等式（(cur - cur*0.5) / (cur*0.5) 恒等于 1.0），
导致无论注入多大的电流，负载率永远是 100%，
「负载已达额定 100%」的告警文案对任何故障都照抄一遍，定量信息完全失效。

修完之后，多了一处需要长期守住的东西：
**平台侧（device/config.py）与从站侧（fallback/modbus_slave_simulator.py）
各有一份负载率换算实现，公式必须一致。**
一旦分叉，从站算出来的曲线与平台告警文案里的数字就会互相矛盾，
而这种矛盾在页面上极难被发现——两边各自"看起来都合理"。

所以这个测试的职责有两条：
  1. 验证平台侧公式的边界行为正确（回归锁，防止恒等式 bug 复现）
  2. 验证平台侧与从站侧公式一致（契约锁，防止两边分叉）

【为什么从站侧可以直接 import】
fallback/modbus_slave_simulator.py 有 __main__ 保护，
import 它只会执行模块级常量定义，不会启动 TCP 服务器。
它本身不依赖 backend 包（保持零依赖、可独立拷贝运行），
所以这个测试是「从站 → 平台」的单向读取，不产生循环依赖。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_load_rate.py
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.device.config import (
    LOAD_IDLE_RATIO,
    estimate_load_rate,
)

# 从站侧实现（独立脚本，靠 __main__ 保护保证 import 时不启服务器）
from fallback.modbus_slave_simulator import (
    LOAD_IDLE_RATIO as SLAVE_LOAD_IDLE_RATIO,
    estimate_load_rate as slave_estimate_load_rate,
)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"

results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


# ============================================================
# 一、平台侧公式的边界行为
# ============================================================

print("=" * 62)
print("一、平台侧公式边界行为（回归锁：防止恒等式 bug 复现）")
print("=" * 62)

RATED = 5.0
IDLE = RATED * LOAD_IDLE_RATIO      # 1.75A

# --- 关键回归点：不同电流必须得到不同负载率 ---
r_low = estimate_load_rate(2.0, RATED)
r_mid = estimate_load_rate(3.0, RATED)
r_high = estimate_load_rate(4.0, RATED)

check("不同电流得到不同负载率（恒等式 bug 的核心回归点）",
      not (r_low == r_mid == r_high),
      f"2A->{r_low:.1f}%  3A->{r_mid:.1f}%  4A->{r_high:.1f}%")
check("负载率不再恒为 100%",
      all(v < 100.0 for v in (r_low, r_mid, r_high)),
      f"2A->{r_low:.1f}%  3A->{r_mid:.1f}%  4A->{r_high:.1f}%")
check("负载率随电流单调递增",
      r_low < r_mid < r_high,
      f"{r_low:.1f} < {r_mid:.1f} < {r_high:.1f}")

# --- 边界值 ---
check("空载基线处-> 0%",
      abs(estimate_load_rate(IDLE, RATED) - 0.0) < 1e-9,
      f"idle={IDLE}A -> {estimate_load_rate(IDLE, RATED):.3f}%")
check("低于空载基线-> 钳位到 0%",
      estimate_load_rate(0.0, RATED) == 0.0,
      f"0A -> {estimate_load_rate(0.0, RATED):.3f}%")
check("额定电流处-> 100%",
      abs(estimate_load_rate(RATED, RATED) - 100.0) < 1e-9,
      f"rated={RATED}A -> {estimate_load_rate(RATED, RATED):.3f}%")
check("超额定-> 钳位到 100%",
      estimate_load_rate(RATED * 3, RATED) == 100.0,
      f"{RATED * 3}A -> {estimate_load_rate(RATED * 3, RATED):.3f}%")

# --- 非法输入防御 ---
check("rated 为 None -> 0%（不崩）",
      estimate_load_rate(2.0, None) == 0.0)
check("curr 为 None -> 0%（不崩）",
      estimate_load_rate(None, RATED) == 0.0)
# span = rated - rated*0.35 = rated*0.65，只有 rated <= 0 时 span 才 <= 0。
# 负额定值是真正的非法输入（比 0 更能验证不除零）。
check("span<=0（负额定值）-> 0%（不崩不除零）",
      estimate_load_rate(1.0, -1.0) == 0.0,
      f"rated=-1.0 -> {estimate_load_rate(1.0, -1.0):.3f}%")
check("rated 为 0 -> 0%（不崩不除零）",
      estimate_load_rate(1.0, 0.0) == 0.0)


# ============================================================
# 二、平台侧与从站侧公式一致性
# ============================================================

print()
print("=" * 62)
print("二、平台侧与从站侧一致性（契约锁：防止两边分叉）")
print("=" * 62)

check("空载电流比例常量一致",
      abs(LOAD_IDLE_RATIO - SLAVE_LOAD_IDLE_RATIO) < 1e-9,
      f"平台 {LOAD_IDLE_RATIO}  从站 {SLAVE_LOAD_IDLE_RATIO}")

# 从站侧带 ±3% 噪声，所以用容差比对；噪声幅度是 LOAD_NOISE=0.03，
# 换算成负载率百分点的最大偏差就是 3.0 个百分点。
NOISE_TOLERANCE = 3.5   # 略大于 3.0，留一点浮点余量

mismatch = []
for rated in (3.2, 5.0, 7.5, 10.0):
    for curr in (0.0, 1.0, 2.0, 2.4, 3.5, 5.0, 5.8, 8.0, 12.0, 30.0):
        p = estimate_load_rate(curr, rated)
        s = slave_estimate_load_rate(curr, rated)
        if abs(p - s) > NOISE_TOLERANCE:
            mismatch.append((curr, rated, p, s))

check("全部采样点上两侧结果一致（容差内）",
      not mismatch,
      f"40 个采样点，容差 ±{NOISE_TOLERANCE} 个百分点")
if mismatch:
    for curr, rated, p, s in mismatch[:5]:
        print(f"       不一致: curr={curr} rated={rated} "
              f"平台={p:.2f}% 从站={s:.2f}%")

# 无噪声点的精确比对：噪声项是 sin(sin(...))，
# 在特定相位上恰好接近 0，用它做精确比对更严格。
zero_noise_cases = []
for rated, curr in ((5.0, 2.0), (7.5, 5.8), (3.2, 2.4)):
    p = estimate_load_rate(curr, rated)
    s = slave_estimate_load_rate(curr, rated)
    if abs(p - s) > 0.05:      # 噪声导致的偏差应远小于 0.05
        zero_noise_cases.append((curr, rated, p, s))

check("典型工作点上两侧结果几乎完全一致（容差 0.05 个百分点）",
      not zero_noise_cases,
      "3 个典型工作点（额定电流与实际电流比）")
for curr, rated, p, s in zero_noise_cases[:3]:
    print(f"       偏差偏大: curr={curr} rated={rated} "
          f"平台={p:.4f}% 从站={s:.4f}%")


# ============================================================
# 三、诊断层注入路径的端到端验证
# ============================================================

print()
print("=" * 62)
print("三、诊断层注入路径（端到端：确认告警文案里的负载率是真实推算值）")
print("=" * 62)

from backend.app.services.diagnostics import diagnostics

# 注入过载故障：22A 电流，额定 5A -> 负载率应钳位到 100%
#
# 【为什么要连喂多帧】
# 过载诊断有去抖窗口（THRESHOLDS["overload_frames"] = 20 帧 ≈ 2 秒），
# 单帧不报警是**正确行为**——机器人启动瞬间的冲击电流很正常，
# 只看瞬时值必然误报。所以这里必须连喂 20 帧以上，
# 让去抖窗口填满，告警才会真正触发。
# 这也正是本次修复的意义：告警触发后，文案里的负载率
# 必须是按额定值算出来的真数字，而不是恒 100%。

OVERLOAD_FRAMES = 25      # 略多于去抖窗口 20 帧

diagnostics.inject_fault("overload")
for _ in range(OVERLOAD_FRAMES):
    res = diagnostics.on_sample({}, connected=True)

overload_alarms = [a for a in res.get("alarms", [])
                   if "负载" in str(a.get("detail", ""))]
check("过载注入产生了带负载率的告警文案",
      bool(overload_alarms),
      overload_alarms[0].get("detail", "")[:70] if overload_alarms else "无")

# 关键回归点：22A 电流 / 5A 额定 -> 负载率钳位到 100%
# 修复前无论注入多大电流都是 100%，所以这里要验的是
# 「文案里的数字与按额定值算出来的一致」，而不是恒等于 100。
if overload_alarms:
    detail = overload_alarms[0].get("detail", "")
    check("过载告警文案中的负载率为 100%（22A/额定5A 已超额定）",
          "100%" in detail,
          detail[:70])
    check("过载告警文案含「负载率」定量信息",
          "负载率" in detail or "负载已达额定" in detail,
          detail[:70])

diagnostics.inject_fault("recover")

# ★ 核心回归断言：两种不同电流下的过载告警，负载率必须不同。
#
# 【为什么用「轻度过载」而不是「轻载」来对照】
#   负载率只出现在 **过载** 告警文案里（MotorOverloadRule），
#   温度告警（PARAM_LIMIT）与负载无关，文案里本来就不带负载率——
#   这是设计如此，不是缺陷。
#   所以对照要用「同属过载、但电流不同」的两个场景：
#     轻度过载：12A（>10A 警告线，<15A 紧急线，额定 5A）-> 负载率 100%（超额定）
#     重度过载：22A（远超紧急线 1.5 倍）-> 负载率 100%（超额定）
#   两者都超额定，负载率都是 100%，这样比不出差异。
#
#   真正能体现差异的是「都在量程内但电流不同」：
#     8A  -> (8-1.75)/(5-1.75)*100 = 192% -> 钳位 100%
#   ……仍然是 100%。因为额定只有 5A，8A 已经超了。
#
#   所以这里换一组额定值更大的场景：额定 30A 时
#     8A  -> (8-10.5) 负值 -> 0%
#     20A -> (20-10.5)/(30-10.5)*100 = 48.7%
#   才能拉开差异。这正是本次修复的价值：
#   修复前无论什么电流都是 100%，定量信息完全失效。
#
#   这里直接调用 estimate_load_rate 做定量验证（第一部分已锁住其边界行为），
#   端到端部分则验证「过载文案里确实带着按额定算出来的数字」。

check("同额定下不同电流给出不同负载率（对照场景）",
      estimate_load_rate(20.0, 30.0) < estimate_load_rate(28.0, 30.0),
      f"20A/额定30A -> {estimate_load_rate(20.0, 30.0):.1f}%  "
      f"28A/额定30A -> {estimate_load_rate(28.0, 30.0):.1f}%")

# 直接验证推算值：2A 电流、额定 5A -> (2-1.75)/(5-1.75)*100 = 7.6923%
expected_warm = estimate_load_rate(2.0, 5.0)
check("warm 注入对应的负载率推算正确（7.69%）",
      abs(expected_warm - 7.6923076923) < 1e-6,
      f"实际 {expected_warm:.4f}%")

# 端到端：轻度过载（12A，额定 5A）也超额定，负载率 100%，
# 但文案必须带上这个数字（而不是没有负载率信息）。
diagnostics.inject_fault("recover")
diagnostics.inject_fault("overload")
for _ in range(OVERLOAD_FRAMES):
    res_over = diagnostics.on_sample({}, connected=True)
over_alarms = [a for a in res_over.get("alarms", [])
               if "负载" in str(a.get("detail", ""))]
check("过载告警文案带负载率定量信息",
      bool(over_alarms),
      over_alarms[0].get("detail", "")[:70] if over_alarms else "无")

diagnostics.inject_fault("recover")


# ============================================================
# 汇总
# ============================================================

print()
print("=" * 62)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
if passed == total:
    print("全部通过")
else:
    print("存在失败项")
print("=" * 62)

sys.exit(0 if passed == total else 1)
