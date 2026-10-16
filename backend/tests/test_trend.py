"""
趋势分析测试
============

覆盖官方 2.2.4 之2②「支持历史数据的趋势分析与导出功能」
（CSV 导出由 storage.py 提供，这里测趋势分析这一半）

核心原则：
  1. **算法准确**——构造已知趋势，验证算出的斜率/预测值对不对
  2. **不误报**——平稳信号、噪声信号、停机信号都不能报趋势预警
  3. **能预警**——真的在恶化时要报出来

运行：.venv/Scripts/python.exe backend/tests/test_trend.py
"""

import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.services.trend_analyzer import (  # noqa: E402
    TREND_THRESHOLDS,
    TrendAnalyzer,
    analyze_all,
    describe_methods,
    extract_series,
    linear_regression,
    moving_average,
    moving_slope,
)

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def make_points(ys, interval=60, field="temp"):
    """
    把一串数值包装成数据点列表。

    field 默认 temp；测电流/电压时要显式传，
    否则 analyze 会因为取不到数据返回 ok=False——
    这本身也是「字段缺失必须报错」的正确行为。
    """
    now = time.time()
    n = len(ys)
    return [
        {"ts": now - (n - 1 - i) * interval, field: v}
        for i, v in enumerate(ys)
    ]


# ============================================================
# 1. 线性回归：算法准确
# ============================================================
print("\n=== 1. 线性回归算法准确性 ===")

# 完美线性：y = 2x + 10
ys = [2.0 * i + 10 for i in range(50)]
reg = linear_regression(ys)
check("线性 y=2x+10 斜率=2.0", abs(reg["slope"] - 2.0) < 1e-6,
      f"得到 {reg['slope']}")
check("  截距=10.0", abs(reg["intercept"] - 10.0) < 1e-6,
      f"得到 {reg['intercept']}")
check("  R²=1.0（完美拟合）", abs(reg["r2"] - 1.0) < 1e-9,
      f"得到 {reg['r2']}")

# 下降线性：y = -0.5x + 100
ys = [-0.5 * i + 100 for i in range(50)]
reg = linear_regression(ys)
check("下降趋势斜率为负", reg["slope"] < 0, f"得到 {reg['slope']}")
check("  斜率≈-0.5", abs(reg["slope"] + 0.5) < 1e-6)

# 全常数
reg = linear_regression([7.0] * 30)
check("全常数 R²=1.0（无波动）", abs(reg["r2"] - 1.0) < 1e-9)
check("  全常数斜率=0", abs(reg["slope"]) < 1e-9)

# 不足两点
reg = linear_regression([1.0])
check("单点返回 valid=False", reg["valid"] is False)
check("空序列不崩溃", linear_regression([])["valid"] is False)


# ============================================================
# 2. 平滑与滑动斜率
# ============================================================
print("\n=== 2. 移动平均与滑动斜率 ===")

smooth = moving_average([1, 100, 1, 1, 1], window=5)
check("移动平均把尖峰削平", max(smooth) < 100,
      f"最大 {max(smooth)}")
check("  平滑后长度不变", len(smooth) == 5)

slopes = moving_slope([1.0 * i for i in range(30)], window=5)
check("线性序列的滑动斜率恒定",
      all(abs(s - 1.0) < 1e-6 for s in slopes[3:-3]),
      str(slopes[:5]))

check("单点滑动斜率返回 0", moving_slope([1.0]) == [0.0])
check("空序列不崩溃", moving_average([]) == [])


# ============================================================
# 3. 字段映射（踩过的坑：数据库列名与前端帧字段名不同）
# ============================================================
print("\n=== 3. 字段名映射 ===")

pts_db = [{"ts": i, "temp": 25.0, "volt": 220.0, "curr": 3.5}
          for i in range(10)]
s1 = extract_series(pts_db, "temp_1")
s2 = extract_series(pts_db, "voltage_1")
s3 = extract_series(pts_db, "current_1")
check("temp_1 能取到数据库的 temp 列", s1 == [25.0] * 10)
check("voltage_1 能取到 volt 列", s2 == [220.0] * 10)
check("current_1 能取到 curr 列", s3 == [3.5] * 10)

# 前端帧的字段名也应能取
pts_ui = [{"ts": i, "temp_1": 25.0, "voltage_1": 220.0, "current_1": 3.5}
          for i in range(10)]
check("前端帧字段名也支持", extract_series(pts_ui, "temp_1")[0] == 25.0)

# 找不到字段必须报错而不是静默返回 0
try:
    extract_series([{"ts": 1, "foo": 1}], "temp_1")
    check("字段缺失时抛异常（不静默返回 0）", False, "竟然没抛")
except KeyError:
    check("字段缺失时抛异常（不静默返回 0）", True)


# ============================================================
# 4. 零误报：平稳/噪声/停机都不该报
# ============================================================
print("\n=== 4. 零误报（平稳信号）===")

random.seed(7)

# 平稳正弦（模拟器真实工况）
ys = [25 + 3 * math.sin(i / 10) for i in range(120)]
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(30)
check("平稳正弦无预警", r["has_alert"] is False,
      str([a["message"] for a in r["alerts"]]))
check("  判为平稳波动", r["direction_cn"] in ("平稳波动", "稳定"),
      r["direction_cn"])

# 纯噪声
ys = [50 + random.uniform(-2, 2) for _ in range(120)]
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(30)
check("纯噪声无预警", r["has_alert"] is False)
check("  R² 判为不可信", r["r2_reliable"] is False, f"R²={r['r2']}")

# 停机（全相同值）—— 关键：不能报「稳定」，要指出采集异常
ys = [25.5] * 120
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(30)
check("设备停机不做趋势判定", r["ok"] is False)
check("  明确指出疑似停机", "停机" in r.get("reason", "") or
      "冻结" in r.get("reason", ""), r.get("reason"))
check("  标记为可疑数据", r.get("suspicious") is True)

# 样本不足
r = TrendAnalyzer("temp_1", make_points([1.0, 2.0]), 60).analyze(30)
check("样本不足返回原因", r["ok"] is False and "样本不足" in r["reason"])


# ============================================================
# 5. 能预警：真的恶化要报出来
# ============================================================
print("\n=== 5. 异常趋势预警 ===")

# 快速升温 3℃/min（阈值 1.5）
ys = [30 + 3.0 * i for i in range(30)]
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(30)
check("快速升温判为持续上升", r["direction_cn"] == "持续上升",
      r["direction_cn"])
check("  速率算出≈3.0℃/min", abs(r["rate_per_min"] - 3.0) < 0.01,
      f"得到 {r['rate_per_min']}")
check("  触发预警", r["has_alert"] is True,
      str([a["message"] for a in r["alerts"]]))
check("  级别为 ERROR（预测值越限）", r["alert_level"] == "ERROR",
      r["alert_level"])

# 慢速升温 0.5℃/min（低于阈值 1.5，不该报速率）
ys = [30 + 0.5 * i for i in range(30)]
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(30)
rate_alerts = [a for a in r["alerts"] if a["code"] == "TREND_RATE"]
check("慢速升温不报速率预警", len(rate_alerts) == 0,
      str([a["message"] for a in rate_alerts]))

# 电流突升
ys = [3.0 + 1.5 * i for i in range(30)]
r = TrendAnalyzer("current_1", make_points(ys, field="curr"), 60).analyze(30)
check("电流突升触发预警", r["has_alert"] is True,
      str([a["message"] for a in r["alerts"]]))

# 电压下降（越低越危险，走 predict_floor）
ys = [220 - 1.0 * i for i in range(30)]
r = TrendAnalyzer("voltage_1", make_points(ys, field="volt"), 60).analyze(60)
check("电压持续下降触发预警", r["has_alert"] is True,
      str([a["message"] for a in r["alerts"]]))
check("  走的是下限判定（predict_floor）",
      any(a["code"] == "TREND_PREDICT_LOW" for a in r["alerts"]) or
      any(a["code"] == "TREND_RATE" for a in r["alerts"]))

# 电压正常 220V 不该报（早期版本 predict_limit=0.0 导致误报）
ys = [220 + random.uniform(-1, 1) for _ in range(60)]
r = TrendAnalyzer("voltage_1", make_points(ys, field="volt"), 60).analyze(30)
check("正常电压 220V 不报预警（回归早期 bug）",
      r["has_alert"] is False,
      str([a["message"] for a in r["alerts"]]))


# ============================================================
# 6. 预测准确性
# ============================================================
print("\n=== 6. 预测值准确性 ===")

# 匀速升温 2℃/min，30 个点（每点 1 分钟），预测 10 分钟
ys = [20 + 2.0 * i for i in range(30)]
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(10)
# 第 30 个点是 78℃，10 分钟后应是 98℃
expected = 20 + 2.0 * 39
pred = r["predict"][-1]["value"]
check("预测 10 分钟后的值误差 <1℃", abs(pred - expected) < 1.0,
      f"预测 {pred}，期望 {expected}")

check("  预测点数正确", len(r["predict"]) == 10,
      f"实际 {len(r['predict'])}")

# 采样间隔换算：每点 30 秒，斜率应放大 2 倍
ys = [20 + 1.0 * i for i in range(60)]
r30 = TrendAnalyzer("temp_1", make_points(ys, 30), 30).analyze(10)
r60 = TrendAnalyzer("temp_1", make_points(ys, 60), 60).analyze(10)
check("采样间隔 30 秒的速率是 60 秒的 2 倍",
      abs(r30["rate_per_min"] - r60["rate_per_min"] * 2) < 0.05,
      f"{r30['rate_per_min']} vs {r60['rate_per_min']}×2")


# ============================================================
# 7. 拐点识别
# ============================================================
print("\n=== 7. 拐点识别 ===")

# 先升后降（倒 V）
ys = [20 + 2.0 * i for i in range(15)] + \
     [50 - 2.0 * i for i in range(15)]
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(30)
check("倒 V 型能识别拐点", len(r["turning_points"]) > 0,
      f"找到 {len(r['turning_points'])} 个")
if r["turning_points"]:
    check("  拐点类型为「由升转降」",
          r["turning_points"][0]["type"] == "由升转降",
          r["turning_points"][0]["type"])

# 单调上升无拐点
ys = [20 + 2.0 * i for i in range(30)]
r = TrendAnalyzer("temp_1", make_points(ys), 60).analyze(30)
check("单调上升不报拐点", len(r["turning_points"]) == 0,
      f"找到 {len(r['turning_points'])} 个")


# ============================================================
# 8. 多参数汇总
# ============================================================
print("\n=== 8. 多参数汇总 ===")

pts = []
for i in range(60):
    pts.append({
        "ts": time.time() - (60 - i) * 60,
        "temp": 25 + 3 * math.sin(i / 10),
        "volt": 220 + random.uniform(-1, 1),
        "curr": 3.5 + random.uniform(-0.3, 0.3),
    })
r = analyze_all(pts, interval_s=60, predict_minutes=30)
check("汇总分析覆盖 3 个参数", r["count"] == 3)
check("  三项都分析成功", all(x.get("ok") for x in r["items"]))
check("  平稳数据整体级别 OK", r["overall_level"] == "OK",
      r["overall_level"])
check("  含预测分钟数", r["predict_minutes"] == 30)

# 温度恶化时整体应为 WARNING 或 ERROR
pts2 = []
for i in range(60):
    pts2.append({
        "ts": time.time() - (60 - i) * 60,
        "temp": 30 + 3.0 * i, "volt": 220, "curr": 3.5,
    })
r2 = analyze_all(pts2, 60, 30)
check("温度恶化时整体级别不是 OK", r2["overall_level"] != "OK",
      r2["overall_level"])


# ============================================================
# 9. 方法说明（答辩用）
# ============================================================
print("\n=== 9. 方法说明 ===")

m = describe_methods()
check("列出 6 种分析方法", len(m["methods"]) == 6, str(len(m["methods"])))
check("  每种都有 why（为什么用）",
      all("why" in x and x["why"] for x in m["methods"]))
check("  说明是纯 Python 实现", "不引入" in m["implementation"])
check("  列出三类参数的阈值", set(TREND_THRESHOLDS) ==
      {"temp_1", "voltage_1", "current_1"})


# ============================================================
# 汇总
# ============================================================
print("\n" + "=" * 60)
print(f"结果: {PASS} 项通过, {FAIL} 项失败")
print("=" * 60)

sys.exit(1 if FAIL else 0)
