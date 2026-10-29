"""
动作逻辑规格（logic_spec）—— 「每种工艺的机器人程序必须包含什么」的单一事实来源

【为什么需要这一层】
原校验器把「夹爪闭合 + 夹爪松开 + A上方/B上方过渡点」写死成所有工艺的
必检项。但这套要求只对**取放/搬运**成立：

    涂胶  → 没有夹爪动作，而是 DO4 出胶/停胶
    焊接  → 没有夹爪动作，而是 DO5 起弧/收弧
    换刀  → 是工具锁紧/松开，不是夹爪
    取件  → 只有夹爪闭合，没有松开；没有 B 点
    移动  → 纯点位运动，没有任何 IO

于是用旧的固定规则去校验涂胶程序，会报「缺少夹爪动作」——
**校验器本身在误判**，而不是程序错了。

【本层作用】
按动作声明各自的「必备特征」，校验器查这些特征而不是查搬运特征。
特征用**语义标记**表达（不绑定具体语法），各品牌校验器自己映射成
本品牌的写法（如 grip_on → RAPID 的 Set doGripper / EFORT 的 DOUT DO=1 VALUE=1）。

【特征列表】
    grip_on / grip_off    夹爪 或 工具 的闭合/松开
    tool_lock/unlock      换刀锁紧/松开
    glue_on/off           出胶/停胶
    weld_on/off           起弧/收弧
    traverse              有轨迹作业段（直线/圆弧连续运动）
    above_a / above_b     对应过渡点（抬升点，避免撞工件）
    above_tool            换刀位过渡点
    timer                 保压/等待延时
    feedback              作业确认反馈（DI 等待）
"""

from __future__ import annotations


# ============================================================
# 每个工艺必备的逻辑特征
# ============================================================
ACTION_LOGIC = {
    # 取放/搬运：完整十点序 —— 夹紧、松开、两侧过渡点、保压
    "pick_place": {
        "name": "取放/搬运",
        "required": ("grip_on", "grip_off", "above_a", "above_b", "timer"),
        "optional": ("feedback",),
        "desc": "完整取放序列：A上方下探→夹紧→抬升→B上方→松开→回Home",
    },
    # 取件：只有夹紧，无松开、无 B 点
    "pick": {
        "name": "取件",
        "required": ("grip_on", "above_a", "timer"),
        "optional": ("feedback",),
        "desc": "从取料位抓取并带件退回：A上方下探→夹紧→抬升→回Home",
    },
    # 放件：只有松开，无夹紧、无 A 点
    "place": {
        "name": "放件",
        "required": ("grip_off", "above_b", "timer"),
        "optional": ("feedback",),
        "desc": "把已夹持工件放到工位：B上方下探→松开→抬升→回Home",
    },
    # 涂胶：出胶/停胶 + 连续轨迹，无夹爪
    "glue": {
        "name": "涂胶",
        "required": ("glue_on", "glue_off", "traverse", "above_a"),
        "optional": ("timer",),
        "desc": "沿直线/圆弧轨迹出胶：接近起点→出胶→走完轨迹→停胶→离开",
    },
    # 换刀：工具锁紧/松开 + 换刀位过渡点
    "tool_change": {
        "name": "机械手更换",
        "required": ("tool_lock", "tool_unlock", "above_tool", "timer"),
        "optional": (),
        "desc": "进入换刀位→松开旧工具→锁紧新工具→退出",
    },
    # 焊接：起弧/收弧 + 连续轨迹
    "weld": {
        "name": "焊接",
        "required": ("weld_on", "weld_off", "traverse", "above_a"),
        "optional": ("timer",),
        "desc": "接近焊缝起点→起弧→沿缝焊接→收弧→抬起",
    },
    # 移动：纯点位，无任何 IO
    "move": {
        "name": "移动",
        "required": ("target_motion",),
        "optional": (),
        "desc": "Home→目标坐标→Home 的纯点位运动",
    },
}

# 特征的中文名（写进校验明细，便于现场对照）
FEATURE_LABELS = {
    "grip_on":       "夹爪闭合",
    "grip_off":      "夹爪松开",
    "tool_lock":     "工具锁紧",
    "tool_unlock":   "工具松开",
    "glue_on":       "出胶",
    "glue_off":      "停胶",
    "weld_on":       "起弧",
    "weld_off":      "收弧",
    "traverse":      "连续轨迹作业段",
    "above_a":       "取料点上方过渡",
    "above_b":       "放料点上方过渡",
    "above_tool":    "换刀位上方过渡",
    "target_motion": "目标点运动",
    "timer":         "保压/等待延时",
    "feedback":      "作业确认反馈",
}

# 特征缺失时的修复建议
FEATURE_HINTS = {
    "grip_on":       "夹爪应闭合（如 DO=1 / Set doGripper / $OUT[1]=TRUE）",
    "grip_off":      "夹爪应松开（如 DO=0 / Reset doGripper / $OUT[1]=FALSE）",
    "tool_lock":     "换刀后应锁紧新工具（DO=1）",
    "tool_unlock":   "换刀前应松开旧工具（DO=0）",
    "glue_on":       "涂胶开始应打开出胶阀（DO4=1）",
    "glue_off":      "涂胶结束应关闭出胶阀（DO4=0）",
    "weld_on":       "焊接开始应起弧（DO5=1）",
    "weld_off":      "焊接结束应收弧（DO5=0）",
    "traverse":      "作业段应为连续直线/圆弧运动（MOVL/MOVC、MoveL、LIN）",
    "above_a":       "应在取料点上方设过渡点，避免斜插撞件",
    "above_b":       "应在放料点上方设过渡点，避免斜插撞件",
    "above_tool":    "应在换刀位上方设过渡点，避免斜插撞快换盘",
    "target_motion": "应包含到目标坐点的运动段",
    "timer":         "关键动作后应有延时保压（TIMER/TIMER T=）",
    "feedback":      "作业后建议等待确认反馈（DI），避免假完成",
}


def get_logic(action: str) -> dict:
    """取某动作的逻辑规格；未知动作回退到取放，并标注。"""
    spec = ACTION_LOGIC.get(action)
    if spec is None:
        fallback = dict(ACTION_LOGIC["pick_place"])
        fallback["desc"] = "未知动作「%s」，按取放流程校验" % action
        return fallback
    return spec


def required_features(action: str) -> tuple:
    """该动作必须出现的特征名。"""
    return tuple(get_logic(action)["required"])


def action_name(action: str) -> str:
    return get_logic(action)["name"]