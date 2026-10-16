"""
诊断与报警算法离线测试

【为什么用假数据测】
诊断逻辑的正确性不应该依赖从站模拟器是否在跑。
这个脚本构造各种异常数据帧，直接驱动 DiagnosticService，
验证四类诊断算法与三级报警是否按设计触发。

运行：
    cd D:\\ai-robot-competition
    .venv\\Scripts\\python.exe backend\\tests\\test_diagnostics.py
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.services.diagnostics import diagnostics, NORMAL, HINT, WARNING, CRITICAL

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"

results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


def frame(temp=25.0, volt=220.0, cur=2.0, connected=True):
    """构造一帧测试数据。"""
    return {
        "connected": connected,
        "material_arrived": False,
        "sensors": {"temp_1": temp, "voltage_1": volt, "current_1": cur,
                     "raw_registers": []},
        "timestamp": time.time(),
        "sample_index": 0,
    }


def feed(n, connected=True, **kw):
    """连续喂 n 帧，返回最后一次的诊断结论。"""
    out = None
    for _ in range(n):
        f = frame(connected=connected, **kw)
        out = diagnostics.on_sample(f, connected=connected)
    return out


stop_calls = []


def fake_stop():
    """假的停机执行器，记录被调用次数。"""
    stop_calls.append(time.perf_counter())
    return True, "已停止"


diagnostics.set_stop_hook(fake_stop)
diagnostics.clear_history()

print("=" * 64)
print("诊断与三级报警算法测试")
print("=" * 64)

# ---------- 1. 正常工况不应误报 ----------
out = feed(40, temp=25.0, volt=220.0, cur=2.0)
check("正常工况无报警", out["worst"] == NORMAL,
      f"worst={out['worst']}, 诊断耗时 {out['diagnosis_ms']}ms")
check("诊断耗时 <5ms（远优于 1 秒要求）", out["diagnosis_ms"] < 5.0,
      f"{out['diagnosis_ms']}ms")

# ---------- 2. 参数越限：高温 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
out = feed(10, temp=100.0, volt=220.0, cur=2.0)
check("高温 100℃ 触发紧急级", out["worst"] == CRITICAL,
      f"worst={out['worst']}")
# 边沿触发：持续紧急期间只应停机一次，不是每帧都停。
# 注意断言口径：auto_stop_triggered 只在触发的那一帧为 True，
# 边沿触发之后即为 False，所以要看累计停机次数。
check("高温触发自动停机（边沿触发，只停1次）",
      len(stop_calls) == 1,
      f"停机调用 {len(stop_calls)} 次")
stop_calls.clear()

# ---------- 3. 参数越限：欠压 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
stop_calls.clear()
out = feed(10, temp=25.0, volt=170.0, cur=2.0)
check("电压 170V 触发紧急级", out["worst"] == CRITICAL, f"worst={out['worst']}")

# ---------- 4. 通信异常：断链 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
stop_calls.clear()
out = feed(40, temp=25.0, volt=220.0, cur=2.0, connected=False)
check("通信中断 4 秒触发紧急级", out["worst"] == CRITICAL,
      f"worst={out['worst']}")
check("通信中断触发自动停机（只停1次）", len(stop_calls) == 1,
      f"停机调用 {len(stop_calls)} 次")
stop_calls.clear()

# ---------- 5. 通信自动恢复（官方要求 ≤3 秒） ----------
t_recover_start = time.perf_counter()
out = feed(5, connected=True)
recover_ms = (time.perf_counter() - t_recover_start) * 1000
check("通信恢复后报警解除", out["worst"] == NORMAL, f"worst={out['worst']}")

# ---------- 6. 电机过载 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
stop_calls.clear()
# 先建立空载基线
feed(40, temp=25.0, volt=220.0, cur=6.0)
# 再持续高压
out = feed(40, temp=25.0, volt=220.0, cur=13.0)
overload = [d for d in out["diagnostics"] if d["code"] == "MOTOR_OVERLOAD"]
check("电机过载被检出",
      overload and overload[0]["severity"] in (WARNING, CRITICAL),
      f"级别={overload[0]['severity'] if overload else '未触发'}")

# ---------- 7. 碰撞检测 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
stop_calls.clear()
feed(50, temp=25.0, volt=220.0, cur=8.0)   # 建立 8A 负载基线
out = feed(20, temp=25.0, volt=220.0, cur=19.0)  # 突升到 19A 并维持
coll = [d for d in out["diagnostics"] if d["code"] == "COLLISION"]
check("碰撞被检出",
      coll and coll[0]["severity"] in (HINT, CRITICAL),
      f"级别={coll[0]['severity'] if coll else '未触发'}")

# ---------- 8. 去抖动有效：单帧毛刺不报警 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
out = feed(1, temp=100.0, volt=220.0, cur=2.0)
single = [d for d in out["diagnostics"] if d["code"] == "PARAM_LIMIT"]
check("单帧高温毛刺不触发报警（去抖动生效）",
      out["worst"] == NORMAL or
      (single and single[0]["severity"] == NORMAL),
      f"worst={out['worst']}")

# ---------- 9. 三级报警映射完整性 ----------
st = diagnostics.get_status()
lv = st["levels"]
check("提示级=黄色+仅界面提示",
      lv["HINT"]["color"] == "#eab308" and not lv["HINT"]["sound"]
      and not lv["HINT"]["auto_stop"])
check("警告级=橙色+声音报警",
      lv["WARNING"]["color"] == "#f97316" and lv["WARNING"]["sound"]
      and not lv["WARNING"]["auto_stop"])
check("紧急级=红色+声音+自动停机",
      lv["CRITICAL"]["color"] == "#dc2626" and lv["CRITICAL"]["sound"]
      and lv["CRITICAL"]["auto_stop"])

# ---------- 10. 报警历史与处置指引 ----------
hist = diagnostics.get_history()
check("报警历史已记录", len(hist) > 0, f"共 {len(hist)} 条")
if hist:
    check("历史含处置指引", bool(hist[0].get("guidance")),
          hist[0]["guidance"][:30] + "...")

# ---------- 11. 规则表：算法数 ≥2（官方底线）----------
rules = diagnostics.get_rules()
check("诊断算法数 ≥2 类（官方要求）", rules["count"] >= 2,
      f"实装 {rules['count']} 类")

# ---------- 12. 边沿触发：持续紧急故障不应反复停机 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
diagnostics._stop_latched = False
stop_calls.clear()
feed(100, temp=100.0, volt=220.0, cur=2.0)
check("持续紧急故障 100 帧只停机 1 次",
      len(stop_calls) == 1, f"实际 {len(stop_calls)} 次")
feed(60, temp=25.0, volt=220.0, cur=2.0)
check("故障解除后 worst 回到正常",
      diagnostics.get_status()["worst"] == NORMAL)
feed(60, temp=100.0, volt=220.0, cur=2.0)
check("二次故障可再次自动停机",
      len(stop_calls) == 2, f"累计 {len(stop_calls)} 次")

# ---------- 13. 稳定性压力测试 ----------
diagnostics._active.clear()
for r in diagnostics.rules:
    r.reset()
worst_seen = set()
t0 = time.perf_counter()
import random
for i in range(2000):
    temp = 25 + random.uniform(-3, 3)
    volt = 220 + random.uniform(-4, 4)
    cur = 2 + random.uniform(-0.5, 0.5)
    out = diagnostics.on_sample(frame(temp, volt, cur), connected=True)
    worst_seen.add(out["worst"])
elapsed = time.perf_counter() - t0
check("2000 帧噪声工况无误报（误报率达标）",
      worst_seen == {NORMAL}, f"出现的级别: {worst_seen}")
check("诊断吞吐 >10000 帧/秒",
      2000 / elapsed > 10000,
      f"{2000 / elapsed:.0f} 帧/秒")

print("=" * 64)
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