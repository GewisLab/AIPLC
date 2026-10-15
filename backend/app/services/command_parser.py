"""
中文指令解析 —— 把操作员说的中文翻译成设备动作

【为什么需要这个】
比赛现场评委往往直接说「把机器人停下来」「夹爪夹紧一点」这类自然语言，
而不是点按钮。我们要把这些话变成具体的设备动作，
并且要能抗住说法差异（夹紧/夹住/闭合、松开/张开/打开……）。

【技术方案】
jieba 中文分词 + 关键词模糊匹配，不依赖大模型，现场离线可用、响应快。
如果要更智能，可以把这里的规则表换成大模型 prompt（见 prompts/ 目录）。

支持的指令示例：
  "启动机器人"   "把机器人开起来"    "机器人开机"     → 启动
  "停止机器人"   "机器人停下"       "关掉机器人"     → 停止
  "夹爪闭合"     "夹爪夹紧"         "夹子合上"       → 闭合
  "夹爪张开"     "夹爪松开"         "夹子打开"       → 张开
  "紧急停止"     "急停"             "赶紧停"         → 停止
  "查看状态"     "现在什么情况"     "读一下数据"     → 查询
"""

import re
from typing import Optional

# 动作关键词表：把同义说法归到同一个动作上
#结构：动作名 -> 关键词列表（包含即命中，取最长匹配）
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
        "夹爪闭合", "夹紧", "夹住", "合上", "闭合",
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

# 查询类指令（不动作，只返回状态）
QUERY_KEYWORDS = [
    "查看状态", "现在什么情况", "读一下数据", "看看数据", "状态如何",
    "怎么样", "什么状态", "查询", "读取", "看一下", "多少度",
]


def normalize(text: str) -> str:
    """
    文本归一化：去掉空格、统一大小写、加标点，方便匹配。

    「启 动 机 器 人。」→「启动机器人」
    「 START 机器人 」→ 「start机器人」
    """
    if not text:
        return ""
    # 去掉所有空白字符（中英文）
    t = re.sub(r"\s+", "", text)
    # 转小写，匹配英文指令
    t = t.lower()
    # 去掉常见标点
    t = re.sub(r"[，。！？、；：,.!?;:\"'“”‘’]", "", t)
    return t


def match_action(text: str) -> Optional[str]:
    """
    从中文指令里识别出动作。

    参数：
        text : 用户输入，如「把机器人停下来」
    返回  ：动作名（robot_on / robot_off / gripper_close / gripper_open /
              query / unknown）
    """
    t = normalize(text)
    if not t:
        return "unknown"

    # 先判断是不是查询（查询要优先，因为「看看机器人是否停了」里含「停止」）
    for kw in QUERY_KEYWORDS:
        if kw in t:
            return "query"

    # 找所有命中的关键词，取「最长匹配」优先。
    # 这样「停止机器人」会优先于「停止」，语义更准确。
    best_action = None
    best_len = 0
    for action, kws in ACTION_KEYWORDS.items():
        for kw in kws:
            kw_n = normalize(kw)
            if kw_n and kw_n in t and len(kw_n) > best_len:
                best_action = action
                best_len = len(kw_n)

    return best_action or "unknown"


def explain_keywords() -> list:
    """
    返回关键词表，供前端展示「系统能听懂哪些说法」。
    """
    out = []
    for action, kws in ACTION_KEYWORDS.items():
        out.append({
            "action": action,
            "keywords": [k for k in kws if re.search(r"[\u4e00-\u9fff]", k)],
        })
    out.append({
        "action": "query",
        "keywords": [k for k in QUERY_KEYWORDS
                     if re.search(r"[\u4e00-\u9fff]", k)],
    })
    return out