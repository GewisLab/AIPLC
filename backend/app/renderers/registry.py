"""
渲染器模型矩阵 —— 型号 id → (类别, 校验器族, 渲染函数, 显示名)

这是「品牌矩阵」的单一事实来源：前端下拉框、/api/models 接口、
20 组合生成+校验测试都从这里取。新增一款型号 = 在这里加一行 +
在 validator 包里确保对应族校验器已注册，无需改动其它代码。

矩阵规模（2026-10-28）：
  PLC：4 款  —— FX5U / H3U / S7-1200 / S7-1500
  机器人：5 款 —— ABB IRB2600 / ABB IRB120 / KUKA KR6 / FANUC LR Mate / 埃夫特 ER6A
  → 4 × 5 = 20 组合，全部能生成 + 通过校验
"""

from . import fx5u_il, s7_scl, abb_rapid, kuka_krl, fanuc_tp, efort

# 渲染器统一接收 IRProgram；这里集中构造，避免调用方关心字段细节。
def _build_ir(text, plc_name, robot_name, speed=200, payload_g=500, lift_mm=15):
    return fx5u_il.IRProgram(
        process_name=text,
        plc_name=plc_name,
        robot_name=robot_name,
        speed=float(speed),
        payload_g=float(payload_g),
        lift_mm=float(lift_mm),
    )


def parse_text_fields(text: str) -> dict:
    """
    从文本抽取 action / shape / tool_id / params（面板与主链路共用一套规则）。

    返回 {"action", "shape", "tool_id", "params"}。
    params 是上游解析出的工艺专属参数（x/y/z、amount、width、current…），
    必须随 IRProgram 一路传到 PLC 配方层，否则会被默认值覆盖。
    """
    import re
    from backend.app.services.industrial_agent import IndustrialAgent
    parsed = {}
    try:
        parsed = IndustrialAgent()._parse_with_keywords(text or "") or {}
    except Exception:
        parsed = {}
    action = parsed.get("action") or "pick_place"
    shape = "circle" if re.search(r"圆|弧|circular|arc", text or "", re.I) else "line"
    m_tool = re.search(r"(\d+)\s*号\s*(?:工具|刀|夹具|末端执行器|手爪)",
                       text or "")
    tool_id = int(m_tool.group(1)) if m_tool else 2
    return {"action": action, "shape": shape, "tool_id": tool_id,
            "params": dict(parsed.get("params") or {})}


def detect_action(text: str) -> str:
    """
    从自然语言判定工艺动作（供「多品牌生成并校验」面板使用）。

    【为什么必须有这个函数】
    `/api/agent/render-validate` 原先调 `_build_ir()`，而 `_build_ir`
    **完全不解析动作**，`IRProgram.action` 一直是默认的 `pick_place`。
    结果就是这个面板无论输入「圆形涂胶」还是「更换2号工具」，
    生成的都是同一段搬运程序 —— 与用户反馈的「换命令主体不变」是同一个病。

    这里直接复用主链路 industrial_agent 的判定逻辑（同一套同义词表、
    同一套复合工艺/换刀识别规则），保证面板与主链路结论一致，
    绝不另写第二套规则（否则两边会慢慢漂移）。
    """
    return parse_text_fields(text)["action"]


def build_ir_from_text(text: str, plc_name: str, robot_name: str,
                       speed=200, payload_g=500, lift_mm=15):
    """
    带工艺动作、轨迹形状与工艺参数的 IRProgram（面板专用）。

    shape / tool_id / params 同理从文本抽取，否则「圆形涂胶」会退化成直线、
    「更换3号工具」会写成 2 号、坐标与焊接电流会被默认值吞掉。
    """
    f = parse_text_fields(text)
    params = dict(f["params"])
    # 面板上的负载/提升框是显式输入，优先级高于文本抽取
    params.setdefault("lift", lift_mm)
    return fx5u_il.IRProgram(
        process_name=text,
        plc_name=plc_name,
        robot_name=robot_name,
        speed=float(speed),
        payload_g=float(payload_g),
        lift_mm=float(lift_mm),
        action=f["action"],
        tool_id=f["tool_id"],
        shape=f["shape"],
        params=params,
    )


MODELS = {
    # ---------------- PLC（4 款）----------------
    "mitsubishi_fx5u": dict(
        category="plc", family="fx5u_il", name="三菱 FX5U",
        render=lambda ir: fx5u_il.render(ir, brand="mitsubishi_fx5u")),
    "inovance_h3u": dict(
        category="plc", family="h3u_il", name="汇川 H3U",
        render=lambda ir: fx5u_il.render(ir, brand="inovance_h3u")),
    "siemens_s7_1200": dict(
        category="plc", family="scl", name="西门子 S7-1200",
        render=lambda ir: s7_scl.render(ir, cpu="s7_1200")),
    "siemens_s7_1500": dict(
        category="plc", family="scl", name="西门子 S7-1500",
        render=lambda ir: s7_scl.render(ir, cpu="s7_1500")),

    # ---------------- 机器人（5 款）----------------
    "abb_irb2600": dict(
        category="robot", family="rapid", name="ABB IRB 2600-12/1.85",
        render=lambda ir: abb_rapid.render(ir, model="irb2600")),
    "abb_irb120": dict(
        category="robot", family="rapid", name="ABB IRB 120",
        render=lambda ir: abb_rapid.render(ir, model="irb120")),
    "kuka_kr6": dict(
        category="robot", family="krl", name="KUKA KR 6 R900 sixx",
        render=lambda ir: kuka_krl.render(ir, model="kr6")),
    "fanuc_lr_mate_200id": dict(
        category="robot", family="tp", name="FANUC LR Mate 200iD",
        render=lambda ir: fanuc_tp.render(ir, model="lr_mate_200id")),
    "efort_er6a_c10": dict(
        category="robot", family="efort", name="埃夫特 ESTAR ER6A-C10",
        render=lambda ir: efort.render(ir, model="er6a_c10")),
}


def list_models() -> list[dict]:
    """返回所有型号 {id, name, category, family}。"""
    return [
        {"id": k, "name": v["name"], "category": v["category"], "family": v["family"]}
        for k, v in MODELS.items()
    ]


def render_model(model_id: str, ir) -> dict:
    """
    渲染某型号的完整程序。

    返回 dict：{code, dat(可选), family, category}
    - 大多数品牌返回 {"code": str}
    - KRL 返回 {"code": src, "dat": dat}
    """
    m = MODELS.get(model_id)
    if m is None:
        raise KeyError(f"未知型号: {model_id}")
    out = m["render"](ir)
    if isinstance(out, dict):  # KRL 返回 {"src", "dat"}
        return {"code": out.get("src", ""), "dat": out.get("dat", ""),
                "family": m["family"], "category": m["category"]}
    return {"code": out, "dat": None,
            "family": m["family"], "category": m["category"]}
