"""
动作步骤计划（ActionPlan）—— 品牌无关的「工艺步骤序列」中间层

【为什么需要这一层】
原实现里 7 个模板（fx5u_il / s7_scl / abb_rapid / kuka_krl / fanuc_tp / efort）
的机器人主体**全部写死了搬运十点序**（Home→A上方→A→夹爪→A上方→B上方→B→…→Home）。
于是出现一个严重问题：用户把指令从「搬运」换成「涂胶」「焊接」「换刀」，
程序主体**一个字都不变**，只有头部注释和 lift 数值在动 ——
等于所有工艺都渲染成同一段搬运程序，这是错的。

【本层解决什么】
把「做什么工艺」翻译成一份**与品牌无关的结构化步骤序列**：

    涂胶 → [回Home, 到A上方, 到涂胶起点, 沿直线/圆弧走完, 回A上方, 回Home]

各品牌渲染器只需实现「抽象步骤 → 本品牌语法行」的映射表，
就能让同一份 plan 在不同品牌上生成各自正确的程序。

【扩展方式】
新增一种工艺 = 在 _PLANS 里加一个分支，不必碰任何模板文件。
新增一个品牌 = 实现一个 _render_step() 映射函数，plan 无需改动。

【Step 字段说明】
    kind   步骤类型（见 STEP_KINDS）
    point  目标点名（品牌无关的抽象名，见 POINTS）
    via    圆弧中间点（仅 movec 使用）
    speed  速度档位：fast(空走) / transfer(转移) / approach(接近) / work(作业)
    zone   过渡方式：fine(精确到位) / cnt(平滑过渡)
    ch     IO 通道号（dout / waitdi 使用）
    val    DO 输出值 0/1
    sec    等待秒数（wait 使用）
    ms     定时器毫秒（timer 使用）
    label  中文注释，写进生成的程序里，便于现场对照
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


# ============================================================
# 一、步骤类型
# ============================================================
# 每个 kind 在各品牌渲染器里对应一条（或几条）具体指令。
STEP_KINDS = (
    "movej",       # 关节运动（空走）：ABB MoveJ / KUKA PTP / FANUC J / EFORT MOVJ
    "movel",       # 直线运动：ABB MoveL / KUKA LIN / FANUC L / EFORT MOVL
    "movec",       # 圆弧运动：ABB MoveC / KUKA CIRC / FANUC C / EFORT MOVC
    "grip_on",     # 夹爪闭合（DO=1 的语义化写法）
    "grip_off",    # 夹爪松开（DO=0）
    "wait_grip",   # 等待抓取确认（DI 反馈，带超时）
    "wait",        # 定时等待（秒）
    "timer",       # 定时器保压（毫秒）
    "tool_lock",   # 换刀：锁紧新工具
    "tool_unlock", # 换刀：松开旧工具
    "weld_on",     # 焊接起弧
    "weld_off",    # 焊接收弧
    "glue_on",     # 涂胶出胶
    "glue_off",    # 涂胶停止出胶
)

# 抽象点名 —— 各品牌渲染器负责映射成自己的点位写法
POINTS = (
    "home",        # 安全起始位
    "above_a",     # 取料位上方（Z = point_a.Z + lift）
    "point_a",     # 取料位
    "above_b",     # 放料位上方（Z = point_b.Z + lift）
    "point_b",     # 放料位
    "above_tool",  # 换刀位上方
    "point_tool",  # 换刀位
    "glue_start",  # 涂胶起点（= point_a 位置）
    "glue_mid",    # 涂胶圆弧中间点
    "glue_end",    # 涂胶终点
    "weld_start",  # 焊接起点（= point_a 位置）
    "weld_end",    # 焊接终点
    "target",      # move 工艺的目标坐标
)


@dataclass
class Step:
    """一个品牌无关的工艺步骤。"""

    kind: str
    point: str = ""
    via: str = ""
    speed: str = "transfer"
    zone: str = "cnt"
    ch: int = 0
    val: int = 0
    sec: float = 0.0
    ms: int = 0
    label: str = ""


# ============================================================
# 二、工艺动作 → 步骤序列
# ============================================================
def build_plan(action: str, lift_mm: float = 15.0,
               grip_ch: int = 1, shape: str = "line") -> list[Step]:
    """
    按工艺动作生成结构化步骤序列。

    action:
        pick_place  取放/搬运（兼容旧行为，默认）
        pick        取件
        place       放件
        glue        涂胶（shape=line|cicle 决定直线或圆弧）
        tool_change 机械手更换
        weld        焊接
        move        移动到指定坐标

    lift_mm : 抬升高度，影响 above_* 过渡点的 Z（由各品牌渲染器体现）
    grip_ch : 夹爪 DO 通道
    shape   : 涂胶轨迹形状
    """
    lift = float(lift_mm)

    # ---------- 取放 / 搬运（原十点序，行为保持不变）----------
    if action in ("pick_place", "", None):
        return [
            Step("movej", "home", speed="fast", zone="fine",
                 label="Home 安全起始/返回位姿"),
            Step("movej", "above_a", speed="fast", zone="cnt",
                 label="A上方: Z = 抓取点.Z + %gmm" % lift),
            Step("movel", "point_a", speed="approach", zone="fine",
                 label="慢速下探抓取(精确到位)"),
            Step("grip_on", ch=grip_ch, label="夹爪闭合"),
            Step("wait_grip", ch=2, label="等待抓取确认反馈"),
            Step("timer", ms=500, label="夹持保压"),
            Step("movel", "above_a", speed="transfer", zone="cnt",
                 label="A上方抬升(转移)"),
            Step("movej", "above_b", speed="fast", zone="cnt",
                 label="B上方: Z = 放置点.Z + %gmm" % lift),
            Step("movel", "point_b", speed="approach", zone="fine",
                 label="慢速放置(精确到位)"),
            Step("grip_off", ch=grip_ch, label="夹爪松开"),
            Step("timer", ms=300, label="释放保压"),
            Step("movel", "above_b", speed="transfer", zone="cnt",
                 label="B上方抬升(转移)"),
            Step("movej", "home", speed="fast", zone="fine",
                 label="回 Home"),
        ]

    # ---------- 取件：只到 A 点抓取，然后退回安全位 ----------
    if action == "pick":
        return [
            Step("movej", "home", speed="fast", zone="fine",
                 label="Home 安全起始位"),
            Step("movej", "above_a", speed="fast", zone="cnt",
                 label="A上方: Z = 抓取点.Z + %gmm" % lift),
            Step("movel", "point_a", speed="approach", zone="fine",
                 label="慢速下探至抓取点(精确到位)"),
            Step("grip_on", ch=grip_ch, label="夹爪闭合"),
            Step("wait_grip", ch=2, label="等待抓取确认反馈"),
            Step("timer", ms=500, label="夹持保压"),
            Step("movel", "above_a", speed="transfer", zone="cnt",
                 label="A上方抬升(带件转移)"),
            Step("movej", "home", speed="fast", zone="fine",
                 label="带件回 Home"),
        ]

    # ---------- 放件：已在机上，直接到 B 点释放 ----------
    if action == "place":
        return [
            Step("movej", "home", speed="fast", zone="fine",
                 label="Home 安全起始位(已持件)"),
            Step("movej", "above_b", speed="fast", zone="cnt",
                 label="B上方: Z = 放置点.Z + %gmm" % lift),
            Step("movel", "point_b", speed="approach", zone="fine",
                 label="慢速下探至放置点(精确到位)"),
            Step("grip_off", ch=grip_ch, label="夹爪松开释放工件"),
            Step("timer", ms=300, label="释放保压"),
            Step("movel", "above_b", speed="transfer", zone="cnt",
                 label="B上方抬升(空载退回)"),
            Step("movej", "home", speed="fast", zone="fine",
                 label="空载回 Home"),
        ]

    # ---------- 涂胶：沿直线或圆弧轨迹作业 ----------
    if action == "glue":
        steps = [
            Step("movej", "home", speed="fast", zone="fine",
                 label="Home 安全起始位"),
            Step("movej", "above_a", speed="fast", zone="cnt",
                 label="涂胶起点上方: Z = 起点.Z + %gmm(离工件高度)" % lift),
            Step("movel", "glue_start", speed="approach", zone="fine",
                 label="慢速接近涂胶起点(精确对位)"),
            Step("glue_on", label="出胶"),
        ]
        if str(shape).lower() in ("circle", "arc", "圆弧"):
            steps += [
                Step("movec", "glue_end", via="glue_mid", speed="work",
                     zone="fine", label="圆弧轨迹涂胶(经过中间点)"),
            ]
        else:
            steps += [
                Step("movel", "glue_end", speed="work", zone="fine",
                     label="直线轨迹涂胶(匀速走完全程)"),
            ]
        steps += [
            Step("glue_off", label="停止出胶"),
            Step("movel", "above_a", speed="transfer", zone="cnt",
                 label="涂胶终点上方抬升(离开工件)"),
            Step("movej", "home", speed="fast", zone="fine",
                 label="回 Home"),
        ]
        return steps

    # ---------- 机械手更换（官方三类核心工序之一）----------
    if action == "tool_change":
        return [
            Step("movej", "home", speed="fast", zone="fine",
                 label="Home 安全起始位"),
            Step("movej", "above_tool", speed="fast", zone="cnt",
                 label="换刀位上方: Z = 换刀点.Z + %gmm" % lift),
            Step("movel", "point_tool", speed="approach", zone="fine",
                 label="慢速进入换刀位(精确对位)"),
            Step("tool_unlock", label="松开旧工具"),
            Step("timer", ms=300, label="松开到位等待"),
            Step("tool_lock", label="锁紧新工具"),
            Step("timer", ms=500, label="锁紧到位确认"),
            Step("movel", "above_tool", speed="transfer", zone="cnt",
                 label="换刀位上方抬升(退出)"),
            Step("movej", "home", speed="fast", zone="fine",
                 label="带新工具回 Home"),
        ]

    # ---------- 焊接：点焊/轨迹焊 ----------
    if action == "weld":
        return [
            Step("movej", "home", speed="fast", zone="fine",
                 label="Home 安全起始位"),
            Step("movej", "above_a", speed="fast", zone="cnt",
                 label="焊接起点上方: Z = 起点.Z + %gmm" % lift),
            Step("movel", "weld_start", speed="approach", zone="fine",
                 label="慢速接近焊接起点(精确对位)"),
            Step("weld_on", label="起弧"),
            Step("movel", "weld_end", speed="work", zone="fine",
                 label="沿焊缝匀速焊接"),
            Step("weld_off", label="收弧"),
            Step("timer", ms=300, label="焊缝冷却"),
            Step("movel", "above_a", speed="transfer", zone="cnt",
                 label="焊接终点上方抬升"),
            Step("movej", "home", speed="fast", zone="fine",
                 label="回 Home"),
        ]

    # ---------- 移动：纯点位运动 ----------
    if action == "move":
        return [
            Step("movej", "home", speed="fast", zone="fine",
                 label="Home 安全起始位"),
            Step("movej", "target", speed="fast", zone="cnt",
                 label="移动到目标坐标"),
            Step("movej", "home", speed="fast", zone="fine",
                 label="回 Home"),
        ]

    # 未知动作：按取放处理并标注，避免渲染失败
    steps = build_plan("pick_place", lift_mm=lift, grip_ch=grip_ch)
    steps.insert(0, Step("movej", "home", speed="fast", zone="fine",
                         label="未知动作「%s」，按取放流程执行" % action))
    return steps


def plan_point_labels(action: str) -> dict[str, str]:
    """
    该工艺实际用到的点位及其中文说明，供模板生成「点位参考表」。

    只列出本工艺真正引用的点，避免涂胶程序里还印着 B上方 这种用不到的说明。
    """
    labels = {
        "home":       "安全起始/返回位姿（示教确定）",
        "above_a":    "A上方: Z = 取料点.Z + 抬升高度",
        "point_a":    "取料点: 工件抓取位姿（示教确定）",
        "above_b":    "B上方: Z = 放料点.Z + 抬升高度",
        "point_b":    "放料点: 工件放置位姿（示教确定）",
        "above_tool": "换刀位上方: Z = 换刀点.Z + 抬升高度",
        "point_tool": "换刀点: 工具快换盘位姿（示教确定）",
        "glue_start": "涂胶起点（示教确定）",
        "glue_mid":   "涂胶轨迹中间点（圆弧用）",
        "glue_end":   "涂胶终点（示教确定）",
        "weld_start": "焊接起点（示教确定）",
        "weld_end":   "焊接终点（示教确定）",
        "target":     "目标坐标（来自任务参数 X/Y/Z）",
    }
    used = []
    for s in build_plan(action):
        for p in (s.point, s.via):
            if p and p not in used:
                used.append(p)
    return {p: labels[p] for p in used if p in labels}


def plan_points(action: str) -> list[str]:
    """按出现顺序返回该工艺用到的抽象点名（去重）。"""
    used = []
    for s in build_plan(action):
        for p in (s.point, s.via):
            if p and p not in used:
                used.append(p)
    return used