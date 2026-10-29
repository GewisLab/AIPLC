"""
回归测试：自然语言关键词解析不能把常见说法兜底成 move（移动）。

背景（2026-10-29）：
用户实测「工业控制 AI 智能体」面板发现，无论语音/打字输入什么，
生成的程序永远是「移动」工艺。根因是 IndustrialAgent._parse_with_keywords
对「搬取物料」「更换机器人」两类说法识别不出来，action 兜底成 "move"，
于是 render 出来的 PLC/机器人程序注释恒为「移动」。

本测试锁死：
  - 这两条是被修复的关键说法，必须给出正确 action；
  - 一批同义/易混说法也不能错判；
  - 「机器人」出现在非换工具语境（如「把机器人停下来」）时不要误判成 tool_change。
"""
import pytest
from backend.app.services.industrial_agent import (
    IndustrialAgent,
    _looks_like_pickplace,
    _looks_like_tool_change,
)


AGENT = IndustrialAgent()


def _llm_ready() -> bool:
    """当前环境有没有可用的真实大模型 Key（有 .env 且填了 Key 才为真）。

    ⚠️【为什么必须判断】.env 是被 .gitignore 排除的（里面是密钥，不能入库）。
    所以队友 clone 下来必然**没有** .env ⇒ 调用大模型必然失败 ⇒
    凡是直接断言 `_parse_with_llm` 结果的测试都会红。
    那不是代码坏了，是「这个用例需要外部凭据」。

    正确处理是 skip 并说明原因，**不是**改成宽松断言假装通过 ——
    后者会让「大模型真的判断对了」这条守护彻底失效。
    """
    from backend.app.services.llm_client import llm_client

    return bool(getattr(llm_client, "available", False))


#: 需要真实大模型 Key 的用例统一挂这个标记
needs_llm = pytest.mark.skipif(
    not _llm_ready(),
    reason="需要真实大模型 API Key（.env 不入库；配好后会自动运行）",
)


def _action(text: str) -> str:
    return AGENT._parse_with_keywords(text)["action"]


# ---------- 修复前会兜底成 move 的关键说法 ----------
@pytest.mark.parametrize("text,expected", [
    ("搬取物料。", "pick_place"),
    ("搬取物料从工位A到工位B", "pick_place"),
    ("取物料放到料框", "pick_place"),
    ("更换机器人。", "tool_change"),
    ("更换机械臂", "tool_change"),
    ("更换2号工具", "tool_change"),
    ("切换3号夹具", "tool_change"),
])
def test_former_move_fallbacks_now_recognized(text, expected):
    assert _action(text) == expected


# ---------- 既有的正确识别不能回退 ----------
@pytest.mark.parametrize("text,expected", [
    ("圆形涂胶", "glue"),
    ("沿圆弧轨迹涂胶", "glue"),
    ("点焊", "weld"),
    ("移动到X=300 Y=200", "move"),
    ("运行到坐标", "move"),
])
def test_already_working_unchanged(text, expected):
    assert _action(text) == expected


# ---------- 「机器人」在非换工具语境不得误判 ----------
@pytest.mark.parametrize("text", [
    "把机器人停下来",
    "机器人移动物料到B点",
    "机器人开始运行",
])
def test_robot_word_not_misclassified_as_tool_change(text):
    assert _action(text) != "tool_change"


# ---------- 认不出就报「识别不到」，绝不兜底成 move（2026-10-29 复核）----------
@pytest.mark.parametrize("text", [
    "今天天气真好",
    "把车间灯关了",          # 这是外设口令，不是工艺动作
    "!!!???###",
    "讲个笑话听听",
])
def test_unrecognized_reports_unknown_not_move(text):
    parsed = AGENT._parse_with_keywords(text)
    assert parsed["ok"] is False
    assert parsed["action"] == "unknown"
    assert parsed["action_name"] == "识别不到"


# ---------- 同一口径要贯穿所有文本入口（2026-10-29 复核）----------
# 上次只改了主链路 AgentPanel，其它吃自然语言的入口仍会把「认不出」
# 包装成正常结果。以下把每一处都锁死，防止以后再只修一半。
import asyncio


@pytest.mark.parametrize("text", [
    "今天天气真好",
    "讲个笑话",
    "!!!???###",
])
def test_render_validate_refuses_to_generate_on_unknown(text):
    """/api/agent/render-validate 认不出时必须拒绝生成，不能产出假程序。

    修复前：输入「今天天气真好」也会渲染出 59 行 PLC 程序，
    并报「校验通过 12/12」—— 把「关键词没匹配上」包装成「程序已验证」。
    """
    from backend.app.api.server import (
        agent_render_validate, RenderValidateRequest)

    req = RenderValidateRequest(
        plc_brand="mitsubishi_fx5u", robot_brand="abb_irb2600",
        text=text, payload_g=500, lift_mm=15, speed=200)
    d = asyncio.run(agent_render_validate(req))

    assert d["ok"] is False
    assert d["recognized"] is False
    assert d["action"] == "unknown"
    # 关键：一个字的程序都不能给
    assert "plc" not in d and "robot" not in d


@pytest.mark.parametrize("text,expected", [
    ("搬取物料", "pick_place"),
    ("圆形涂胶", "glue"),
    ("点焊", "weld"),
    ("更换2号工具", "tool_change"),
])
def test_render_validate_still_works_on_recognized(text, expected):
    """拦截不能误伤：认得出的照常生成两端程序。"""
    from backend.app.api.server import (
        agent_render_validate, RenderValidateRequest)

    req = RenderValidateRequest(
        plc_brand="mitsubishi_fx5u", robot_brand="abb_irb2600",
        text=text, payload_g=500, lift_mm=15, speed=200)
    d = asyncio.run(agent_render_validate(req))

    assert d["ok"] is True
    assert d["action"] == expected
    assert d["plc"]["code"].strip()
    assert d["robot"]["code"].strip()


@pytest.mark.parametrize("question", [
    "今天天气真好",
    "午饭吃什么",
])
def test_knowledge_miss_is_honest(question):
    """知识库未命中要如实标注，且不得启动 AI 润色（否则前端会谎称"在润色"）。

    修复前：未命中时 source=none 却仍被前端标成「本地命中」，
    并显示「大模型正在后台润色」—— 事实是既没命中、也没调 AI。
    """
    from backend.app.services.knowledge_base import knowledge_base

    r = knowledge_base.ask(question, use_llm=True)
    assert r["source"] == "none"
    assert r["grounded"] is False
    assert r["references"] == []
    assert r["ai_pending"] is False      # 没命中就不该有后台任务


def test_knowledge_hit_marks_grounded_and_pending():
    """命中的正例：有依据、且有 AI 后台润色。"""
    from backend.app.services.knowledge_base import knowledge_base

    r = knowledge_base.ask("电机过载报警怎么排查", use_llm=True)
    assert r["source"] == "keyword"
    assert r["grounded"] is True
    assert r["references"]
    assert r["ai_pending"] is True


def test_speak_unknown_is_flagged_as_unknown_not_failure():
    """口令没听懂：必须 action=unknown，前端据此显示「未识别」而非「发送失败」。"""
    from backend.app.services.data_service import data_service

    r = data_service.parse_chinese("讲个笑话")
    assert r["ok"] is False
    assert r["action"] == "unknown"
    # 有 reply 说明是「没听懂」的业务回复，不是接口异常（接口异常没有 reply）
    assert r["reply"]


# ---------- 轨迹优化：坏输入不得报「优化成功」（2026-10-29 复核）----------
# 修复前空数组 / 只有 2 轴的点都返回 ok=True + issues 空，
# 界面显示「未发现问题，轨迹合法」—— 那不是合法，是数据不构成一条六轴轨迹。
@pytest.mark.parametrize("points,keyword", [
    ([], "为空"),
    ([[]], "关节值"),
    ([[1, 2]], "关节值"),
    ([["a", 1, 2, 3, 4, 5]], "不是数字"),
    ([[1, 2, 3, 4, 5, 6], [1, 2]], "关节值"),   # 混入一个维度不足的点
])
def test_trajectory_rejects_malformed_points(points, keyword):
    from backend.app.services import trajectory

    d = trajectory.optimize_trajectory(
        points, "abb_irb2600_12_185").to_dict()
    assert d["ok"] is False
    assert keyword in d["stats"]["error"]


def test_trajectory_accepts_valid_points():
    """不能误伤：合法的六轴点照常优化。"""
    from backend.app.services import trajectory

    pts = [[0, 0, 0, 0, 0, 0], [10, 20, 30, 40, 50, 60],
           [20, 40, 60, 80, 100, 120]]
    d = trajectory.optimize_trajectory(pts, "abb_irb2600_12_185").to_dict()
    assert d["ok"] is True
    assert d["point_count_before"] == 3


# ---------- 只有对象、没有动作词 → 不许猜（2026-10-29 用户截图反馈）----------
# 实测：「最后机器人。」被判成 robot_off（停止机器人）、「机器人。」被判成
# robot_on（启动机器人），同一类残缺输入猜出的方向还相反 —— 那不是理解，
# 是掷骰子。现场靠掷骰子决定「启动还是急停」不可接受。
from backend.app.services.command_parser import parse_command, _is_bare_object


@pytest.mark.parametrize("text", [
    "最后机器人。",
    "机器人。",
    "机器人",
    "最后机器人",
    "请问最后机器人",
])
def test_bare_robot_object_is_not_guessed(text):
    r = parse_command(text)
    assert r["action"] == "unknown"
    # 必须是确定性判定（毫秒级关键词路径），不能交给大模型自由发挥
    assert r["source"] == "keyword"
    assert "机器人" in r["reason"]


@pytest.mark.parametrize("text,kind", [
    ("夹爪", "夹爪"),
    ("爪子", "夹爪"),
    ("夹具", "夹爪"),
    ("灯", "指示灯/风扇"),
    ("风扇", "指示灯/风扇"),
    ("指示灯", "指示灯/风扇"),
])
def test_bare_other_objects_are_not_guessed(text, kind):
    """外设/夹爪的裸宾语同样不许猜 —— 实测「灯」被判成 light_on、「风扇」判成 fan_on。"""
    r = parse_command(text)
    assert r["action"] == "unknown"
    assert r["source"] == "keyword"
    assert kind in r["reason"]


@pytest.mark.parametrize("text,expected", [
    ("把机器人停下来", "robot_off"),
    ("启动机器人", "robot_on"),
    ("夹爪夹紧", "gripper_close"),
    ("夹爪张开", "gripper_open"),
    ("打开指示灯", "light_on"),
    ("关掉风扇", "fan_off"),
    ("现在什么情况", "query"),
])
def test_guard_does_not_break_normal_commands(text, expected):
    """守卫不能误伤：带动作词的口令照常识别。"""
    assert parse_command(text)["action"] == expected


@pytest.mark.parametrize("text", [
    "机器人开关在哪",      # 疑问句，不是命令
    "风扇为什么这么响",
    "机器人状态怎么样",
])
def test_guard_lets_questions_through(text):
    """带疑问标记的是询问，不能当成裸宾语拦掉（否则问句永远答不了）。"""
    assert _is_bare_object(text) is None


@needs_llm
@pytest.mark.parametrize("text", [
    "最后机器人。",
    "机器人",
])
def test_agent_llm_does_not_invent_craft_for_bare_object(text):
    """工序描述链路：大模型不得替残缺输入硬挑一个工艺。

    修复前这两句都被判成 move，于是界面又像「输入什么都生成移动」。
    """
    from backend.app.services.industrial_agent import agent

    assert agent._parse_with_llm(text) is None


@needs_llm
@pytest.mark.parametrize("text,expected", [
    ("搬取物料", "pick"),
    ("圆形涂胶", "glue"),
])
def test_agent_llm_still_parses_real_requests(text, expected):
    """不能误伤：真实工艺需求照常解析。"""
    from backend.app.services.industrial_agent import agent

    got = agent._parse_with_llm(text)
    assert got and got["action"] == expected


# ---------- 工艺描述 ≠ 启停口令（2026-10-29 补守卫时发现）----------
# 实测「机器人去取料」「机器人搬运物料到B点」「机器人回原点」被大模型判成
# robot_on（启动机器人）—— 让机器人去取料，结果只是把整台机器人启动起来，
# 真正要的取料一个没做。这类误判比「没听懂」更糟：它真的动了。
@pytest.mark.parametrize("text", [
    "机器人去取料",
    "机器人搬运物料到B点",
    "机器人回原点",
    "把料搬到B点",
])
def test_craft_description_never_becomes_start_stop(text):
    """底线断言：工艺描述绝不能被执行成启动/停止。

    路径不固定 —— 有的被确定性守卫改判（reason 带「工艺」），
    有的走到大模型后模型自己回 unknown（reason 是「大模型语义理解」），
    两者都是正确结果，所以这里只锁「不得是 robot_on/off」这个安全底线。
    """
    r = parse_command(text)
    assert r["action"] not in ("robot_on", "robot_off")
    assert r["action"] == "unknown"


@pytest.mark.parametrize("text", [
    "机器人去取料",
    "机器人搬运物料到B点",
    "机器人回原点",
])
def test_craft_guard_gives_actionable_reason(text):
    """确定性命中守卫的句子，要给出能指导用户下一步的原因（而不是干巴巴「没听懂」）。"""
    r = parse_command(text)
    assert "工艺" in r["reason"]


@pytest.mark.parametrize("text,expected", [
    ("把机器人停下来", "robot_off"),
    ("启动机器人", "robot_on"),
    ("夹爪夹紧", "gripper_close"),
    ("夹爪张开", "gripper_open"),
    ("打开指示灯", "light_on"),
    ("关掉风扇", "fan_off"),
    ("现在什么情况", "query"),
])
def test_craft_guard_does_not_break_real_commands(text, expected):
    """工艺守卫不能误伤：真正的启停/外设/查询口令照常执行。"""
    assert parse_command(text)["action"] == expected
