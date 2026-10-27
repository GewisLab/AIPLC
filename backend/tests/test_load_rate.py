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

# 【这里的 5.0 只是公式自测用的样本额定值，与告警口径无关】
# 本节测的是**换算函数本身**的边界行为，
# 额定值取多少都能测——只要不同电流得到不同结果即可。
# 告警链路用的额定口径是 THRESHOLDS["current_rated"]（22.5A），
# 见第三部分。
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

from backend.app.services.diagnostics import CRITICAL, diagnostics, THRESHOLDS

RATED = THRESHOLDS["current_rated"]
print(f"    额定电流基准 current_rated = {RATED}A")

# 过载诊断有去抖窗口（THRESHOLDS["overload_frames"] = 20 帧 ≈ 2 秒），
# 单帧不报警是**正确行为**——机器人启动瞬间的冲击电流很正常，
# 只看瞬时值必然误报。所以这里必须连喂 20 帧以上，
# 让去抖窗口填满，告警才会真正触发。
#
# 【2026-10-22 修正 —— 这个测试原来的写法锁不住回归】
#   原断言只检查「文案里有没有 100%」，
#   而老恒等式实现下注入 12A / 22A 的文案**都是**「负载率达额定 100%」，
#   断言照样通过 —— 也就是说这个测试在老实现下也绿，
#   完全锁不住 diagnostics.py 那个 hunk 的回归。
#
#   现在的断言是**文案层面**的：
#   不同电流 → 不同负载率 → 不同文案。
#   老恒等式下三个场景文案全同，这条必然失败。
OVERLOAD_FRAMES = 25      # 略多于去抖窗口 20 帧


def _overload_detail(cur_a, rated_a=RATED):
    """
    走**真实注入路径**拿到过载规则的告警文案。

    【2026-10-22 修正 —— 这条路径的选择很关键】
    之前这个 helper 直接调 estimate_load_rate 构造 frame 再喂规则，
    结果**绕过了被修的那段代码**（diagnostics.on_sample 里的注入分支）——
    于是把注入路径回退成老恒等式，测试照样 27/27 全绿，
    完全锁不住回归。review 说的正是这个问题。

    现在走完整链路：
        inject → on_sample（内部构造注入 frame、算负载率）
               → 从返回的 diagnostics[] 里取 MOTOR_OVERLOAD 那条结论
    这样注入路径的任何回退都会让断言失败。

    【为什么从 diagnostics[] 取而不是从 alarms[] 取】
    电流超过 22.5A（急停阈值）时，**碰撞检测规则会抢先升级到紧急级**，
    把过载告警挤出活动告警列表 —— 从 alarms[] 取会拿到「无」，
    看起来像失败其实是被别的规则干扰了。
    diagnostics[] 存的是每条规则**本帧的结论**，不互相挤掉。
    """
    diagnostics.inject_fault("recover")
    diagnostics.clear_history()
    diagnostics._injected = {
        "temp": 40.0, "volt": 220.0, "cur": cur_a,
        "rated": rated_a, "connected": True,
    }
    detail = ""
    for _ in range(OVERLOAD_FRAMES):
        r = diagnostics.on_sample({}, connected=True)
        for d in r.get("diagnostics", []):
            if d.get("code") == "MOTOR_OVERLOAD":
                msg = str(d.get("detail") or "")
                if msg:
                    detail = msg
    return detail


# ---------- 3.1 不同电流 → 不同负载率 → 不同文案（核心回归锁）----------
#
# 三个电流都落在 WARNING 分支（10A ~ 22.5A 急停阈值之间），
# 这样既不会命中「负载率达额定 100%，已满载」的早退分支，
# 也能验证 WARNING 分支确实带上了负载率。
# 电流间隔 4A 也在碰撞检测的突升阈值内（3A），故取 12/16/20A 间隔 4A。
details = {}
for cur in (12.0, 16.0, 20.0):
    details[cur] = _overload_detail(cur)

for cur, d in details.items():
    check(f"{cur:.0f}A 场景产生了过载告警文案",
          bool(d), d[:76] or "无")

# ★ 核心断言：三个场景的文案互不相同
#   老恒等式实现下三个文案完全相同（都是「负载率达额定 100%」），
#   这条断言会失败 —— 这才是真正锁得住回归的断言。
distinct = len(set(details.values()))
check("不同电流 → 不同告警文案（老恒等式下会失败）",
      distinct == len(details),
      f"3 个场景得到 {distinct} 种不同文案")

# ★ 再进一步：文案里的负载率数字必须随电流递增
load_pcts = []
for cur, d in details.items():
    import re
    m = re.search(r"负载率\s*(\d+)%", d)
    load_pcts.append(int(m.group(1)) if m else None)
check("文案中的负载率随电流递增",
      all(x is not None for x in load_pcts)
      and load_pcts == sorted(load_pcts)
      and len(set(load_pcts)) == len(load_pcts),
      f"负载率取值 {load_pcts}")

# ★ 并且必须与按额定值算出来的结果一致（不是随便编的数字）
expect = [round(estimate_load_rate(c, RATED)) for c in (12.0, 16.0, 20.0)]
check("文案负载率与按额定值推算的结果一致",
      load_pcts == expect,
      f"文案 {load_pcts}  推算 {expect}")

diagnostics.inject_fault("recover")

# ---------- 3.2 超过急停阈值时仍是满载（100%）----------
# 22.5A = current_crit_high(15) × overload_trip_ratio(1.5) = 急停阈值，
# 此时负载率恰好 100%，文案走「已达额定 100%，已满载」的分支。
d_full = _overload_detail(22.5)
check("急停阈值处负载率为 100%（满载）",
      "100%" in d_full or "满载" in d_full,
      d_full[:76] or "无")

diagnostics.inject_fault("recover")

# ---------- 3.3 额定口径统一（review 指出的「两套额定」）----------
# 文案里的「额定」现在只指 current_rated；
# 10A/15A 是「警告线」「紧急线」，不再被称作额定值。
d_mid = _overload_detail(16.0)
check("文案中的「额定」指向 current_rated",
      f"额定 {RATED}A" in d_mid,
      d_mid[:76] or "无")
check("阈值不再被称作「额定值」（消除两套口径）",
      "额定值 10.0A" not in d_mid and "额定值 15.0A" not in d_mid,
      "10A/15A 现在叫「警告线」「紧急线」")

diagnostics.inject_fault("recover")

# ---------- 3.4 温度/电压类故障的负载率也是真值 ----------
# 这类故障不进过载文案，但报警快照里的 load_rate 应该是真实推算值，
# 而不是老恒等式下的 100%。
#
# 【2026-10-27 修正 —— 原来的断言是「自比自」的恒真式】
#   原写法：
#       expected_warm = estimate_load_rate(2.0, RATED)
#       check(..., abs(expected_warm - estimate_load_rate(2.0, RATED)) < 1e-9, ...)
#   两边算的是**同一个表达式**，差值恒为 0 —— 断言必然通过，
#   与被测代码（注入路径是否真的算对了负载率）毫无关系。
#   这正是 review 指出的「warm 场景负载率断言自比自」。
#
# 现在的断言拿**系统实际产出的值**（从 on_sample 的返回值里取）
# 与独立算出的期望值比 —— 注入路径回退成老恒等式时，
# 实际值会是 100%，与期望值不符，断言立刻失败。
diagnostics.inject_fault("recover")
diagnostics.inject_fault("warm")
for _ in range(3):
    r_warm = diagnostics.on_sample({}, connected=True)
expected_warm = estimate_load_rate(2.0, RATED)

# 从报警快照里取出**系统实际算出来的**负载率。
# 快照结构：alarms[].sensors.load_rate
_alarms = r_warm.get("alarms") or []
_actual_warm = None
for _a in _alarms:
    _s = (_a.get("sensors") or {}).get("load_rate")
    if _s is not None:
        _actual_warm = _s
        break

check("warm 场景的负载率能从报警快照里读出来",
      _actual_warm is not None,
      f"快照里读到 {_actual_warm}")
check("warm 场景的负载率与按额定值推算的结果一致（不再自比自）",
      _actual_warm is not None
      and abs(float(_actual_warm) - expected_warm) < 1e-6,
      f"实际 {_actual_warm} vs 期望 {expected_warm:.2f}")
check("warm 场景的负载率不再是恒 100%（老实现下是 100%）",
      expected_warm < 100.0,
      f"{expected_warm:.2f}%")

diagnostics.inject_fault("recover")

# ---------- 3.5 公式层面的区分度（不依赖设备）----------
# 文案层断言的补充：直接验证换算函数在告警区间内有区分度。
# 用 current_rated（22.5A）时，告警区间 10~22A 的负载率是
# 15%/28%/49%/69%/97% —— 五个不同取值。
band = [estimate_load_rate(c, RATED) for c in (10.0, 12.0, 16.0, 20.0, 22.0)]
check("告警区间（10~22A）内负载率有 5 个不同取值",
      len(set(round(v, 1) for v in band)) == 5,
      f"{[f'{v:.0f}%' for v in band]}")

# 老恒等式在这个区间里全是 100% —— 这正是 review 指出的问题
old_band = []
for c in (10.0, 12.0, 16.0, 20.0, 22.0):
    idle = c * 0.5
    old_band.append(max(0.0, min(100.0, (c - idle) / idle * 100.0)))
check("对照：老恒等式在同区间只有 1 个取值（这正是被修掉的问题）",
      len(set(old_band)) == 1,
      f"{[f'{v:.0f}%' for v in old_band]}")

# ============================================================
# 四、2026-10-27 评审意见的修复验证
# ============================================================
print()
print("=" * 62)
print("四、评审意见修复验证（2026-10-27）")
print("=" * 62)

# ---------- 4.1 「1.5 倍」文案与实际触发值不再矛盾 ----------
# 评审：文案写「已达额定值 22.5A 的 1.5 倍」（= 33.75A），
# 但实际触发门槛是 crit_high(15A) × 1.5 = 22.5A ——
# 评委按一下计算器就会发现差了 11.25A。
# 修法：文案直接说实际触发值。
TRIP_A = THRESHOLDS["current_crit_high"] * THRESHOLDS["overload_trip_ratio"]
_d_trip = _overload_detail(26.0)
check("CRITICAL 文案直接给出实际触发阈值（不再说「额定 × 1.5 倍」）",
      "紧急停机阈值" in _d_trip and "的 1.5 倍" not in _d_trip,
      _d_trip[:80] or "无")
check("文案里的触发阈值数字等于实际触发值",
      f"{TRIP_A:.1f}A" in _d_trip,
      f"实际触发 {TRIP_A:.1f}A，文案 {_d_trip[:60]}")

# ---------- 4.2 overload 注入预设能触发自动停机 ----------
# 评审：overload 预设原来 cur=22A < 触发线 22.5A，
# 只判到 WARNING，而它的演示意图是「电机过载 → 自动停机」。
diagnostics.inject_fault("recover")
diagnostics.inject_fault("overload")
_ov_sev = None
for _ in range(30):
    _r = diagnostics.on_sample({}, connected=True)
    _found = [d for d in _r["diagnostics"] if d["code"] == "MOTOR_OVERLOAD"]
    if _found:
        _ov_sev = _found[0]["severity"]
diagnostics.inject_fault("recover")
check("overload 注入预设能触发紧急级（CRITICAL 才会自动停机）",
      _ov_sev == CRITICAL,
      f"级别={_ov_sev}")

# ---------- 4.3 真实采集路径不说「额定 22.5A」 ----------
# 评审：真实路径的负载率是**从站**按各设备自己的 rated_curr
# （5.0 / 7.5 / 3.2A）算的，平台这边并不知道那个值。
# 文案若说「额定 22.5A」，就与从站数据互相矛盾 ——
# 同样 cur=5A，从站算 100%，平台按 22.5A 算 0%。
# 修法：真实路径的文案不带「额定」字样。
#
# 【必须走真实的 on_sample 路径】
# 第一版这里直接调 `rule.detect(frame, {"rated_basis": None})` ——
# 那等于**自己把 rated_basis 写死成 None 再去验它**，
# 绕过了 on_sample 里「真实路径 ⇒ rated_basis=None」的赋值逻辑。
# 反向验证时把 on_sample 里的赋值改回「总是说额定」，
# 这个用例照样 PASS —— 它没在测被测代码。
#
# 现在改为：**不注入故障**，走真实的采集路径
# （diagnostics.on_sample(frame) 里没有 _injected ⇒ 走真实分支）。
# 负载率由 frame 直接给出（模拟从站读回的 HR 106~107）。
diagnostics.inject_fault("recover")
_real_frame = {
    "sensors": {"current_1": 12.0, "voltage_1": 220.0, "temp_1": 30.0},
    "load_rate": 65.0,          # 从站算好的值
}
_real_detail = ""
for _ in range(25):
    _r = diagnostics.on_sample(_real_frame, connected=True)
    _found = [d for d in _r["diagnostics"] if d["code"] == "MOTOR_OVERLOAD"]
    if _found:
        _real_detail = _found[0].get("detail") or ""
check("真实采集路径产出了过载文案（场景构造成功）",
      bool(_real_detail), _real_detail[:70] or "无")
check("真实路径的文案不说「额定 22.5A」（避免与从站口径矛盾）",
      "额定" not in _real_detail,
      _real_detail[:80] or "无")
check("真实路径的文案仍带负载率（定量信息没丢）",
      "负载率" in _real_detail,
      _real_detail[:80] or "无")

# 注入路径则**保留**「额定」字样（它确实知道基准是 22.5A）
_d_inj = _overload_detail(16.0)
check("注入路径仍说「额定」（它确实知道基准值）",
      f"额定 {RATED}A" in _d_inj,
      _d_inj[:70] or "无")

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
