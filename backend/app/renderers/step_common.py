"""
品牌步骤渲染公共构件

【职责】
把 `action_plan.build_plan()` 产出的品牌无关步骤序列，
映射成各品牌自己的指令写法。每个品牌渲染器实现自己的
`render_steps(...)`，但速度档位、点位名等常量的**语义**在这里统一，
避免 7 个品牌各写一套互不一致的映射。

【速度档位语义】（品牌无关，各品牌自行换算成自己的写法）
    fast      空走快速（关节运动，不过渡停留）
    transfer  转移中速（带件移动）
    approach  接近慢速（下探/精确对位）
    work      作业速度（涂胶/焊接匀速作业）
"""

from __future__ import annotations

# 速度档位 → 中文说明（写进程序注释，便于现场对照）
SPEED_LABELS = {
    "fast":     "空走快速",
    "transfer": "转移中速",
    "approach": "接近慢速",
    "work":     "作业速度",
}

# 过渡方式 → 中文说明
ZONE_LABELS = {
    "fine": "精确到位",
    "cnt":  "平滑过渡",
}

# 各工艺动作的中文名（用于程序头）
ACTION_LABELS = {
    "pick_place":  "取放/搬运",
    "pick":        "取件",
    "place":       "放件",
    "glue":        "涂胶",
    "tool_change": "机械手更换",
    "weld":        "焊接",
    "move":        "移动",
}

# 工艺 → 用到的抽象点位在「点位参考表」里的中文名
POINT_LABELS = {
    "home":       "安全起始/返回位姿",
    "above_a":    "取料点上方",
    "point_a":    "取料点（抓取位姿）",
    "above_b":    "放料点上方",
    "point_b":    "放料点（放置位姿）",
    "above_tool": "换刀位上方",
    "point_tool": "换刀位（快换盘位姿）",
    "glue_start": "涂胶起点",
    "glue_mid":   "涂胶中间点（圆弧用）",
    "glue_end":   "涂胶终点",
    "weld_start": "焊接起点",
    "weld_end":   "焊接终点",
    "target":     "目标坐标",
}


def action_label(action: str) -> str:
    """动作 → 中文名，未知动作原样返回。"""
    return ACTION_LABELS.get(action, action)


def step_comment(step) -> str:
    """拼出步骤的中文注释（含速度/过渡说明）。"""
    parts = []
    if step.label:
        parts.append(step.label)
    if step.speed in SPEED_LABELS and step.kind in (
            "movej", "movel", "movec"):
        parts.append(SPEED_LABELS[step.speed])
    if step.zone in ZONE_LABELS and step.kind in (
            "movej", "movel", "movec"):
        parts.append(ZONE_LABELS[step.zone])
    return " / ".join(parts)


def referenced_points(plan) -> list[str]:
    """按出现顺序返回 plan 引用的抽象点名（去重）。"""
    used = []
    for s in plan:
        for p in (s.point, s.via):
            if p and p not in used:
                used.append(p)
    return used


def point_ref_table(plan, lift_mm: float) -> list[tuple[str, str]]:
    """
    生成「点位参考表」条目：[(抽象点名, 中文说明)]。

    抬升高度只在本表与过渡点注释里体现 —— 运动指令本身一律写点位名，
    绝不硬编码坐标数值（这是 ABB/KUKA/FANUC/EFORT 校验器的硬要求）。
    """
    out = []
    for p in referenced_points(plan):
        base = POINT_LABELS.get(p, p)
        if p.startswith("above_"):
            base = "%s: Z = 工作点.Z + %g mm" % (base, float(lift_mm))
        out.append((p, base))
    return out


# ============================================================
# DO / DI 通道默认分配（各品牌共用同一套语义）
# ============================================================
# 这些通道号写进程序时，各品牌语法不同，但**语义必须一致**，
# 否则同一个产线换品牌就接线错位。
IO_CHANNELS = {
    "grip":    1,   # 夹爪 / 工具锁紧
    "grip_ok": 2,   # 夹爪确认反馈（DI）
    "alarm":   3,   # 报警输出
    "glue":    4,   # 涂胶阀
    "weld":    5,   # 焊枪
}