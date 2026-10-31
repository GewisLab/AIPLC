"""
工业控制 AI 智能体 —— 从自然语言到可执行程序的三层流水线

【模块拆分说明】
本文件只保留流水线编排（IndustrialAgent 与模块级单例 agent）。
型号数据在 agent_catalog.py，生成与校验在 ladder.py。

为保持既有导入路径不变（外部模块与测试一直从本模块导入
PLC_DIALECTS / LadderGenerator / agent 等符号），此处显式再导出它们。
新代码建议直接从 agent_catalog / ladder 导入，语义更清晰。

【三层流水线】
    第 1 层  意图理解  GLM-4 把中文需求解析成结构化「工艺参数」
    第 2 层  安全校验  参数越界/危险组合一律拦截，这是工业场景的底线
    第 3 层  代码生成  按目标 PLC 语法生成梯形图/指令表，并做语法校验

【为什么必须有三层，不能只有大模型】
工业控制的下游是真实设备。大模型可能：
    - 把「温度 80 度」理解成「温度 8度」（小数点丢失）
    - 生成语法不合法的 PLC 代码
    - 在参数越界时照样下发（比如要求电机转 5000 转，额定 3000）
所以我们**永远不把大模型的输出直接当代码用**，
必须经过安全校验和语法校验两道关。这是答辩时的重要加分点。

【大模型不可用怎么办】
沿用 command_parser 的双保险范式：
    主路径 GLM-4 语义理解（能处理任意说法）
    兜底 关键词抽取（老方案，LLM 失败时自动接管，毫秒级响应）
工业现场不能因为断网就瘫痪，这是原则问题。
"""

import json
import logging
import re
import threading
import time
from typing import Any, Optional

from backend.app.services.agent_catalog import (
    ACTION_SYNONYMS,
    ACTIONS,
    AGENT_SYSTEM_PROMPT,
    DEFAULT_PLC,
    DEFAULT_ROBOT,
    PLC_DIALECTS,
    ROBOT_MODELS,
    SAFETY_RULES,
)
from backend.app.services.ladder import (
    LadderGenerator,
    LadderValidator,
    _fmt_params,
    _gen_tool_change,
)
from backend.app.services.llm_client import llm_client
from backend.app.services.result_store import ResultStore

logger = logging.getLogger(__name__)

# 兼容既有导入路径：外部模块与测试仍从本模块导入这些符号
__all__ = [
    "ACTION_SYNONYMS",
    "ACTIONS",
    "AGENT_SYSTEM_PROMPT",
    "DEFAULT_PLC",
    "DEFAULT_ROBOT",
    "PLC_DIALECTS",
    "ROBOT_MODELS",
    "SAFETY_RULES",
    "IndustrialAgent",
    "LadderGenerator",
    "LadderValidator",
    "agent",
]

# ============================================================
# 规范渲染器型号映射（renderers/registry.MODELS）
# ------------------------------------------------------------
# 自然语言 → 程序生成分为两路：
#   1) 规范型号（4 PLC × 5 机器人 = 9 款）：走新建渲染器，
#      输出与 Modbus 地址表对齐、可导入厂家软件（GX Works3 / TIA /
#      RobotStudio / OrangeEdit / ROBOGUIDE…）直接编译的程序；
#   2) 其余旧型号：保持 LadderGenerator 兼容行为，不破坏既有链路。
#
# PLC 键两边已一致（siemens_s7_1200 / siemens_s7_1500 /
# mitsubishi_fx5u / inovance_h3u）；机器人键需重映射，
# 因为旧 ROBOT_MODELS 用 abb_irb2600_12_185 / kuka_kr_agilus /
# efort_estar，而新 MODELS 用 abb_irb2600 / kuka_kr6 / efort_er6a_c10。
_ROBOT_SPEC_MAP = {
    "abb_irb2600_12_185": "abb_irb2600",
    "kuka_kr_agilus": "kuka_kr6",
    "efort_estar": "efort_er6a_c10",
}
# 校验器族 → 展示用语言名（填到前端机器人程序标题）
_LANG_LABEL = {
    "fx5u_il": "IL", "h3u_il": "IL", "scl": "SCL",
    "rapid": "RAPID", "krl": "KRL", "tp": "TP", "efort": "VOC",
}


# ============================================================
# 工艺语义判定
# ============================================================
# 【为什么需要这个函数】
# agent_catalog.ACTION_SYNONYMS 里没有「搬运」这个常用词，
# 于是「搬运500g物料从工位A到工位B」命中 0 次，被兜底成 move，
# 渲染出来就是「Home→目标点→Home」三步，与实际要的取放流程不符。
# 这里用「同时出现取料侧 + 放料侧」的语义特征把它判回 pick_place。
_PICK_SIDE = ("取料", "工位A", "A工位", "抓取", "取件", "上料", "吸取", "夹取")
_PLACE_SIDE = ("放料", "工位B", "B工位", "放置", "放件", "下料", "放到", "摆到")


def _looks_like_pickplace(text: str) -> bool:
    """
    判断文本是否描述「从一个位置取、放到另一个位置」的取放/搬运工艺。

    条件：取料侧关键词 + 放料侧关键词同时出现，
    或出现「搬运/移载/转序」这类明确的取放语义词。
    """
    has_pick = any(w in text for w in _PICK_SIDE)
    has_place = any(w in text for w in _PLACE_SIDE)
    if has_pick and has_place:
        return True
    # 以下任一明确取放语义词出现即为取放/搬运（2026-10-29 补：
    # 原表只有「搬运」没有「搬取」，导致「搬取物料」落空被兜底成 move）。
    if any(w in text for w in ("搬运", "移载", "转序", "转运", "上料到下料",
                               "搬取", "取放", "上下料", "物料装卸",
                               "装卸物料", "物料搬运", "取物料", "搬物料")):
        return True
    # 「搬运动词 + 物料」组合（如「搬取物料」「取走物料」）在语义上就是取放，
    # 即使没出现「搬运」整词也应判为 pick_place，否则会兜底成 move。
    if "物料" in text and any(v in text for v in ("搬", "取", "拿", "夹", "吸", "卸")):
        return True
    return False


# ============================================================
# 换刀工艺判定
# ============================================================
# 【为什么需要单独判】
# ACTION_SYNONYMS 是**字面子串**匹配，用户实际说的
# 「更换2号工具」「换2号刀」「换成3号夹具」中间都插了具体工具号，
# 「更换工具」「换刀」这些整词一个都匹配不上，结果兜底成 move，
# 生成一段「Home→目标点→Home」的点位程序，完全没有换刀动作。
# 这里用「换/更换/切换 + 工具/刀/夹具」分离匹配，允许中间插工具号。
_TOOL_VERB = ("更换", "换", "切换", "快换", "替换", "装上", "卸下")
# 【2026-10-29 补】原名词表缺「机器人/机械臂」，导致「更换机器人」找不到工具名词
# 被兜底成 move。现场口语里「换机器人」通常指换末端执行器（单工位演示没有真换整机），
# 加进来后「更换机器人/换机械臂」能正确判为 tool_change。
_TOOL_NOUN = ("工具", "刀", "夹具", "末端执行器", "手爪", "快换盘",
              "机械手", "机器人", "机械臂")


def _io_map_for(plc_id: str, action: str) -> dict:
    """
    规范渲染链路也要产出 IO 分配表（前端「IO 映射」面板的数据源）。

    原实现只有旧的 LadderGenerator 分支才填 io_map，规范型号走
    `_generate_spec` 时该字段恒为空 `{}`，前端面板整块空白，
    `test_logic_check.py` 的 `io_map["count"]` 直接 KeyError。
    这里复用与逻辑校验同一份 `standard_io_map`，保证两侧地址一致。
    """
    try:
        from backend.app.services.logic_validator import standard_io_map
        return standard_io_map(plc=plc_id, action=action).to_dict()
    except Exception:      # 地址表不可用时不应拖垮整条生成链路
        return {}


def _looks_like_tool_change(text: str) -> bool:
    """
    判断是否为换刀/换末端工具工艺。

    允许动词与名词之间插入工具号：「更换2号工具」「换3号刀」。
    """
    for v in _TOOL_VERB:
        if v not in text:
            continue
        for n in _TOOL_NOUN:
            if n not in text:
                continue
            # 动词必须在名词之前，且中间只隔工具号/修饰词
            iv, iN = text.find(v), text.find(n)
            if iv < iN and len(text[iv + len(v):iN]) <= 6:
                return True
    # 「末端工具」「快换盘」这类无需动词也明确是换刀场景
    return any(w in text for w in ("末端工具", "快换盘", "工具快换"))


# ============================================================
# 参数 → 安全码（越界时报告里给对应的语义化错误码）
# ============================================================
# 原先的映射是「x/y/z 之外一律 ACC_LIMIT」，于是抬升高度偏小
# 被报成「加速度不得过大」，现场照着改会改错参数。
_PARAM_SAFETY_CODE = {
    "speed":   "SPEED_LIMIT",
    "acc":     "ACC_LIMIT",
    "grip_f":  "GRIP_FORCE_LIMIT",
    "x":       "COORD_OUT_OF_WORKSPACE",
    "y":       "COORD_OUT_OF_WORKSPACE",
    "z":       "COORD_OUT_OF_WORKSPACE",
    "height":  "HEIGHT_LIMIT",
    "tool_id": "TOOL_ID_LIMIT",
    "amount":  "GLUE_AMOUNT_LIMIT",
    "width":   "GLUE_WIDTH_LIMIT",
    "current": "WELD_CURRENT_LIMIT",
    "time":    "WELD_TIME_LIMIT",
    "radius":  "RADIUS_LIMIT",
}


# ============================================================
# 七、智能体主服务
# ============================================================

class IndustrialAgent:
    """
    工业控制 AI 智能体（单例）。

    三步走：
        parse()    自然语言 → 结构化工艺参数（GLM-4 + 关键词兜底）
        validate() 安全校验（越界拦截）
        generate() 生成 PLC 程序 + 机器人指令 + 语法校验
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self._stats = {
            "parse_total": 0,
            "parse_llm": 0,
            "parse_keyword": 0,
            "generate_total": 0,
            "blocked_total": 0,
            "validate_pass": 0,
        }
        # 后台大模型解析暂存，供前端轮询
        #
        # 【2026-10-27 改造：单槽位 → 多槽位】
        # 原来只有一个 self._last_parse，新问题会覆盖旧问题的解析结果，
        # 导致前一个任务的轮询永远拿不到结果。
        # 现在每次请求分配独立 job_id，结果互不干扰。
        # 详见 backend/app/services/result_store.py 的模块说明。
        self._parse_store = ResultStore(ttl=60.0, max_slots=32)
        self._ai_lock = threading.Lock()
        self._llm_semaphore = threading.Semaphore(1)
        self._initialized = True
        logger.info("工业智能体初始化完成，支持 PLC %d 款、机器人 %d 款",
                    len(PLC_DIALECTS), len(ROBOT_MODELS))

    # ---------- 第一步：意图理解 ----------

    def parse(self, text: str) -> dict:
        """
        把中文工艺需求解析成结构化参数。

        主路径 GLM-4，兜底关键词抽取。
        """
        t0 = time.perf_counter()
        self._stats["parse_total"] += 1

        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "需求描述不能为空"}

        result = self._parse_with_llm(text)
        if result is None:
            result = self._parse_with_keywords(text)
            result["source"] = "keyword"
            self._stats["parse_keyword"] += 1
        else:
            result["source"] = "llm"
            self._stats["parse_llm"] += 1

        result["cost_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return result

    def _parse_with_llm(self, text: str) -> Optional[dict]:
        """用大模型解析。失败返回 None，交给兜底。"""
        ok, content = llm_client.chat(
            f"工艺需求：{text}",
            system=AGENT_SYSTEM_PROMPT,
            temperature=0.1,
            max_tokens=300,
            timeout=10.0,
        )
        if not ok or not content:
            return None

        # 提取 JSON（模型可能带markdown 包裹）
        content = content.strip()
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None

        action = data.get("action", "")
        if action not in ACTIONS:
            return None

        # 【2026-10-29 补：别让大模型替残缺输入硬挑一个工艺】
        # AGENT_SYSTEM_PROMPT 只列了 6 个工艺动作、没有 unknown 这个出口，
        # 等于逼模型「必须选一个」。实测输入「最后机器人。」「机器人」
        # 都被判成 move（移动）—— 于是界面又出现「输入什么都生成移动」的观感，
        # 与用户早先反馈的伪硬编码是同一症状。
        # 这里用与口令解析器同一套「裸宾语」判据（只提对象、无动作词）否决它：
        # 宁可回「识别不到」，也不产出这段猜出来的程序。
        from backend.app.services.command_parser import _is_bare_object
        bare = _is_bare_object(text)
        if bare:
            logger.info("大模型把残缺描述 %r 判成 %s，按裸宾语规则否决",
                        text, action)
            return None

        params = data.get("params", {}) or {}
        # 强制转数字，剔除非法值
        clean: dict[str, Any] = {}
        for k, v in params.items():
            try:
                clean[k] = float(v) if isinstance(v, str) else v
            except (TypeError, ValueError):
                continue

        return {
            "ok": True,
            "action": action,
            "action_name": ACTIONS[action]["name"],
            "params": clean,
            "confidence": float(data.get("confidence", 0.8)),
        }

    def _parse_with_keywords(self, text: str) -> dict:
        """
        关键词兜底抽取。

        即使大模型完全不可用，也能解析基本需求——
        工业现场不能因为断网就瘫痪（始终返回结构化结果、不崩）。

        【认不出就诚实报「识别不到」】
        逐词打分后仍无命中、且非搬运/换刀复合工艺时，不再兜底成 "move"——
        硬塞一个「移动」假动作既误导现场、也像硬编码。
        改为返回 ok=False / action="unknown" / action_name="识别不到"，
        由上层（run/parse）决定是否交大模型后台纠正。

        【优先级：复合工艺先判】
        「搬运A到B」同时含「取」与「放」两侧语义，
        逐词命中数打分会把动作撕成 pick 或 place（取料/放料各命中一次），
        都不是用户要的完整取放流程。所以先判复合工艺，命中就不再做单词打分。
        """
        if _looks_like_pickplace(text):
            # 参数用 pick 的规则抽取（含 speed/acc/grip_f/height），
            # 不能用 move 的规则——move 只有 x/y/z，会把「高度提升15mm」
            # 错分到 x 上，且没有 height 导致抬升高度丢失。
            params = self._extract_numbers(text, "pick")
            # 「500g」是负载不是速度，从 speed 里剔除，避免 500 被当成速度
            m_g = re.search(r'(\d+(?:\.\d+)?)\s*g(?![a-zA-Z])', text)
            if m_g:
                g = float(m_g.group(1))
                if params.get("speed") == g:
                    params.pop("speed", None)
            return {
                "ok": True,
                "action": "pick_place",
                "action_name": "取放/搬运",
                "params": params,
                "confidence": 0.75,
                "note": "识别为取放/搬运复合工艺",
            }

        action = None
        best_hits = 0
        for act, words in ACTION_SYNONYMS.items():
            hits = sum(1 for w in words if w in text)
            if hits > best_hits:
                best_hits = hits
                action = act

        # 换刀工艺优先于单词打分：字面表匹配不到「更换2号工具」这类说法，
        # 会被兜底成 move，丢掉整个换刀流程。
        if _looks_like_tool_change(text):
            action = "tool_change"
            best_hits = max(best_hits, 1)

        # 【2026-10-29 复核：不再用 move 兜底】
        # 认不出就诚实报「识别不到」，绝不硬塞一个「移动」假动作——
        # 既误导现场、也像硬编码（用户实测无论输入什么都生成「移动」）。
        # auto 模式下后台 LLM 仍在跑，前端轮询拿到结果后会自行纠正。
        if action is None:
            return {
                "ok": False,
                "action": "unknown",
                "action_name": "识别不到",
                "params": {},
                "confidence": 0.0,
                "note": "关键词未匹配到任何工艺动作",
                "hint": ("支持：取件 / 放件 / 涂胶 / 点焊 / 移动 / 换刀；"
                         "搬运=取放，更换机器人=换末端工具"),
            }

        params = self._extract_numbers(text, action)

        return {
            "ok": True,
            "action": action,
            "action_name": ACTIONS.get(action, {}).get("name", action),
            "params": params,
            "confidence": 0.6 if best_hits else 0.4,
            "note": "关键词兜底解析（大模型未响应）",
        }

    @staticmethod
    def _extract_numbers(text: str, action: str) -> dict:
        """
        从文本里抽数字并映射到参数。

        【为什么不能按顺序对位】
        最初实现是「把抽到的数字按顺序对应到参数列表」，
        结果「速度 150 夹持力 45 抓取」里 45 被对到acc 上——错了。
        因为参数列表的顺序（speed/acc/grip_f）和用户说话顺序无关。

        正确做法：**按关键词就近匹配**。
        在文本里找「夹持力」，看它后面紧跟的数字是45，就认定
        grip_f=45。这样参数名和数值靠语义绑定，不靠位置。
        """
        spec = ACTIONS[action]["params"]
        params: dict[str, Any] = {}

        # 参数的别称→ 参数名。覆盖现场口语的各种说法。
        #
        # 【2026-10-29 修正：单字母别名会互相抢匹配】
        # 原表里 acc 带单字母 "a"、height 带 "h"、time 带 "t" 等，
        # 于是「高度提升15mm」中「高度」被当成加速度（a），15 落到 acc，
        # 导致 ACC_LIMIT 报警并把高度彻底丢失。
        # 规则：**中文关键词优先且必须放在前面，单字母别名只在
        # 「形如 x=300 / h=15」这类显式赋值里用**（见规则2），
        # 中文别名一律不收单字母。
        aliases = {
            "speed":   ["速度", "速率", "走速", "移动速度", "涂胶速度",
                        "焊接速度", "运行速度"],
            "acc":     ["加速度", "加速"],
            "grip_f":  ["夹持力", "夹力", "夹紧力", "抓力", "力度"],
            "height":  ["提升高度", "抬升高度", "高度提升", "高度抬升",
                        "高度", "抬升", "抬起", "提升"],
        "amount":  ["胶量", "用量", "剂量", "出胶量"],
        "width":   ["胶宽", "线宽", "宽度"],
        "current": ["焊接电流", "电流"],
        "time":    ["焊接时间", "时长", "时间"],
        "x":       ["x坐标", "x轴", "X坐标"],
        "y":       ["y坐标", "y轴", "Y坐标"],
        "z":       ["z坐标", "z轴", "Z坐标"],
        "radius":  ["圆弧半径", "半径"],
        "tool_id": ["工具号", "刀号", "几号工具", "第几号工具"],
        "shape":   ["轨迹形状", "形状", "轨迹"],
        }

        # 规则1：关键词 + 紧跟数字（就近匹配，最可靠）
        for pname, words in aliases.items():
            if pname not in spec:
                continue
            for w in words:
                # 匹配「关键词」后紧跟的数字，允许中间有空格
                m = re.search(
                    re.escape(w) + r"\s*[:：为到至]?\s*"
                    r"(\d+(?:\.\d+)?)", text)
                if m:
                    params[pname] = float(m.group(1))
                    break
                # 规则1b：关键词与数字被拆开的语序，如「高度提升15mm」
                # 「高度」在前、「提升」在中、数字在后，直接用「高度」+数字
                # 匹配不到（中间隔了「提升」），这里允许关键词后 6 个字内出现数字。
                m2 = re.search(
                    re.escape(w) + r"[^\d，。；,;]{0,6}?(\d+(?:\.\d+)?)", text)
                if m2:
                    params[pname] = float(m2.group(1))
                    break
            if pname in params:
                continue

        # 规则2：形如「x=300」的显式赋值
        #     ⚠️ 必须忽略大小写：用户写的是「X=300 Y=200 Z=100」，
        #     原正则只认小写 [xyz]，大写全漏，三个坐标于是落到
        #     兜底规则里按顺序对位，变成 speed=300/x=200/y=100 —— 全错位。
        for m in re.finditer(r"([xyzXYZ])\s*[:：=]\s*(-?\d+(?:\.\d+)?)",
                             text):
            pname = m.group(1).lower()
            if pname in spec:
                params[pname] = float(m.group(2))

        # 规则2a2：「X坐标300」这种键在前、数字在后的写法
        for m in re.finditer(r"([xyzXYZ])\s*坐标\s*[:：为=]?\s*(-?\d+(?:\.\d+)?)",
                             text):
            pname = m.group(1).lower()
            if pname in spec and pname not in params:
                params[pname] = float(m.group(2))

        # 规则2a：工具号是「数字在前、名词在后」的语序
        #     「更换2号工具」「换3号刀」「换成2号夹具」
        #     —— 「工具号」「刀号」这种名词在前的写法极少出现在口语里，
        #     只靠 aliases 基本抽不到，必须单独按「N号+工具名词」抽。
        if "tool_id" in spec and "tool_id" not in params:
            m = re.search(
                r"(\d+)\s*号\s*(?:工具|刀|夹具|末端执行器|手爪)", text)
            if m is None:
                # 「更换工具为 3 号」「工具换到 2」
                m = re.search(
                    r"(?:工具|刀|夹具)[^\d，。；,;]{0,4}(\d+)\s*号", text)
            if m:
                params["tool_id"] = float(m.group(1))

        # 规则2b：轨迹类型要把中文说法转成枚举值
        # 因为 shape 是字符串参数，程序里比对的是 "circle"/"line"，
        # 而用户说的是「圆形」「圆弧」，不转换就会走默认值 line。
        if "shape" in spec:
            if re.search(r"圆形|圆弧|圆周|绕圈|ring|circle", text, re.I):
                params["shape"] = "circle"
            else:
                params["shape"] = "line"

        # 规则3：兜底——没匹配到就按顺序对位（总比丢掉好）
        # 规则3：兜底——没匹配到才按顺序对位
        #     ⚠️ 原先只要 params 为空就按顺序对位，结果在
        #     「点焊作业，高度提升15mm」里，15 是**抬升高度**，
        #     却被塞给焊接速度（speed=15），既不真实又触发 SPEED_LIMIT。
        #     根因是：兜底只看「本动作的参数是否匹配到」，
        #     不看「这个数字前面有没有语义词已经声明了归属」。
        #     所以兜底前先把**已被任何语义词占用**的数字剔除
        #     （含本动作没有的参数，如 weld 没有 height 时的「高度提升」），
        #     剩下的无主数字才按顺序对位。
        if not params:
            all_words = [w for ws in aliases.values() for w in ws]
            free_nums = []
            for m in re.finditer(r"\d+(?:\.\d+)?", text):
                head = text[max(0, m.start() - 8):m.start()]
                if any(w in head for w in all_words):
                    continue        # 该数字归属已被语义词声明，跳过
                # 带「不属于速度」量纲的数字也跳过（mm / N / mL / A）
                tail = text[m.end():m.end() + 3]
                if re.match(r"\s*(mm|N\b|mL|A\b|g\b)", tail):
                    continue
                free_nums.append(float(m.group(0)))

            names = list(spec.keys())
            for i, num in enumerate(free_nums[:len(names)]):
                params[names[i]] = num

        return params

    # ---------- 第二步：安全校验 ----------

    def validate(self, action: str, params: dict) -> dict:
        """
        安全校验：把参数卡在工艺上下限内。

        策略：**越界不直接放行，而是钳制到安全值并标记**。
        之所以不硬拒绝，是因为现场操作员打错一个数就整条线停掉不现实；
        但必须让界面明确显示「这个值被改过了」。
        """
        spec = ACTIONS.get(action)
        if spec is None:
            # pick_place（取放/搬运）是复合工艺，不在 ACTIONS 里——
            # 它由 pick 与 place 拼成，参数用 pick 的规格（含 height/grip_f）。
            if action == "pick_place":
                spec = ACTIONS["pick"]
            else:
                return {
                    "passed": False,
                    "level": "ERROR",
                    "message": f"未知动作：{action}",
                    "violations": [],
                    "params": dict(params),
                }

        violations: list[dict] = []
        safe: dict[str, Any] = {}
        clamped = 0

        for pname, pspec in spec["params"].items():
            # 字符串型参数（如涂胶轨迹类型 line/circle）不参与数值比较，
            # 只校验是否在允许的取值范围内
            if pspec.get("is_str"):
                allowed = pspec.get("options", [])
                val = params.get(pname, pspec["default"])
                if allowed and val not in allowed:
                    violations.append({
                        "code": "ACTION_MISMATCH",
                        "param": pname,
                        "label": pspec["label"],
                        "raw": val,
                        "message": (f"{pspec['label']} 取值 {val} 不合法，"
                                    f"允许 {allowed}，已用默认值 "
                                    f"{pspec['default']}"),
                        "level": "MEDIUM",
                    })
                    val = pspec["default"]
                safe[pname] = val
                continue

            val = params.get(pname, pspec["default"])
            try:
                val = float(val)
            except (TypeError, ValueError):
                val = float(pspec["default"])
                violations.append({
                    "code": "TYPE_ERROR",
                    "param": pname,
                    "label": pspec["label"],
                    "message": f"{pspec['label']} 值非法，已用默认值 "
                               f"{pspec['default']}{pspec['unit']}",
                    "level": "MEDIUM",
                })

            if val < pspec["min"] or val > pspec["max"]:
                new_val = max(pspec["min"], min(pspec["max"], val))
                # 【每个参数用自己语义的安全码】
                # 原先是「x/y/z → 坐标，grip_f → 夹持力，speed → 速度，
                # 其余一律 ACC_LIMIT」，于是「抬升高度 15mm 偏小」
                # 被报成「加速度不得过大，防止机械冲击」——文案完全对不上，
                # 现场人员照着改会改错参数。
                code = _PARAM_SAFETY_CODE.get(pname, "PARAM_LIMIT")
                violations.append({
                    "code": code,
                    "param": pname,
                    "label": pspec["label"],
                    "raw": val,
                    "clamped": new_val,
                    "min": pspec["min"],
                    "max": pspec["max"],
                    "unit": pspec["unit"],
                    "message": (f"{pspec['label']} {val}{pspec['unit']} "
                                f"超出安全范围 [{pspec['min']}, "
                                f"{pspec['max']}]{pspec['unit']}，"
                                f"已钳制为 {new_val}{pspec['unit']}"),
                    "level": "CRITICAL" if pname in ("x", "y", "z") else "HIGH",
                })
                safe[pname] = new_val
                clamped += 1
            else:
                safe[pname] = val

        # 关键参数缺失检查
        if action == "weld" and "current" not in params:
            violations.append({
                "code": "ACTION_MISMATCH",
                "param": "current",
                "label": "焊接电流",
                "message": "焊接动作缺少电流参数，已使用默认值",
                "level": "MEDIUM",
            })

        # 【严重级分档：告警 ≠ 阻断】
        # 原先只要有任意 violation 就一律标 HIGH，于是「焊接没写电流」
        # 这种**用默认值即可安全生产**的 MEDIUM 提示，会把合法程序
        # 判成「不可下发」，误伤面很大。
        # 现在按最高严重级如实返回，由 layers.safety 只对
        # HIGH/CRITICAL（= 参数被强制钳制，说明用户意图与安全边界冲突）拦停。
        order = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
        worst = max((v["level"] for v in violations), key=lambda x: order.get(x, 0),
                    default="")
        level = worst or "OK"
        if not violations:
            msg = "参数全部在安全范围内"
        elif order.get(level, 0) <= order["MEDIUM"]:
            msg = f"发现 {len(violations)} 处提示（已用安全默认值补全，可下发）"
        else:
            msg = f"发现 {len(violations)} 处问题，已自动修正"
        return {
            "passed": not violations,
            "level": level,
            "blocking": order.get(level, 0) >= order["HIGH"],
            "message": msg,
            "violations": violations,
            "params": safe,
            "clamped_count": clamped,
        }

    # ---------- 第三步：程序生成 + 语法校验 ----------

    def _spec_ids(self, plc_key: str, robot_key: str):
        """
        把旧型号键解析成规范渲染器型号 id。

        返回 (plc_id, robot_id)；只要 PLC 或机器人任一方不在规范矩阵里，
        就返回 None —— 此时 run() 应回退到 LadderGenerator 旧链路。
        """
        from backend.app.renderers.registry import MODELS
        plc_id = plc_key                      # PLC 键已对齐，无需映射
        robot_id = _ROBOT_SPEC_MAP.get(robot_key, robot_key)
        pm = MODELS.get(plc_id)
        rm = MODELS.get(robot_id)
        if pm and rm and pm["category"] == "plc" and rm["category"] == "robot":
            return plc_id, robot_id
        return None

    def _generate_spec(self, plc_id: str, robot_id: str,
                       parsed: dict, checked: dict, text: str = ""):
        """
        规范型号的生成 + 证据化校验（替代 LadderGenerator + LadderValidator）。

        用与 Modbus 地址表对齐的渲染器产出可编译程序，再用 validator 包做
        证据化校验，输出 `prog` / `vresult` / `lresult` 三种与旧链路同构的对象，
        使 run() 下游（layers、stats、前端）无需改动即可消费。
        """
        from backend.app.renderers.registry import MODELS, render_model
        from backend.app.renderers.fx5u_il import IRProgram
        from backend.app.renderers.plc_recipe import build_recipe, ACTION_CN
        from backend.app.validator.registry import validate_code
        from backend.app.services.logic_validator import standard_io_map

        pm = MODELS[plc_id]
        rm = MODELS[robot_id]
        params = checked.get("params", {})
        speed = float(params.get("speed", 50))
        # 不同动作高度参数名不同：pick/place/glue/weld 用 height，move 用 z
        lift = float(params.get("height", params.get("z", 0)))
        name = parsed.get("action_name") or "搬运"

        # ---------- 工艺动作：这是决定机器人程序主体的关键 ----------
        # 【为什么必须传下去】
        # IRProgram 原先没 action 字段，各模板主体又都是写死的搬运十点序，
        # 于是「换个命令」后只有头部注释和 lift 在变，主体一直是搬运。
        # 现在把解析出的 action 一路传到 action_plan.build_plan()，
        # 6 种工艺各走各的步骤序列。
        action = parsed.get("action") or "pick_place"
        # 「搬运/取放」这个语义在 ACTION_SYNONYMS 里没有独立键，
        # 由文本特征判定：同时提到取料位与放料位才算完整取放。
        if action == "move" and _looks_like_pickplace(text):
            action = "pick_place"

        # 直接从自然语言补两类参数（ACTIONS 未定义 payload，
        # 且「高度提升 Nmm」常被旧抽取器误分给 x，这里用正则兜底，更贴合用户原话）
        m_lift = re.search(
            r'(高度提升|抬升|抬起|提升高度|抬升高度|提升)\D{0,6}?(\d+(?:\.\d+)?)',
            text)
        if m_lift:
            lift = float(m_lift.group(2))
        m_payload = re.search(r'(\d+(?:\.\d+)?)\s*g(?![a-zA-Z])', text)
        payload_g = float(m_payload.group(1)) if m_payload else 0.0

        # 涂胶轨迹形状：圆/弧 → circle，否则直线
        shape = "circle" if re.search(r"圆|弧|circular|arc", text, re.I) else "line"
        # 换刀目标工具号
        m_tool = re.search(r'(\d+)\s*号(?:工具|刀|夹具)', text)
        tool_id = int(m_tool.group(1)) if m_tool else int(
            params.get("tool_id", 2))

        ir = IRProgram(
            process_name=name,
            plc_name=pm["name"],
            robot_name=rm["name"],
            speed=speed,
            payload_g=payload_g,
            lift_mm=lift,
            action=action,
            tool_id=tool_id,
            shape=shape,
            # 工艺专属参数原样透传给 PLC 配方层，否则 x/y/z、amount、current
            # 这些会被默默丢掉，配方只剩默认值。
            params=dict(params or {}),
        )

        po = render_model(plc_id, ir)
        ro = render_model(robot_id, ir)

        plc_code = po["code"] or ""
        # KRL 的 .DAT 数据表一并在机器人程序块中展示
        if ro.get("dat"):
            robot_code = (ro["code"]
                          + "\n\n'===== 数据表 .DAT =====\n" + ro["dat"])
        else:
            robot_code = ro["code"] or ""

        pr = validate_code(po["family"], plc_code)
        rr = validate_code(ro["family"], ro["code"], action=action,
                           dat=ro.get("dat"), lift_mm=lift)

        _rec = build_recipe(action, params=dict(params or {}), lift_mm=lift,
                            tool_id=tool_id, speed=speed,
                            payload_g=payload_g, shape=shape)

        prog = {
            "ladder": plc_code.splitlines(),
            "robot_program": robot_code.splitlines(),
            "plc_name": pm["name"],
            "robot_name": rm["name"],
            "robot_lang": _LANG_LABEL.get(ro["family"], ro["family"]),
            "lines": len(plc_code.splitlines()),
            "plc_family": po["family"],
            "robot_family": ro["family"],
            # 新结构化报告，供前端/调试直接取用
            "report": {"plc": pr.to_dict(), "robot": rr.to_dict()},
            # 工艺配方（PLC 下发给机器人的工艺号与参数），供前端展示
            # 必须与渲染器里下发的那一份用同一套参数，否则前端显示的
            # 配方值与实际生成到 PLC 程序里的值会对不上。
            "recipe": {
                "action": action,
                "code": _rec.code,
                "name": _rec.name,
                "words": [
                    {"reg": "D%d" % (203 + w.offset), "name": w.name,
                     "label": w.label, "value": w.value, "unit": w.unit}
                    for w in _rec.words
                ],
            },
            # IO 分配表：规范链路也要产出，否则前端「IO 映射」面板空着
            # （原实现只有旧的 LadderGenerator 分支才填，规范型号全空）
            "io_map": _io_map_for(plc_id, action),
        }

        items = pr.items + rr.items
        syntax_ok = (pr.overall != "failed") and (rr.overall != "failed")
        vresult = {
            "valid": syntax_ok,
            "score": 100.0 if syntax_ok else 0.0,
            "errors": [i.detail for i in items if not i.passed],
            "spec_based": True,
        }
        lresult = {
            "valid": syntax_ok,
            "conflicts": [i.detail for i in items
                          if not i.passed and i.severity == "error"],
            "error_count": sum(1 for i in items
                               if not i.passed and i.severity == "error"),
            "warning_count": sum(1 for i in items
                                 if not i.passed and i.severity != "error"),
        }
        return prog, vresult, lresult

    def run(self, text: str, plc: str = DEFAULT_PLC,
            robot: str = DEFAULT_ROBOT,
            use_llm: Any = "auto") -> dict:
        """
        完整流程：解析 → 安全校验 → 生成 → 语法校验。

        【耗时控制：为什么不是同步等大模型】
        官方要求「单工序程序生成 ≤5 秒」。但实测 GLM-4 网络调用
        波动 0.4~6.8 秒（与知识库遇到的同一个问题），
        同步等待必然有超标的可能。

        所以这里采用与 knowledge_base 相同的渐进式增强策略：
            use_llm='auto'（默认）→ 关键词解析立即返回（毫秒级），
                                        大模型在后台跑，轮询取增强结果
            use_llm=True         → 强制走大模型（保证指标可复现时用）
            use_llm=False        → 纯关键词（离线演示用）
        无论哪条路径，**程序生成与语法校验都在 1ms 内完成**，
        真正满足 ≤5 秒指标的其实是这部分。
        """
        t0 = time.perf_counter()

        # 1. 解析
        # use_llm 支持 'auto' / True / False 三种模式
        parsed = self._parse_with_keywords(text)
        source = "keyword"
        parse_job_id = None
        ai_pending = False

        if use_llm == "auto":
            # 先分配 job_id 再起后台线程：前端拿 job_id 轮询，
            # 拿到的一定是自己那次请求的结果，不会被后来的请求覆盖。
            parse_job_id = self._parse_store.allocate(text)
            started = self._spawn_parse_task(parse_job_id, text)
            # 没抢到信号量（已有解析任务在跑）时**不能**说「正在生成」——
            # 否则前端会拿着永远不会出结果的 job_id 白等到 TTL 过期。
            if not started:
                parse_job_id = None
            else:
                ai_pending = True
        elif use_llm is True:
            got = self._parse_with_llm(text)
            if got:
                parsed = got
                source = "llm"
        parsed = dict(parsed)
        parsed["source"] = source
        # auto 模式下后台 LLM 仍在跑，前端靠 ai_pending 决定是否轮询纠正
        #
        # 【2026-10-31 修正 —— 不再无条件说「正在生成」】
        #   新 master 这里写的是 `parsed["ai_pending"] = (use_llm == "auto")`，
        #   也就是**只要模式是 auto 就宣称正在生成**，哪怕后台任务
        #   根本没启动（信号量抢不到）。前端于是拿着永远不会出结果的
        #   job_id 白等到 TTL 过期 —— 这正是本 PR 想消灭的「前端白等」缺陷，
        #   不能在 rebase 时把它带回来。
        #   现在以**任务是否真的启动**为准（started 决定 ai_pending）。
        parsed["ai_pending"] = ai_pending

        # 关键词、大模型都没认出来 → 诚实报「识别不到」，绝不硬塞「移动」假动作。
        # 返回结构化结果（带 ai_pending 让前端继续轮询 LLM 兜底），不崩、不误生成。
        if not parsed.get("ok"):
            return self._unknown_result(
                text, parsed,
                # 【2026-10-31 修正 —— 用实际的 ai_pending，不按模式猜】
                #   原来写的是 (use_llm == "auto")：只要模式是 auto 就宣称
                #   「正在生成」，哪怕后台任务根本没启动（信号量抢不到）。
                #   前端于是拿着永远不会出结果的 job_id 白等到 TTL 过期。
                #   现在以**任务是否真的启动**为准。
                ai_pending=ai_pending,
                elapsed_ms=(time.perf_counter() - t0) * 1000,
                parse_job_id=parse_job_id,
            )

        # 2. 安全校验
        checked = self.validate(parsed["action"], parsed["params"])

        # 3. 生成程序（用校验后的安全参数，不用大模型原始值）
        #     规范型号走新建渲染器（与 Modbus 地址表对齐、可导入厂家软件编译）；
        #     其余型号保持 LadderGenerator 兼容行为。
        io_alloc = None
        spec = self._spec_ids(plc, robot)
        if spec:
            prog, vresult, lresult = self._generate_spec(
                spec[0], spec[1], parsed, checked, text)
            prog["spec_generated"] = True
        else:
            prog = LadderGenerator.generate(
                action=parsed["action"], params=checked["params"],
                plc=plc, robot=robot)

            # 4. 语法校验（助记符/操作数格式）
            vresult = LadderValidator.validate(prog["ladder"], plc=plc)

            # 4b. 逻辑冲突 + IO 端口冲突校验（官方 2.2.1 明文要求）
            # 语法正确 ≠ 程序能跑，工业现场的事故多是这两类。
            # 延迟导入避免循环依赖：logic_validator 依赖本文件的 PLC_DIALECTS。
            from backend.app.services.logic_validator import (
                LogicValidator,
                standard_io_map,
            )
            io_alloc = standard_io_map(plc=plc, action=parsed["action"])
            lresult = LogicValidator.validate(
                prog["ladder"], io_alloc.items, plc=plc,
                action=parsed["action"], params=checked["params"])

        # 5. 耗时只统计到「程序可用」为止，这才是官方指标的含义
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self._stats["generate_total"] += 1
        if checked["violations"]:
            self._stats["blocked_total"] += 1
        if vresult["valid"]:
            self._stats["validate_pass"] += 1
        # 三层校验全过才算「程序可上设备」
        if vresult["valid"] and lresult["valid"]:
            self._stats["conflict_free"] = (
                self._stats.get("conflict_free", 0) + 1)

        # 三层校验汇总：官方 2.2.1 要求的三类检测
        layers = {
            "safety": {
                "name": "安全校验",
                # 只有 HIGH/CRITICAL（参数被钳制，意图越界）才拦停；
                # MEDIUM 是「缺参数已用默认值补全」，程序本身可安全下发。
                "valid": checked["level"] in ("OK", "INFO") or
                         not checked.get("blocking", False),
                "level": checked["level"],
                "issues": checked["violations"],
                "desc": "参数是否越界（AI 输出的第一道关）",
            },
            "syntax": {
                "name": "语法校验",
                "valid": vresult["valid"],
                "score": vresult["score"],
                "issues": vresult["errors"],
                "desc": "助记符与操作数格式是否符合该PLC 指令集",
            },
            "logic": {
                "name": "逻辑与 IO 冲突校验",
                "valid": lresult["valid"],
                "error_count": lresult["error_count"],
                "warning_count": lresult["warning_count"],
                "issues": lresult["conflicts"],
                "desc": "官方 2.2.1 明文要求：逻辑冲突 + IO 端口冲突",
            },
        }
        # 全部通过才算可上设备
        all_pass = all(x["valid"] for x in layers.values())

        return {
            "ok": True,
            "input": text,
            "parsed": parsed,
            "validation": checked,
            "program": prog,
            "syntax": vresult,
            "logic": lresult,
            # io_alloc 只有旧链路才赋值；规范链路把 IO 表放在 prog["io_map"] 里
            "io_map": (io_alloc.to_dict() if io_alloc
                       else (prog.get("io_map") or {})),
            "layers": layers,
            "deployable": all_pass,
            "deploy_note": ("三层校验全过，可直接下发现场设备"
                            if all_pass else
                            "存在未通过项，需修正后再下发"),
            "cost_ms": round(elapsed_ms, 2),
            "metric_ok": elapsed_ms <= 5000,   # 官方要求 ≤5 秒
            "metric_limit_ms": 5000,
            "ai_pending": ai_pending,
            # 本次后台解析任务的 ID —— 前端拿它轮询 /api/agent/parse-result
            "parse_job_id": parse_job_id,
        }

    def _unknown_result(self, text: str, parsed: dict,
                        ai_pending: bool, elapsed_ms: float = 0.0,
                        parse_job_id: Optional[str] = None) -> dict:
        """
        识别不到任何工艺动作时返回的诚实结果。

        绝不硬塞一个「移动」假动作：无动作就无程序、无校验、不可下发。
        auto 模式下 ai_pending=True，前端据此继续轮询后台 LLM，
        若大模型认得出来会自行纠正（渐进式增强）。

        【为什么多一个 parse_job_id 参数】
        正常路径的返回值里有 parse_job_id（前端拿它轮询后台结果），
        而这条路径原先没有 ⇒ **同一个接口的两种返回形状不一致**，
        前端在「识别不到」时拿不到 job_id，就无法继续轮询后台 LLM 的纠正结果
        —— 恰恰是这条路径最需要轮询（关键词没认出来，正是等 LLM 兜底）。
        """
        parsed = dict(parsed) if parsed is not None else {}
        parsed["ai_pending"] = ai_pending
        return {
            "ok": True,
            "input": text,
            "parsed": parsed,   # ok:False / action:"unknown" / action_name:"识别不到"
            "validation": {
                "passed": False, "level": "UNKNOWN", "blocking": True,
                "violations": [], "params": {},
            },
            "program": {
                "ladder": [], "robot_program": [], "lines": 0,
                "plc_name": "", "robot_name": "", "robot_lang": "",
            },
            "syntax": {"valid": False, "score": 0, "errors": []},
            "logic": {"valid": False, "error_count": 0,
                      "warning_count": 0, "conflicts": []},
            "io_map": {},
            "layers": {
                "safety": {"name": "安全校验", "valid": False,
                           "level": "UNKNOWN", "issues": [],
                           "desc": "未识别到工艺，无参数可校验"},
                "syntax": {"name": "语法校验", "valid": False,
                           "score": 0, "issues": [],
                           "desc": "无程序可校验"},
                "logic": {"name": "逻辑与 IO 冲突校验", "valid": False,
                          "error_count": 0, "warning_count": 0,
                          "issues": [], "desc": "无程序可校验"},
            },
            "deployable": False,
            "deploy_note": "未能识别工艺动作，未生成程序（不会硬塞假动作）",
            "cost_ms": round(elapsed_ms, 2),
            "metric_ok": True,
            "ai_pending": ai_pending,
            # 本次后台解析任务的 ID —— 与正常路径的返回形状保持一致，
            # 前端在「识别不到」这条路径上同样能继续轮询 LLM 的纠正结果。
            "parse_job_id": parse_job_id,
        }

    def _spawn_parse_task(self, job_id: str, text: str) -> bool:
        """后台跑大模型解析，信号量限并发。

        返回 True 表示任务已启动；False 表示没抢到许可、任务未启动。
        """
        if not self._llm_semaphore.acquire(blocking=False):
            # 【2026-10-31 修正 —— 抢不到许可时释放刚分配的槽位】
            #   调用点的顺序是「先 allocate 拿 job_id，再 spawn」，
            #   所以抢不到时这个槽位已经存在了 ——
            #   而后台任务**根本没启动**，它既不会有结果也不会失败，
            #   就是一个「永远不会完成的孤儿槽位」：
            #     · 前端若拿到这个 job_id，会一直轮询到 TTL 到期；
            #     · 它还占着容量上限，把真正有用的结果挤掉。
            #   在这里释放掉，让「本次没有 AI 任务」在存储层也成立。
            self._parse_store.discard(job_id)
            return False

        # 【时序说明】t0 必须在 worker 定义**之前**赋值。
        # Python 的闭包捕获的是**变量**不是值，所以即使定义在后面，
        # worker 真正运行时也能拿到 —— 但那样写代码读起来像未定义变量，
        # 是典型的可读性陷阱。放在前面就没有这个疑问。
        t0 = time.perf_counter()

        def worker():
            try:
                got = self._parse_with_llm(text)
                if got:
                    # 写入自己那个 job_id 的槽位，不再覆盖全局单槽位
                    self._parse_store.put(job_id, {
                        "input": text, "result": got,
                        "elapsed_ms": round(
                            (time.perf_counter() - t0) * 1000, 1),
                        "ts": time.time(),
                        "job_id": job_id,
                    })
                else:
                    # 【2026-10-31 修正 —— 失败也必须写终结态】
                    #   原来只有「拿到结果」这一条路写槽位。
                    #   `_parse_with_llm` 返回 None（大模型没给出可用结果）时，
                    #   槽位就永远停在「生成中」⇒ 前端拿着 job_id 无限轮询，
                    #   而且它连 TTL 都不参与（pending 槽位不被过期清理）。
                    #   现在明确写一个失败态，前端能立刻知道「失败了」，
                    #   而不是干等。
                    logger.info("后台解析未产出结果，写入失败终结态: %s", job_id)
                    self._parse_store.fail(job_id, "大模型未返回可用结果")
            except Exception as e:
                # 【2026-10-31 修正 —— 异常路径同样要写终结态】
                #   原来只 logger.debug 一下就过去了，
                #   槽位永远 pending ⇒ 前端无限轮询 + 永久占位。
                logger.warning("后台解析异常，写入失败终结态: %s", e)
                self._parse_store.fail(job_id, f"后台解析异常: {e}")
            finally:
                self._llm_semaphore.release()

        t = threading.Thread(target=worker, daemon=True, name="agent-llm")
        t.start()
        return True

    def get_parse_result(self, text: str = "", job_id: str = "") -> dict:
        """
        取后台大模型解析结果（供前端轮询）。

        【两种查询方式】
          · job_id —— **推荐**。从 /api/agent/run 响应里拿到的
            parse_job_id，拿到的一定是自己那次请求的结果。
          · text —— 向后兼容旧版前端（GET ?q=原文）。

        两种都查不到时返回 {"ready": False}。
        """
        if job_id:
            got = self._parse_store.get(job_id)
            if got is not None:
                return got
            if self._parse_store.is_pending(job_id):
                return {"ready": False, "pending": True}
            return {"ready": False, "expired": True}

        if text:
            got = self._parse_store.query_by_text(text)
            if got is not None:
                return got

        return {"ready": False}

    def get_capabilities(self) -> dict:
        """返回智能体能力清单，答辩时给评委看。"""
        return {
            "plc_models": [
                {"key": k, "name": v["name"], "maker": v["maker"],
                 "instructions": len(v["supported_instructions"]),
                 "notes": v["notes"]}
                for k, v in PLC_DIALECTS.items()
            ],
            "robot_models": [
                {"key": k, "name": v["name"], "maker": v["maker"],
                 "axes": v["axes"], "payload_kg": v["payload_kg"],
                 "repeatability_mm": v["repeatability_mm"],
                 "notes": v["notes"]}
                for k, v in ROBOT_MODELS.items()
            ],
            "actions": [
                {"key": k, "name": v["name"], "desc": v["desc"],
                 "params": [
                     {"name": pn, "label": ps["label"], "unit": ps["unit"],
                      "default": ps["default"], "min": ps["min"],
                      "max": ps["max"]}
                     for pn, ps in v["params"].items()
                 ]}
                for k, v in ACTIONS.items()
            ],
            "safety_rules": SAFETY_RULES,
            "stats": dict(self._stats),
        }

    def get_stats(self) -> dict:
        s = self._stats
        return {
            **s,
            "llm_ratio": (round(s["parse_llm"] / s["parse_total"] * 100, 1)
                          if s["parse_total"] else 0),
            "validate_pass_rate": (round(s["validate_pass"]
                                          / s["generate_total"] * 100, 1)
                                   if s["generate_total"] else 0),
        }


# 模块级单例
agent = IndustrialAgent()
