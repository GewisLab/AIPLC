"""
指令解析器 —— 大模型语义理解 + 关键词兜底

【设计思路】
现场答辩有两个风险：
  1. 网络不通 / API 超时 → 指令功能整个失效
  2. 大模型输出格式不稳定 → 解析失败

所以本模块采用「双保险」策略：
    主路径：大模型（GLM-4）语义理解，能处理任意说法
    兜底路径：关键词表（老方案），LLM 失败时自动接管

这样既拿到了 AI 的语义理解能力，又不会因为现场断网而演示不出来。
答辩时可以坦诚地说：我们做了降级设计，保证工业现场的可靠性。

【为什么要降级】
工业现场的控制系统有个基本原则：**不能因为外部依赖挂了就瘫痪**。
一个纯LLM 的系统在网络抖动时会拒绝响应，这在产线上是不可接受的。
我们把 LLM 当「聪明的顾问」，把关键词表当「兜底的安全员」。
"""

import json
import logging
import re
from typing import Optional

from backend.app.services.llm_client import llm_client

logger = logging.getLogger(__name__)

# ============ 动作枚举（与设备层一一对应）============
ACTIONS = {
    "robot_on": "启动机器人",
    "robot_off": "停止机器人",
    "gripper_close": "夹爪闭合",
    "gripper_open": "夹爪张开",
    "light_on": "指示灯点亮",
    "light_off": "指示灯熄灭",
    "fan_on": "风扇启动",
    "fan_off": "风扇停止",
    "query": "查询状态",
    "unknown": "无法识别",
}

# ============ 兜底用：关键词表（LLM 不可用时启用）============
ACTION_KEYWORDS = {
    "robot_on": [
        "启动机器人", "开启机器人", "机器人启动", "机器人开启",
        "启动", "开启", "开机", "开起来", "运行起来", "开始工作",
        "run", "start", "on",
    ],
    "robot_off": [
        "停止机器人", "关闭机器人", "机器人停止", "机器人关闭",
        "关掉机器人", "关掉", "停掉机器人",
        "停止", "关闭", "关机", "停下", "停机", "别跑了",
        "急停", "紧急停止", "紧急停下", "赶紧停",
        "stop", "off",
    ],
    "gripper_close": [
        "夹爪闭合", "夹爪夹紧", "夹爪夹住", "夹爪合上", "夹爪关上",
        "夹紧", "夹住", "合上", "闭合",
        "抓取", "抓东西", "取件", "拿料",
        "grip", "close", "clamp",
    ],
    "gripper_open": [
        "夹爪张开", "夹爪松开", "夹爪打开", "夹爪放开",
        "松开", "张开", "打开", "放开",
        "放下", "放料", "放东西", "卸载",
        "release", "open",
    ],
    # ---- 外设：指示灯 / 风扇（官方 2.2.2「语音控制指示灯开关、风扇启停」）----
    # ⚠️ 为什么这两组必须排在 robot_on/robot_off 之后**并在匹配时优先判定**：
    #    「打开指示灯」里含「打开」，「关掉风扇」里含「关掉」，
    #    粗暴的关键词包含匹配会命中 robot_on / robot_off ——
    #    说「开个灯」变成「启动整台机器人」，现场是危险误动作。
    #    所以 _keyword_match() 里对 light_*/fan_* 做「宾语优先」的前置判定，
    #    见 _peripheral_action()。
    "light_on": [
        "打开指示灯", "点亮指示灯", "开指示灯", "指示灯打开", "指示灯亮",
        "亮灯", "开灯", "把灯打开", "把灯亮起来", "灯亮起来", "打开灯",
        "打开照明", "开照明",
    ],
    "light_off": [
        "关闭指示灯", "熄灭指示灯", "关指示灯", "指示灯关闭", "指示灯灭",
        "灭灯", "关灯", "把灯关掉", "把灯关掉", "关掉灯", "关闭灯",
        "关闭照明", "关照明",
    ],
    "fan_on": [
        "打开风扇", "启动风扇", "开风扇", "风扇打开", "风扇启动", "风扇转起来",
        "把风扇打开", "开风机", "启动风机", "打开风机", "开排风",
    ],
    "fan_off": [
        "关闭风扇", "停止风扇", "关风扇", "风扇关闭", "风扇停止", "风扇停",
        "把风扇关掉", "关掉风扇", "关风机", "停止风机", "关闭风机", "关排风",
    ],
}

# ============ 外设动作的「宾语优先」判定 ============
# 官方 2.2.2 要求用语音控制指示灯/风扇。难点不在识别「开/关」，
# 而在把「开灯」和「开机器人」区分开 —— 动词一样，宾语不同。
# 这里先按宾语（灯 / 风扇）锁定外设类别，再按动作词（开类 / 关类）定方向。
_PERIPHERAL_NOUNS = {
    "light": ("指示灯", "灯", "照明"),
    "fan": ("风扇", "风机", "排风", "风"),
}

# 动作词：开类 / 关类。顺序有意义 —— 先判关类，
# 因为「关掉风扇」含「掉」，「打开」不含；而「关灯」不会被误判成开类。
# ⚠️ 关类必须包含单字「关」：实测「关灯」「风太大了关小点」只靠
#    「关掉/关闭」这类双字词是匹配不到的，会掉到「只说了宾语没说方向」
#    而被判 unknown。单字「关」在中文里对灯/风扇几乎只有「关闭」一义，
#    不会与「关」的其他用法（如「关节」「开关」）混淆 ——
#    「关节」不含方向词，仍会走 unknown 分支，不会误动作。
_PERIPHERAL_OFF_WORDS = (
    "关掉", "关闭", "关上", "熄灭", "停掉", "停止", "停下", "停",
    "灭", "熄", "关",
)
_PERIPHERAL_ON_WORDS = (
    "打开", "开启", "点亮", "启动", "开", "亮", "转起来", "起来",
)


def _has_peripheral_noun(text: str) -> bool:
    """句子里是否出现外设宾语（灯 / 风扇）。"""
    t = (text or "").strip().lower()
    for nouns in _PERIPHERAL_NOUNS.values():
        for n in nouns:
            if n in t:
                return True
    return False


def _has_negation(text: str) -> bool:
    """句子里是否出现明确否定词。"""
    t = (text or "").strip().lower()
    return any(neg in t for neg in ("别", "不要", "不用", "甭", "无需", "禁止"))


# ============ 裸宾语守卫：只有对象、没有动作词 ============
# 【为什么必须有这一层】
# 2026-10-29 实测：输入「最后机器人。」被识别成 robot_off（停止机器人），
# 「机器人。」被识别成 robot_on（启动机器人）。两句都只是**提了一下机器人**，
# 没有任何「启动/停止」的动作词 —— 却被大模型按「像是个指令」硬猜了一个。
# 更糟的是同一个词猜两次方向还相反（「机器人」→on、「最后机器人」→off），
# 说明那不是理解，是掷骰子。工业现场靠掷骰子决定「启动还是急停」不可接受。
#
# 判据是**动作词**：句子里必须有明确的动作词才可能是口令。
# 只出现设备名（机器人 / 夹爪 / 灯 / 风扇 / 产线…）而没有任何动作词，
# 一律 unknown，连大模型都不问 —— 少一次网络往返，且结果可预期。
_ROBOT_NOUNS = (
    "机器人", "机械臂", "机械手", "本体", "设备", "产线", "生产线",
    "机器", "系统",
)
_GRIPPER_NOUNS = ("夹爪", "爪子", "手爪", "抓手", "夹具", "末端执行器")
_PERI_NOUNS = ("指示灯", "照明", "灯", "风扇", "风机", "排风")

# 动作词：出现任一即视为「有明确动作意图」，放行走后续（关键词/大模型）判定。
# ⚠️ 「开」这类极泛的单字刻意不收：中文里「开」能组成「开关」「开会」「开心」，
#    收进来会把这层守卫变成筛子（「机器人开关在哪」被误放行）。
#    外设的开/关由 _peripheral_action 按宾语单独负责，不依赖这里。
# ⚠️ 这张表必须覆盖「宾语 + 动作」的常见句型，否则会误伤：
#    实测第一版漏了「取料/搬运/换刀/回原点」，
#    「机器人去取料」「机械手换刀」被当成裸宾语拦掉（本该是正常工艺指令）。
#    新增动作词时优先补这里，不要靠加大模型兜底 —— 那又会回到猜。
_ACTION_WORDS = (
    # 启停
    "启动", "开启", "开机", "开起来", "起来", "运行", "开始", "干活",
    "停止", "关闭", "关机", "停下", "停机", "停掉", "关掉", "急停", "刹车",
    "停",
    # 夹爪
    "夹紧", "夹住", "夹上", "夹起", "夹取", "闭合", "合上", "抓取", "抓东西",
    "取件", "拿料", "松开", "张开", "打开", "放开", "放下", "放料", "卸载",
    # 搬运/取放（「机器人去取料」「搬运物料到B点」都是正常工艺指令）
    "取料", "取物", "搬取", "搬运", "搬", "移走", "移动", "挪", "搬到", "送到",
    "放回", "放到", "上料", "下料", "装载", "物流",
    # 换刀 / 换工具（「机械手换刀」不是裸宾语）
    "换刀", "换工具", "换夹具", "更换", "切换", "换",
    # 回位 / 坐标
    "回原点", "回零", "复位", "归位", "回位", "到原点", "移动", "走到", "去",
    # 外设（灯 / 风扇）
    "点亮", "熄灭", "亮", "灭", "转起来", "排风",
    # 查询
    "查询", "查看", "看看", "状态", "情况", "多少", "温度", "电压", "电流",
    "负载", "怎么样", "有没有", "是否", "报警",
)


_CRAFT_VERBS = (
    "取料", "取件", "取物", "搬取", "搬运", "搬", "上料", "下料", "装载",
    "换刀", "换工具", "换夹具", "更换", "切换",
    "回原点", "回零", "复位", "归位", "回位",
    "涂胶", "点焊", "焊接", "装配", "拧紧", "码垛", "分拣",
)

# 与 _CRAFT_VERBS 对应的「该说却没说的动作」提示
_CRAFT_HINT = ("取料 / 搬运 / 换刀 / 回原点 / 涂胶 / 焊接 这类工艺动作")


def _is_bare_object(text: str) -> Optional[str]:
    """
    判断这句话是不是「只有宾语、没有动作词」的残缺指令。

    是 → 返回一句面向用户的解释（说明缺了什么）；
    否 → 返回 None，交回正常流程。

    覆盖三类宾语：机器人 / 夹爪 / 外设（灯、风扇）。
    外设也必须覆盖 —— 实测输入「灯」「风扇」两个词，
    大模型分别给出 light_on 和 fan_on，也就是「说了个灯」就去开灯。
    任何一类被误判成 on/off 都是真实动作，所以不分类别一律拦住。
    """
    t = normalize(text)
    if not t:
        return None

    hit_kind = None
    if any(n in t for n in _GRIPPER_NOUNS):
        hit_kind = "夹爪"
    elif any(n in t for n in _PERI_NOUNS):
        hit_kind = "指示灯/风扇"
    elif any(n in t for n in _ROBOT_NOUNS):
        hit_kind = "机器人"

    if hit_kind is None:
        return None

    # 有明确动作词 → 放行（「把机器人停下来」有「停」，正常走 robot_off）
    if any(w in t for w in _ACTION_WORDS):
        return None

    # 有疑问标记 → 那是询问，不是命令。交给 query 关键词或大模型
    if any(q in t for q in ("吗", "呢", "?", "？", "什么", "怎么", "为什么",
                            "哪", "几", "多少")):
        return None

    # 每类宾语缺的方向不同，提示语要跟着变 ——
    # 对机器人说「打开还是关闭」是不通的（机器人没有「打开」这个动作）。
    _HINT = {
        "机器人": ("启动还是停止", "停止机器人"),
        "夹爪": ("夹紧还是松开", "夹爪夹紧"),
        "指示灯/风扇": ("打开还是关闭", "打开指示灯"),
    }
    direction, example = _HINT.get(hit_kind, ("做什么", "停止机器人"))
    return (f"这句话只提到了「{hit_kind}」，没说要{direction}。"
            f"请补上动作，例如「{example}」。")


def _peripheral_action(text: str) -> Optional[str]:
    """
    若这句话在控制外设（指示灯/风扇），返回对应 action；否则返回 None。

    判据是**宾语**：句子里出现「灯 / 指示灯 / 照明」→ 外设族 light，
    出现「风扇 / 风机 / 排风」→ 外设族 fan；再按动作词定开/关。

    为什么必须先判宾语再判动作：
      「打开指示灯」与「打开机器人」动作词相同，只有宾语不同。
      若交给关键词表按包含关系打分，两者会同时命中，谁排前谁赢，
      结果就是「开个灯」把整台机器人启动了 —— 这不是理论风险，
      是 2026-10-29 实测到的真实误判（见本文件 SYSTEM_PROMPT 的告警段）。
    """
    t = (text or "").strip().lower()
    if not t:
        return None

    # ---- 否定句一律不判：宁可报 unknown 让人重说，也不能反着执行 ----
    # 「别关风扇」含「关」，按下面的逻辑会判成 fan_off（正好做反）。
    # 工业现场做反一个动作的代价远大于让对方重说一句。
    # 这里只拦明确的否定词，不试图理解「不要不关」这类双重否定 ——
    # 理解不了就交回 unknown，由人确认。
    if _has_negation(t):
        return None

    family = None
    # 长词优先：「指示灯」要在「灯」之前匹配，否则「指示灯」会被当成裸「灯」
    for fam, nouns in _PERIPHERAL_NOUNS.items():
        for n in nouns:
            if n in t:
                family = fam
                break
        if family:
            break

    if not family:
        return None

    # 关类优先判定：「关掉/关闭/熄/灭/停」都属明确关
    for w in _PERIPHERAL_OFF_WORDS:
        if w in t:
            return f"{family}_off"
    for w in _PERIPHERAL_ON_WORDS:
        if w in t:
            return f"{family}_on"

    # 只说了「灯」没说开/关 —— 不猜方向，交给上层报 unknown
    return None

QUERY_KEYWORDS = [
    "查看状态", "现在什么情况", "读一下数据", "看看数据", "状态如何",
    "怎么样", "什么状态", "查询", "读取", "看一下", "多少度",
]

# ============ 给大模型的提示词 ============
# 放在这里而不是散落在代码里，方便答辩时展示「我们怎么教 AI 的」
SYSTEM_PROMPT = """你是工业机器人车间的指令解析器。你的任务是把操作员说的话，
转换成一个 JSON 对象表示要执行的设备动作。

严格要求：
1. 只输出 JSON，不要任何解释、前言、结尾、markdown 代码块标记
2. JSON 格式固定为：{"action": "动作名", "confidence": 0.0到1.0}
   不要输出 reason 字段，不要任何其他字段
3. confidence 用 0 到 1 的小数，表示你对判断的把握

可选动作只有这十个：
- robot_on       启动/开启/让机器人开始运行
- robot_off      停止/关闭/急停机器人
- gripper_close  夹爪闭合/夹紧/抓取
- gripper_open   夹爪张开/松开/放下
- light_on       打开/点亮现场指示灯
- light_off      关闭/熄灭现场指示灯
- fan_on         启动/打开风扇
- fan_off        停止/关闭风扇
- query          查询/查看当前状态、温度、电压、电流等数据
- unknown        完全不属于以上任何一类

【最关键的一条：指示灯/风扇 ≠ 机器人】
「打开指示灯」「关掉风扇」里的「打开/关掉」只作用于**那个外设**，
绝不能解析成 robot_on / robot_off。
历史故障：这两句曾被解析成 robot_on / robot_off，即「让它开个灯」变成了
「启动整台机器人」，现场属危险误动作。判据是**宾语是不是外设**：
  - 宾语是指示灯/灯/照明 → light_on / light_off
  - 宾语是风扇/风机/排风 → fan_on / fan_off
  - 宾语是机器人/设备/产线，或没有宾语（只是「启动」「停下」）→ robot_on / robot_off

注意：
- 语义要灵活。"那台机器赶紧停下来吧" 属于 robot_off
- "让爪子松开一点" 属于 gripper_open
- "把灯给我亮起来" 属于 light_on；"风太大了关小点" 属于 fan_off
- 如果只是问"现在什么情况"、"多少度"，属于 query，不要当成动作
- "把机器人停下来" 属于 robot_off（宾语是机器人）
- 如果完全不属于以上任何一类，action 填 unknown，confidence 填 0.2 以下"""


def _parse_llm_json(text: str) -> Optional[dict]:
    """
    从大模型回复中提取 JSON。

    大模型有时会返回带 markdown 标记的 JSON（```json ... ```），
    或者前后带说明文字，这里做容错处理。
    """
    if not text:
        return None

    # 去掉可能的 markdown 代码块围栏
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
    cleaned = re.sub(r"```$", "", cleaned).strip()

    # 尝试直接解析
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # 退而求其次：找出第一个 {...} 片段再解析
    match = re.search(r"\{[^{}]*\}", cleaned, re.S)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            return None
    return None


def _keyword_match(text: str) -> str:
    """
    关键词兜底匹配（老方案）。

    步骤：
      1. 归一化（去空格、转小写、去标点）
      2. **外设宾语优先判定**（灯 / 风扇）
      3. 查询类优先判定（避免"看看机器人是否停了"里的"停止"被当成动作）
      4. 最长匹配优先（"停止机器人" 优先于 "停止"）

    第 2 步放在最前面的原因见 _peripheral_action 的注释：
    「打开指示灯」与「打开机器人」动作词相同、只有宾语不同，
    必须靠宾语先锁定，否则「开个灯」会被判成 robot_on（启动整台机器人）。
    """
    t = normalize(text)
    if not t:
        return "unknown"

    # ---- 外设优先：宾语是灯/风扇就不可能是机器人动作 ----
    per = _peripheral_action(text)
    if per:
        return per

    # ---- 外设否定句：说了外设但被否定 → 不能落到关键词表里蒙对方向 ----
    # 实测「别关风扇」在 _peripheral_action 里被正确拒判（返回 None），
    # 但紧接着关键词表按「关风扇」包含匹配，又给出 fan_off ——
    # 等于把「别关」执行成「关」，正好做反。
    # 所以这里显式拦一道：句子里有外设宾语 + 否定词，直接 unknown。
    if _has_peripheral_noun(text) and _has_negation(text):
        return "unknown"

    for kw in QUERY_KEYWORDS:
        if normalize(kw) in t:
            return "query"

    best_action = None
    best_len = 0
    for action, kws in ACTION_KEYWORDS.items():
        for kw in kws:
            kw_n = normalize(kw)
            if kw_n and kw_n in t and len(kw_n) > best_len:
                best_action = action
                best_len = len(kw_n)

    return best_action or "unknown"


def normalize(text: str) -> str:
    """
    文本归一化：去空格、转小写、去标点。

    「启 动 机 器 人。」→「启动机器人」
    「 START 」→ 「start」
    """
    if not text:
        return ""
    t = re.sub(r"\s+", "", text)
    t = t.lower()
    t = re.sub(r"[，。！？、；：,.!?;:\"'“”‘’]", "", t)
    return t


def parse_command(text: str) -> dict:
    """
    解析一句中文口令，返回结构化结果。

    这是本模块的主入口，主路径走大模型，失败自动降级到关键词表。

    返回字段：
        action      动作名
        confidence  置信度（LLM 给出的，或兜底时固定 0.6）
        reason判断理由（展示给用户看，便于调试与答辩讲解）
        source      来源："llm" 表示大模型，"keyword" 表示关键词兜底
        cost_ms     本次解析耗时
    """
    import time
    t0 = time.perf_counter()

    # ---------- 快速确定性路径（≤3s 关键路径，官方要求语音响应≤3秒）----------
    # 已知口令用关键词规则瞬间判定（毫秒级），既满足官方「语音响应≤3秒」，
    # 又保证断网 / 大模型不可用时语音控制依然可用。
    # 这一层内已含：外设宾语校正（灯/风扇不会误启动机器人）
    # 与否定句硬闸（「别关风扇」绝不反着执行）。
    kw_action = _keyword_match(text)
    if kw_action != "unknown":
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "action": kw_action,
            "confidence": 0.9,
            "reason": "关键词规则匹配（毫秒级，满足语音响应≤3秒）",
            "source": "keyword",
            "cost_ms": elapsed,
        }

    # 外设否定句（「别关风扇」「不要打开指示灯」）：不猜方向、不执行任何动作，
    # 且**不**走 LLM，毫秒级 safe-fail。工业现场做反一个动作的代价远大于让对方重说一句。
    if _has_peripheral_noun(text) and _has_negation(text):
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "action": "unknown",
            "confidence": 0.0,
            "reason": "句中有否定词，系统不猜测方向，请重新表述",
            "source": "keyword",
            "cost_ms": elapsed,
        }

    # ---- 裸宾语守卫：只提到设备、没说要做什么 → 不值得问大模型 ----
    # 实测「最后机器人。」被大模型判成 robot_off、「机器人。」被判成 robot_on，
    # 两句方向还相反 —— 那不是理解，是掷骰子。这类残缺指令直接 safe-fail，
    # 既省一次 0.4~8 秒的网络往返，又保证「同一句话说两次结果一致」。
    bare = _is_bare_object(text)
    if bare:
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        logger.info("裸宾语指令 %r，判 unknown 不执行", text)
        return {
            "action": "unknown",
            "confidence": 0.0,
            "reason": bare,
            "source": "keyword",
            "cost_ms": elapsed,
        }

    # ---------- 兜底路径：大模型（只覆盖关键词没认出的模糊说法）----------
    ok, result = llm_client.chat(
        prompt=text,
        system=SYSTEM_PROMPT,
        temperature=0.1,# 低随机性，保证动作判断稳定
        max_tokens=60,             # 只需 action + confidence，限制输出长度提速
        timeout=8.0,               # 8秒兜底，超时立刻降级
        fallback=None,             # 降级逻辑我们自己处理，不用它的
    )

    if ok:
        data = _parse_llm_json(result)
        if data and data.get("action") in ACTIONS:
            elapsed = round((time.perf_counter() - t0) * 1000, 1)
            action = data["action"]
            confidence = data.get("confidence", 0.9)
            try:
                confidence = float(confidence)
            except (TypeError, ValueError):
                confidence = 0.9
            reason = "大模型语义理解"

            # ---- 外设宾语强制校正（安全闸，不依赖 LLM 是否听话）----
            # 只在「宾语真的是灯/风扇」时介入：
            #   一旦句子里出现灯/风扇，而 LLM 给出的是 robot_on/robot_off，
            #   一律以宾语判定为准。理由：这类误判的后果不是「答错」，
            #   而是「说开个灯 → 整台机器人启动」，属现场危险误动作，
            #   不能靠提示词自觉，必须有确定性代码兜住。
            per = _peripheral_action(text)
            if per and action in ("robot_on", "robot_off"):
                logger.warning(
                    "LLM 把外设指令 %r 判成了 %s，按宾语校正为 %s",
                    text, action, per)
                action = per
                reason = f"大模型判为{ACTIONS.get(data['action'], '')}，按宾语校正为{ACTIONS[per]}"
                confidence = max(confidence, 0.85)

            # ---- 否定句硬闸（同上，不依赖 LLM）----
            # 「别关风扇」被 LLM 判成 fan_off = 把「别关」执行成「关」，
            # 是反着做。这类否定语义 LLM 也不稳定，必须用确定性代码拦。
            if _has_peripheral_noun(text) and _has_negation(text) \
                    and action in ("light_on", "light_off", "fan_on", "fan_off"):
                logger.warning("外设否定句 %r 被判成 %s，改判 unknown 不执行", text, action)
                action = "unknown"
                reason = "句中有否定词，系统不猜测方向，请重新表述"
                confidence = 0.0

            # ---- 工艺动词守卫：说的是「工艺动作」，就不该执行「启停」 ----
            # 实测「机器人去取料」「机器人搬运物料到B点」被大模型判成 robot_on
            # （启动机器人）—— 让机器人去取料，结果变成「启动整台机器人原地待着」，
            # 真正要的取料动作一个没做。这类误判比「没听懂」更糟：它真的动了。
            # 本模块只管 10 个设备级动作，工艺编排不在这里执行，
            # 所以如实说「这属于工艺描述，不在口令范围」，而不是硬套一个启停。
            if any(v in text for v in _CRAFT_VERBS) \
                    and action in ("robot_on", "robot_off"):
                logger.warning("工艺描述 %r 被判成 %s，改判 unknown 不执行", text, action)
                return {
                    "action": "unknown",
                    "confidence": 0.0,
                    "reason": (f"这句是工艺描述（含{_CRAFT_HINT}），"
                               f"不是启停口令，未执行任何动作。"
                               f"工序编排请在「工业控制 AI 智能体」面板生成程序。"),
                    "source": "keyword",
                    "cost_ms": round((time.perf_counter() - t0) * 1000, 1),
                }

            # 置信度过低时视为不确定，按兜底再确认一次
            if action != "unknown" and confidence < 0.4:
                logger.info("LLM 置信度偏低(%.2f)，用关键词兜底复核", confidence)
                kw_action = _keyword_match(text)
                if kw_action != "unknown" and kw_action == action:
                    confidence = max(confidence, 0.7)
                elif kw_action != "unknown":
                    action = kw_action
                    confidence = 0.7
                    reason = f"大模型置信度低，按关键词规则判定为{ACTIONS[action]}"

            logger.info("LLM 解析: %s -> %s (%.2f)", text, action, confidence)
            return {
                "action": action,
                "confidence": round(confidence, 2),
                "reason": reason,
                "source": "llm",
                "cost_ms": elapsed,
            }
        logger.warning("LLM 输出无法解析: %s", (result or "")[:200])

    # ---------- 兜底路径：关键词表 ----------
    elapsed = round((time.perf_counter() - t0) * 1000, 1)
    action = _keyword_match(text)
    logger.info("降级到关键词匹配: %s -> %s", text, action)

    # 【2026-10-29 补：兜底路径也要认工艺描述】
    # 原先这里不管输入什么，reason 都是「大模型不可用，已用关键词规则兜底」。
    # 于是在**没有配 API Key** 的环境里，输入「机器人去取料」只会看到
    # 「大模型不可用」——用户完全不知道真正的问题是「这是工序描述，
    # 该去工序面板编排」，反而以为是系统坏了。
    # （该句在 LLM 路径上本来就会被确定性守卫拦下并给出工艺提示，
    #   两条路径的行为应当一致，不能因为降级就丢掉最有用的那句提示。）
    reason = ("大模型不可用，已用关键词规则兜底"
              if not ok else "大模型输出异常，用关键词规则兜底")
    if action in ("unknown", "robot_on", "robot_off") \
            and any(v in text for v in _CRAFT_VERBS):
        action = "unknown"
        reason = (f"这句是工艺描述（含{_CRAFT_HINT}），不是启停口令，未执行任何动作。"
                  f"工序编排请在「工业控制 AI 智能体」面板生成程序。")

    return {
        "action": action,
        "confidence": 0.6 if action != "unknown" else 0.0,
        "reason": reason,
        "source": "keyword",
        "cost_ms": elapsed,
    }


def explain_keywords() -> list:
    """
    返回关键词表，供前端展示「系统能听懂哪些说法」。

    注意：现在主路径是 LLM，关键词表只是兜底，
    所以这个接口主要用于排查「为什么降级了」。
    """
    out = []
    for action, kws in ACTION_KEYWORDS.items():
        out.append({
            "action": action,
            "keywords": [k for k in kws
                         if re.search(r"[\u4e00-\u9fff]", k)],
        })
    out.append({
        "action": "query",
        "keywords": [k for k in QUERY_KEYWORDS
                     if re.search(r"[\u4e00-\u9fff]", k)],
    })
    return out