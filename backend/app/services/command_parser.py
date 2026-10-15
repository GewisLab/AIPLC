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
}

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

可选动作只有这五个：
- robot_on      启动/开启/让机器人开始运行
- robot_off     停止/关闭/急停机器人
- gripper_close 夹爪闭合/夹紧/抓取
- gripper_open  夹爪张开/松开/放下
- query         查询/查看当前状态、温度、电压、电流等数据

注意：
- 语义要灵活。"那台机器赶紧停下来吧" 属于 robot_off
- "让爪子松开一点" 属于 gripper_open
- 如果只是问"现在什么情况"、"多少度"，属于 query，不要当成动作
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
      2. 查询类优先判定（避免"看看机器人是否停了"里的"停止"被当成动作）
      3. 最长匹配优先（"停止机器人" 优先于 "停止"）
    """
    t = normalize(text)
    if not t:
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

    # ---------- 主路径：大模型 ----------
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
    return {
        "action": action,
        "confidence": 0.6 if action != "unknown" else 0.0,
        "reason": ("大模型不可用，已用关键词规则兜底"
                   if not ok else "大模型输出异常，用关键词规则兜底"),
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