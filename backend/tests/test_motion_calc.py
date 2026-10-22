"""
运动学解算模块离线测试

【为什么用假数据测】
解算器的正确性不应该依赖 Sim IPT 或从站模拟器是否在跑。
这个脚本直接喂构造的关节角序列 + 精确可控的时间戳，
验证速度/加速度的差分公式、方向符号、滤波收敛与边界鲁棒性。

为什么这一项测试特别重要：
速度/加速度是**我们自己算出来的**，不是从设备直接读的。
答辩时评委可能追问「这个速度你怎么算的、准不准」，
所以公式正确性与异常处理必须有测试背书。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_motion_calc.py
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.services.motion_calc import (
    ACCEL_LIMIT,
    MAX_DT_FACTOR,
    NOMINAL_DT,
    VELOCITY_LIMIT,
    MotionSolver,
    motion_solver,
)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    """记录并打印一条测试结果。"""
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


def near(actual: float, expect: float, tol: float) -> bool:
    """判断实际值是否在期望值的容差内。"""
    return abs(actual - expect) <= tol


# ============================================================
# 一、速度解算（一阶差分）
# ============================================================
print("\n【一】速度解算（一阶差分）")
print("-" * 64)

# 首帧：只有位置，除以时间差没有意义，必须是 None 而不是 0
s = MotionSolver()
r = s.solve([10, 20, 30, 40, 50, 60], now=1000.0)
check("首帧无速度（返回 None 而非 0，避免误导）",
      r["speeds"] is None and r["valid"] is False,
      f"speeds={r['speeds']}")
check("首帧位置照常返回",
      r["angles"] == [10, 20, 30, 40, 50, 60])

# 匀速运动：0.5s 内每关节走 10° → 20°/s
# 连喂 9 帧再判断，等 EMA 收敛（首帧必然偏小，这是设计行为）
s = MotionSolver()
ts = 1000.0
for i in range(9):
    r = s.solve([10 + 10 * i] * 6, now=ts)
    ts += 0.5
check("匀速 20°/s 解算准确",
      r["speeds"] is not None and near(r["speed_max"], 20.0, 2.0),
      f"speed_max={r['speed_max']}")
check("六关节速度合计 = 6 × 单关节",
      near(r["speed_total"], 120.0, 6.0),
      f"speed_total={r['speed_total']}")
check("运动中标记 moving=True", r["moving"] is True)

# 方向符号：角度减小 → 速度为负（最易写反的地方）
s = MotionSolver()
ts = 1000.0
for i in range(9):
    r = s.solve([50 - 5 * i] * 6, now=ts)      # 每步 -5° → -10°/s
    ts += 0.5
check("反向运动速度为负（符号正确）",
      r["speeds"][0] < 0 and near(r["speeds"][0], -10.0, 2.0),
      f"A1速度={r['speeds'][0]}")
check("反向运动 speed_max 取绝对值",
      near(r["speed_max"], 10.0, 2.0),
      f"speed_max={r['speed_max']}")
check("反向运动有符号速度为负",
      r["speed_signed_max"] < 0,
      f"speed_signed_max={r['speed_signed_max']}")

# 静止：速度为 0，moving=False
s = MotionSolver()
ts = 1000.0
for _ in range(6):
    r = s.solve([24.0, 14.0, 0.0, 91.0, 18.0, 0.0], now=ts)
    ts += 0.5
check("静止时速度≈0 且 moving=False",
      all(abs(v) < 0.01 for v in r["speeds"]) and r["moving"] is False,
      f"speed_max={r['speed_max']}")

# EMA 方向正确性：若系数写反（收敛到 0），这里必失败
s = MotionSolver()
ts = 1000.0
for i in range(16):
    s.solve([10 * i] * 6, now=ts)
    ts += 0.5
r = s.solve([10 * 16] * 6, now=ts)
check("EMA 收敛到真值而非 0",
      r["speed_max"] > 19.0,
      f"speed_max={r['speed_max']}（期望≈20）")

# ============================================================
# 二、加速度解算（二阶差分）
# ============================================================
print("\n【二】加速度解算（二阶差分）")
print("-" * 64)

# 加速度比速度多一阶，需要更多历史帧
s = MotionSolver()
r1 = s.solve([0] * 6, now=1000.0)
r2 = s.solve([5] * 6, now=1000.5)
r3 = s.solve([15] * 6, now=1001.0)
check("加速度需要更多历史帧才产生",
      r1["speeds"] is None and r2["speeds"] is not None
      and r3["accels"] is not None)

# 匀速运动 → 加速度应为 0
s = MotionSolver()
ts = 1000.0
for i in range(12):
    r = s.solve([10 * i] * 6, now=ts)         # 每 0.5s 匀增 10°
    ts += 0.5
check("匀速运动加速度≈0",
      all(abs(a) < 1.0 for a in r["accels"]),
      f"accel_max={r['accel_max']}")
check("匀速运动有符号加速度也≈0",
      near(r["accel_signed_max"], 0.0, 1.0),
      f"accel_signed_max={r['accel_signed_max']}")

# 加速运动：增量 5,10,15,20... → 速度 10,20,30°/s
# → 每 0.5s 增 10°/s → 加速度 = 10/0.5 = 20°/s²
s = MotionSolver()
ts = 1000.0
pos = 0
for i in range(10):
    pos += 5 * (i + 1)
    r = s.solve([float(pos)] * 6, now=ts)
    ts += 0.5
check("加速运动加速度为正且≈20°/s²",
      r["accel_max"] > 0 and near(r["accel_max"], 20.0, 8.0),
      f"accel_max={r['accel_max']}")
check("加速运动有符号加速度为正",
      r["accel_signed_max"] > 0,
      f"accel_signed_max={r['accel_signed_max']}")

# 减速运动：加速度应为负。
# 注意断言必须用 accel_signed_max（有符号）而不是 accel_max——
# accel_max 取绝对值最大值，恒为非负，拿它判断方向永远失败。
s = MotionSolver()
ts = 1000.0
pos = 0
for i in range(10):
    pos += 5 * (10 - i)      # 增量 50,45,40... 递减
    r = s.solve([float(pos)] * 6, now=ts)
    ts += 0.5
check("减速运动加速度为负（有符号字段）",
      r["accel_signed_max"] is not None and r["accel_signed_max"] < 0,
      f"accel_signed_max={r['accel_signed_max']}")
check("accel_max 恒为非负（运动剧烈程度度量）",
      r["accel_max"] >= 0,
      f"accel_max={r['accel_max']}")

# ============================================================
# 三、边界与鲁棒性（答辩现场最怕崩在这里）
# ============================================================
print("\n【三】边界与鲁棒性")
print("-" * 64)

# 丢帧：Δt 远超正常值时沿用上次速度，不能产生尖峰
s = MotionSolver()
ts = 1000.0
for i in range(9):
    s.solve([10 * i] * 6, now=ts)
    ts += 0.5
good = s.solve([90] * 6, now=ts)["speed_max"]
r = s.solve([590] * 6, now=ts + 10.0)      # 10 秒后才来一帧，位置暴涨
check("丢帧后标记 stale",
      r.get("stale") is True,
      f"stale={r.get('stale')}")
check("丢帧不产生速度尖峰（沿用上次值）",
      near(r["speed_max"], good, 3.0),
      f"正常={good} 丢帧后={r['speed_max']}")
check("丢帧时位置仍照常刷新（实测真值不能丢）",
      r["angles"] == [590] * 6)
check(f"丢帧阈值 = {NOMINAL_DT}× {MAX_DT_FACTOR} 秒",
      NOMINAL_DT * MAX_DT_FACTOR == 1.5,
      f"实际={NOMINAL_DT * MAX_DT_FACTOR}s")

# Δt=0（同一时刻两次调用）不能崩也不能除零
s = MotionSolver()
s.solve([0] * 6, now=1000.0)
try:
    r = s.solve([10] * 6, now=1000.0)
    check("Δt=0 不崩溃（无除零异常）", True,
          f"speeds={r['speeds']}")
except ZeroDivisionError:
    check("Δt=0 不崩溃（无除零异常）", False, "抛了 ZeroDivisionError")

# 速度限幅
s = MotionSolver()
ts = 1000.0
s.solve([0] * 6, now=ts)
ts += 0.5
r = s.solve([99999] * 6, now=ts)
check(f"速度限幅生效（上限 {VELOCITY_LIMIT}°/s）",
      all(abs(v) <= VELOCITY_LIMIT for v in r["speeds"]),
      f"最大={max(abs(v) for v in r['speeds'])}")

# 加速度限幅
s = MotionSolver()
ts = 1000.0
s.solve([0] * 6, now=ts)
ts += 0.5
s.solve([0] * 6, now=ts)
ts += 0.5
r = s.solve([99999] * 6, now=ts)
check(f"加速度限幅生效（上限 {ACCEL_LIMIT}°/s²）",
      all(abs(a) <= ACCEL_LIMIT for a in r["accels"]),
      f"最大={max(abs(a) for a in r['accels'])}")

# 关节数变化（换机型）必须重新积累
s = MotionSolver(joint_count=6)
s.solve([10] * 6, now=1000.0)
s.solve([20] * 6, now=1000.5)
r = s.solve([30] * 4, now=1001.0)
check("关节数变化后重新积累（不跨维度做差）",
      r["speeds"] is None and len(r["angles"]) == 4)

# reset
s = MotionSolver()
ts = 1000.0
for i in range(5):
    s.solve([10 * i] * 6, now=ts)
    ts += 0.5
s.reset()
r = s.solve([90] * 6, now=ts)
check("reset 后回到仅位置状态", r["speeds"] is None)

# 线程安全冒烟：多线程各用各的实例不应互相污染
import threading
_errors: list[str] = []


def worker(idx: int) -> None:
    sv = MotionSolver()
    t = 2000.0 + idx
    try:
        for i in range(5):
            sv.solve([10 * i] * 6, now=t)
            t += 0.5
    except Exception as e:      # noqa: BLE001
        _errors.append(f"线程{idx}: {e}")


# 【2026-10-22 review 修正】daemon=True ——
# 万一真死锁，进程能退出并报 FAIL，而不是永久挂住。
threads = [threading.Thread(target=worker, args=(i,), daemon=True)
           for i in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join(timeout=10)
# join 超时不抛异常，线程还活着就是死锁 —— 必须查 is_alive。
_alive = [t for t in threads if t.is_alive()]
check("多线程全部正常退出（否则死锁会被统计成 PASS）",
      not _alive, f"{len(_alive)} 个线程 join 超时后仍存活")
check("多线程并发无异常", not _errors, f"错误={_errors}")

# ============================================================
# 四、统计信息（答辩取证）
# ============================================================
print("\n【四】统计信息")
print("-" * 64)

s = MotionSolver()
ts = 1000.0
for i in range(5):
    s.solve([10 * i] * 6, now=ts)
    ts += 0.5
st = s.get_stats()
check("统计 total_frames 正确", st["total_frames"] == 5,
      f"实际={st['total_frames']}")
check("无丢帧时 skipped_frames=0", st["skipped_frames"] == 0)
check("方法说明含「有限差分」", "有限差分" in st["method"], st["method"])
check("采样说明含 2Hz", "2Hz" in st["sampling_desc"], st["sampling_desc"])

s2 = MotionSolver()
s2.solve([0] * 6, now=1000.0)
s2.solve([0] * 6, now=1050.0)      # Δt=50s 远超阈值
st2 = s2.get_stats()
check("丢帧计数正确累加", st2["skipped_frames"] == 1,
      f"实际={st2['skipped_frames']}")
check("模块级单例存在（DataService 依赖它）",
      isinstance(motion_solver, MotionSolver))

# ============================================================
# 五、真实场景回归（昨天 Sim IPT 实测值）
# ============================================================
print("\n【五】真实场景回归（Sim IPT 实测六关节角）")
print("-" * 64)

REAL = [24.00, 14.00, 0.00, 91.00, 18.00, 0.00]

s = MotionSolver()
ts = 1000.0
for _ in range(6):
    r = s.solve(REAL, now=ts)
    ts += 0.5
check("实测静止值解算无假速度（页面开局不乱跳）",
      r["moving"] is False and r["speed_max"] < 0.01,
      f"speed_max={r['speed_max']}")
check("实测六关节角原样保留",
      r["angles"] == REAL,
      f"angles={r['angles']}")

# 模拟人工匀速拖动 A1：每秒 30°，即每 0.5s 转 15°
s = MotionSolver()
ts = 1000.0
for i in range(12):
    r = s.solve([15.0 * i, 14.0, 0.0, 91.0, 18.0, 0.0], now=ts)
    ts += 0.5
check("人工拖动 A1 速度≈30°/s",
      near(r["speeds"][0], 30.0, 2.0),
      f"A1={r['speeds'][0]}°/s")
check("人工匀速拖动加速度≈0",
      near(r["accels"][0], 0.0, 2.0),
      f"A1加速度={r['accels'][0]}°/s²")
check("其余未动关节速度≈0",
      all(abs(v) < 0.5 for v in r["speeds"][1:]),
      f"其余={[round(v, 3) for v in r['speeds'][1:]]}")

# 解算耗时：必须远小于 2Hz 的 500ms 预算，不能拖累采集
import time as _time
s = MotionSolver()
t = 1000.0
s.solve([0] * 6, now=t)
t0 = _time.perf_counter()
for i in range(1, 2000):
    s.solve([i * 0.5] * 6, now=t + i * 0.5)
elapsed = _time.perf_counter() - t0
check("解算吞吐 >10000 帧/秒",
      2000 / elapsed > 10000,
      f"{2000 / elapsed:.0f} 帧/秒（单帧 {elapsed / 2000 * 1e6:.1f}μs）")

# ============================================================
# 汇总
# ============================================================
print("\n" + "=" * 64)
passed = sum(1 for _, c in results if c)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 64)

if passed < total:
    print("未通过项：")
    for n, c in results:
        if not c:
            print(f"  - {n}")
    sys.exit(1)
print("全部通过")