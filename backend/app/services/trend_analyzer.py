"""
历史数据趋势分析器
====================

【对应官方要求】
2.2.4 之2②：「支持历史数据的**趋势分析**与导出功能（导出格式为 CSV）」
—— CSV 导出在 storage.py 已实现，趋势分析是本文件补的部分。

【为什么趋势分析对工业现场重要】
单看当前值只知道「现在多少」，趋势告诉你「在往哪走」：
- 温度 60℃ 且每小时升 5℃→再 1 小时就到 65℃，还能承受；
  升到 70℃ 就该停机冷却。**不预测就只能等报警。**
- 电流持续上升 → 机械阻力在变大，可能是润滑不足或轴承磨损
- 电压缓慢下降 → 电源或线路老化

**从「报警」升级到「预警」**：报警是已经出事了，趋势分析是提前发现。

【实现的分析方法】
全部用纯 Python 实现，**不引入 numpy/sklearn**：
答辩环境多一个依赖就多一份风险，而这些算法本身不复杂。

1. **线性回归预测**：最小二乘法拟合 y = a·x + b，外推未来值
   —— 这是工业上最常用、最稳的趋势外推方法
2. **移动平均平滑**：消除噪声干扰，看真实走向
3. **变化速率**：单位时间变化量，比斜率更直观（℃/min）
4. **趋势强度判定**：R²（决定系数）判断拟合得好不好，
   R² 低说明不是线性趋势（如平稳信号），不该报警
5. **异常趋势检测**：速率超阈值 且 拟合可信 → 预警
6. **拐点识别**：斜率符号变化处= 趋势反转点
"""

import logging
import math
import time
from typing import Optional

logger = logging.getLogger(__name__)


# ============================================================
# 一、基础数学工具（纯 Python，不依赖 numpy）
# ============================================================
def linear_regression(ys: list[float]) -> dict:
    """
    最小二乘线性回归 y = a·x + b。

    这里 x 取样本序号（等间隔采样），所以 x = 0, 1, 2, ...
    返回 a（斜率）、b（截距）、r2（决定系数）。

    **为什么用最小二乘而不是「最后两点连线」**：
    最后两点连线会被单点噪声带偏，最小二乘用全部点拟合，稳健得多。
    """
    n = len(ys)
    if n < 2:
        return {"slope": 0.0, "intercept": ys[0] if ys else 0.0,
                "r2": 0.0, "valid": False}

    xs = list(range(n))
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n

    # 分母
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx == 0:
        return {"slope": 0.0, "intercept": mean_y,
                "r2": 0.0, "valid": False}

    # 分子
    sxy = sum((x - mean_x) * (y - mean_y)
              for x, y in zip(xs, ys))

    slope = sxy / sxx
    intercept = mean_y - slope * mean_x

    # 决定系数 R²：拟合优度，0~1，越接近 1 越线性
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    if ss_tot == 0:
        # 全部值都一样 → 完美拟合但是平的
        return {"slope": 0.0, "intercept": mean_y,
                "r2": 1.0, "valid": True}
    ss_res = sum((y - (slope * x + intercept)) ** 2
                 for x, y in zip(xs, ys))
    r2 = max(0.0, 1.0 - ss_res / ss_tot)

    return {
        "slope": slope,
        "intercept": intercept,
        "r2": r2,
        "valid": True,
    }


def moving_average(ys: list[float], window: int = 5) -> list[float]:
    """
    移动平均平滑。

    用途：传感器读数有噪声，原始曲线的锯齿会掩盖真实趋势。
    窗口取奇数保证中心点不被偏移。
    """
    n = len(ys)
    if n == 0:
        return []
    w = max(1, min(window if window % 2 else window + 1, n))
    half = w // 2
    out = []
    for i in range(n):
        lo = max(0, i - half)
        hi = min(n, i + half + 1)
        out.append(sum(ys[lo:hi]) / (hi - lo))
    return out


def moving_slope(ys: list[float], window: int = 5) -> list[float]:
    """
    滑动窗口斜率—— 每个点的局部趋势。

    比全局斜率更能反映「现在正在变快还是变慢」。
    """
    n = len(ys)
    if n < 2:
        return [0.0] * n
    w = max(2, min(window, n))
    half = w // 2
    out = []
    for i in range(n):
        lo = max(0, i - half)
        hi = min(n, i + half + 1)
        if hi - lo < 2:
            out.append(0.0)
            continue
        seg = ys[lo:hi]
        reg = linear_regression(seg)
        out.append(reg["slope"] if reg["valid"] else 0.0)
    return out


# ============================================================
# 字段名映射
# ============================================================
# ⚠️ 踩过的坑：数据库列名是 temp/volt/curr，
# 而前端帧与诊断服务用的是 temp_1/voltage_1/current_1。
# 趋势分析器最初直接取后一组名，结果全读到 0，
# 还因为「全0 也是完美拟合」而R²=1.0，看起来一切正常——
# 这种 bug 最难发现，因为不报错。
# 解决办法：显式映射，且取不到值时**报错而不是当成 0**。
FIELD_ALIASES = {
    "temp_1": ("temp", "temp_1"),
    "voltage_1": ("volt", "voltage_1", "voltage"),
    "current_1": ("curr", "current_1", "current"),
}


def extract_series(points: list[dict], field: str) -> list[float]:
    """
    从数据点里取出某个字段的序列。

    找不到字段时抛异常而非返回 0——
    静默返回 0 会让「R²=1.0 完美拟合」的假象掩盖问题。
    """
    for key in FIELD_ALIASES.get(field, (field,)):
        if points and key in points[0]:
            out = []
            for p in points:
                v = p.get(key)
                out.append(float(v) if v is not None else 0.0)
            return out
    raise KeyError(
        f"数据点里找不到字段 {field}，"
        f"实际字段为 {sorted(points[0].keys()) if points else '（无数据）'}")


# ============================================================
# 二、趋势分析器
# ============================================================
# 各参数的趋势预警阈值（工业经验值，可按现场调整）
# 注意：电压是「越低越危险」，用 predict_floor；
# 温度与电流是「越高越危险」，用 predict_limit。
# （早期版本给电压也写了 predict_limit=0.0，导致正常电压被判超限——）
TREND_THRESHOLDS = {
    "temp_1": {
        "rate_per_min": 1.5,      # 温升速率 >1.5℃/min 报警
        "predict_limit": 80.0,    # 预测值超 80℃ 报警
        "unit": "℃",
        "label": "温度",
    },
    "current_1": {
        "rate_per_min": 0.8,      # 电流升速 >0.8 A/min 报警
        "predict_limit": 8.0,     # 预测值超 8A 报警
        "unit": "A",
        "label": "电流",
    },
    "voltage_1": {
        "rate_per_min": 2.0,      # 变化速率 >2 V/min 报警
        "predict_floor": 200.0,   # 预测值低于 200V 报警
        "unit": "V",
        "label": "电压",
    },
}


class TrendAnalyzer:
    """
    单参数趋势分析。

    用法：
        ta = TrendAnalyzer("temp_1", points, interval_s=60)
        result = ta.analyze(predict_minutes=30)
    """

    def __init__(self, field: str, points: list[dict],
                 interval_s: float = 60.0):
        """
        参数：
            field       字段名：temp_1 / voltage_1 / current_1
            points      [{ts, temp_1, ...}, ...] 升序
            interval_s  采样间隔（秒），用于把「每点斜率」换算成「每分钟变化」
        """
        self.field = field
        self.points = points or []
        self.interval_s = max(interval_s, 1.0)
        # 每点斜率 → 每分钟变化量
        self.rate_scale = 60.0 / self.interval_s

    # ---------- 分析 ----------

    def analyze(self, predict_minutes: int = 30) -> dict:
        """
        完整趋势分析。

        返回：
            斜率、平滑曲线、速率、R²、预测值、预警、拐点
        """
        try:
            ys = extract_series(self.points, self.field)
        except KeyError as e:
            return {
                "ok": False,
                "field": self.field,
                "reason": str(e),
                "count": len(self.points),
            }

        n = len(ys)
        if n < 3:
            return {
                "ok": False,
                "field": self.field,
                "reason": f"样本不足（{n} 个点，至少需要 3 个）",
                "count": n,
            }

        # ---- 0. 数据有效性检查 ----
        # 全部值相同 = 设备停机或传感器冻结，不是「趋势稳定」。
        # 这种情况下报「稳定」是危险的误导——真正的问题是采集异常。
        distinct = len({round(v, 3) for v in ys})
        if distinct <= 1:
            return {
                "ok": False,
                "field": self.field,
                "reason": (f"全部 {n} 个样本值相同（{ys[0]}），"
                           f"疑似设备停机或传感器冻结，不做趋势判定"),
                "count": n,
                "suspicious": True,
                "value": ys[0],
            }

        # ---- 1. 线性回归（全局趋势）----
        reg = linear_regression(ys)
        # 每点斜率 → 每分钟
        rate_per_min = reg["slope"] * self.rate_scale

        # ---- 2. 平滑曲线 ----
        smooth = moving_average(ys, window=min(7, n if n % 2 else n - 1))

        # ---- 3. 滑动斜率（局部趋势）----
        slopes = moving_slope(smooth, window=min(5, len(smooth)))

        # ---- 4. 拐点 ----
        turning = _find_turning(smooth, slopes)

        # ---- 5. 预测未来值 ----
        # 预测点数 = 分钟数 / 每点分钟数
        steps = max(1, int(predict_minutes / (self.interval_s / 60)))
        predict = []
        last_x = n - 1
        for k in range(1, steps + 1):
            predict.append({
                "step": k,
                "minutes": round(k * self.interval_s / 60, 1),
                "value": round(reg["slope"] * (last_x + k)
                               + reg["intercept"], 2),
            })

        # ---- 6. 预警判定 ----
        cfg = TREND_THRESHOLDS.get(self.field, {})
        alerts = []
        threshold = cfg.get("rate_per_min")
        # 只在「拟合可信」时才报速率预警——R² 太低说明不是线性趋势，
        # 拿一个乱抖的信号算斜率然后报警，只会制造误报。
        r2_ok = reg["r2"] >= 0.6

        if threshold is not None and r2_ok and abs(rate_per_min) > threshold:
            direction = "上升" if rate_per_min > 0 else "下降"
            alerts.append({
                "code": "TREND_RATE",
                "level": "WARNING",
                "message": (f"{cfg.get('label', self.field)}"
                            f"{direction}速率异常："
                            f"{rate_per_min:+.2f} {cfg.get('unit', '')}/min"
                            f"（阈值 {threshold}）"),
                "value": round(rate_per_min, 3),
                "threshold": threshold,
            })

        limit = cfg.get("predict_limit")
        floor = cfg.get("predict_floor")
        if predict:
            last_pred = predict[-1]["value"]
            if limit is not None and last_pred > limit:
                alerts.append({
                    "code": "TREND_PREDICT_HIGH",
                    "level": "ERROR",
                    "message": (f"预测 {predict_minutes} 分钟后"
                                f"{cfg.get('label', self.field)}达"
                                f"{last_pred} {cfg.get('unit', '')}，"
                                f"超限 {limit}"),
                    "value": last_pred,
                    "threshold": limit,
                })
            if floor is not None and last_pred < floor:
                alerts.append({
                    "code": "TREND_PREDICT_LOW",
                    "level": "ERROR",
                    "message": (f"预测 {predict_minutes} 分钟后"
                                f"{cfg.get('label', self.field)}降至"
                                f"{last_pred} {cfg.get('unit', '')}，"
                                f"低于下限 {floor}"),
                    "value": last_pred,
                    "threshold": floor,
                })

        # ---- 7. 趋势方向描述 ----
        direction, direction_cn = self._describe(
            rate_per_min, reg["r2"], cfg)

        return {
            "ok": True,
            "field": self.field,
            "label": cfg.get("label", self.field),
            "unit": cfg.get("unit", ""),
            "count": n,
            "interval_s": self.interval_s,
            "span_minutes": round(n * self.interval_s / 60, 1),
            "current": round(ys[-1], 2),
            "min": round(min(ys), 2),
            "max": round(max(ys), 2),
            "avg": round(sum(ys) / n, 2),
            "slope": round(reg["slope"], 5),
            "rate_per_min": round(rate_per_min, 3),
            "r2": round(reg["r2"], 4),
            "r2_reliable": r2_ok,
            "direction": direction,
            "direction_cn": direction_cn,
            "smooth": [round(v, 2) for v in smooth],
            "slopes": [round(v * self.rate_scale, 3) for v in slopes],
            "predict": predict,
            "predict_minutes": predict_minutes,
            "turning_points": turning,
            "has_alert": len(alerts) > 0,
            "alert_level": ("ERROR" if any(a["level"] == "ERROR"
                                          for a in alerts)
                            else "WARNING" if alerts else "OK"),
            "alerts": alerts,
            "desc": ("官方 2.2.4：支持历史数据的趋势分析",
                     "从「报警」升级到「预警」：不预测就只能等出事"),
        }

    @staticmethod
    def _describe(rate: float, r2: float, cfg: dict) -> tuple:
        """
        把数值翻译成人话。

        **为什么要区分「平稳」与「上升/下降」**：
        平稳信号即使斜率非零，只要 R² 低就说明是噪声波动，
        不该报趋势。「稳定」和「有噪声」是两回事。
        """
        if r2 < 0.6:
            return "stable", "平稳波动"
        if abs(rate) < 0.05:
            return "stable", "稳定"
        if rate > 0:
            return "rising", "持续上升"
        return "falling", "持续下降"


def _find_turning(ys: list[float], slopes: list[float]) -> list[dict]:
    """找滑动斜率符号翻转处。"""
    points = []
    for i in range(1, len(slopes) - 1):
        prev, cur = slopes[i - 1], slopes[i]
        if prev == 0:
            continue
        if (prev > 0) != (cur > 0):
            points.append({
                "index": i,
                "value": round(ys[i], 2),
                "type": "由降转升" if cur > 0 else "由升转降",
            })
    return points[:10]      # 最多报 10 个，多了没意义


# ============================================================
# 三、多参数汇总分析
# ============================================================
def analyze_all(points: list[dict], interval_s: float = 60.0,
                 predict_minutes: int = 30) -> dict:
    """
    对温度、电压、电流三个参数都做趋势分析。

    返回统一结构，前端直接渲染。
    """
    items = []
    for field in ("temp_1", "voltage_1", "current_1"):
        ta = TrendAnalyzer(field, points, interval_s)
        items.append(ta.analyze(predict_minutes))

    ok_items = [x for x in items if x.get("ok")]
    # 整体预警取最严重
    overall = "OK"
    if any(x.get("alert_level") == "ERROR" for x in ok_items):
        overall = "ERROR"
    elif any(x.get("alert_level") == "WARNING" for x in ok_items):
        overall = "WARNING"

    return {
        "ok": len(ok_items) > 0,
        "count": len(ok_items),
        "interval_s": interval_s,
        "predict_minutes": predict_minutes,
        "overall_level": overall,
        "has_alert": overall != "OK",
        "items": items,
        "desc": "官方 2.2.4：历史数据趋势分析",
    }


# 模块级单例
trend_analyzer = TrendAnalyzer


def describe_methods() -> dict:
    """
    列出所用的分析方法，供答辩说明。

    刻意强调「纯 Python 实现」——这是加分点：
    答辩环境不引入 numpy/sklearn，零依赖风险。
    """
    return {
        "methods": [
            {"name": "线性回归预测",
             "detail": "最小二乘法拟合 y = a·x + b，外推未来值",
             "why": "工业上最常用最稳的趋势外推；比「最后两点连线」抗噪声"},
            {"name": "移动平均平滑",
             "detail": "奇数窗口滑动平均",
             "why": "消除传感器噪声，让真实走向显现"},
            {"name": "滑动斜率",
             "detail": "滑动窗口内的局部斜率",
             "why": "比全局斜率更能反映「正在变快还是变慢」"},
            {"name": "决定系数 R²",
             "detail": "判断线性拟合可信度（0~1）",
             "why": "R² 低说明不是线性趋势，"
                    "**此时不报速率预警**，避免拿噪声算斜率制造误报"},
            {"name": "异常趋势检测",
             "detail": "速率超阈值 且 R²≥0.6 才报",
             "why": "双重条件过滤误报"},
            {"name": "拐点识别",
             "detail": "滑动斜率符号翻转处",
             "why": "趋势反转常是故障恢复或新故障的信号"},
        ],
        "thresholds": TREND_THRESHOLDS,
        "implementation": "纯 Python 实现，不引入 numpy/sklearn",
        "impl_reason": "答辩环境多一个依赖就多一份风险，"
                       "这些算法本身不复杂",
    }
