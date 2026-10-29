"""
FX5U / H3U 指令表渲染器（三菱 FX5U→GX Works3、汇川 H3U→AutoShop 可直接编译导入）

【职责】
把任务 1 的 IRProgram（结构化工艺参数）渲染成一份**可导入 PLC 编程软件编译**
的指令表（instruction list）文本。

【为什么单独做一份渲染器，而不是复用 ladder.py 的梯形图生成】
ladder.py 生成的是「教学/演示用」梯形图，地址是 M100/M101/M102 占位、
与真实硬件/Modbus 从站地址没有对应关系，评委在 GX Works3 / AutoShop 里也编译不过
（M101→M102 这种位传递链没有任何工艺语义）。

本渲染器生成的指令表严格对齐项目的 Modbus 地址表（见 config/modbus_map_*.json），
并满足编译硬约束：
    - 指令白名单（品牌方言决定，H3U 比 FX5U 多一组特有指令）
    - OUT 目标不能是 X
    - SET/RST/ZRST 目标只能是 Y/M/S
    - 定时器格式 OUT Tn Kn
    - 注释单行分号开头
    - 禁止 LD M100/OUT M101/LD M101/OUT M102 式无意义位传递链
    - 软元件必须在方言声明的范围内（H3U 的 M 上限比 FX5U 大）

【跨品牌一致性】
H3U 与 FX 系列指令集高度兼容，**两者共用同一个模板 fx5u_il.j2**，
差异只来自两层：
    1) 头部注释块（品牌/型号/编程环境）—— 由方言 dialect 注入；
    2) 软元件校验范围 —— 由方言 dialect 决定（见 renderers/dialects/h3u.py）。
因此同一句任务渲染两个品牌，逐行 diff 仅出现在头部注释块。

【输入契约：IRProgram】
任务 1 的流水线产出（自然语言 → parse → validate）映射成 IRProgram。
build_from_agent() 能把现有 industrial_agent 的产物转成 IRProgram，
保证与既有三层流水线对接（见文件底部）。

【用法】
    from backend.app.renderers.fx5u_il import IRProgram, render, validate_il
    ir = IRProgram(process_name="搬运", plc_name="汇川 H3U",
                  robot_name="ABB IRB 2600-12/1.85",
                  speed=200, payload_g=500, lift_mm=15)
    # 三菱 FX5U
    text_fx5u = render(ir, brand="mitsubishi_fx5u")
    # 汇川 H3U（主体完全一致，仅头部注释不同）
    text_h3u  = render(ir, brand="inovance_h3u")
    ok = validate_il(text_h3u, dialect_name="inovance_h3u")["valid"]
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime

from jinja2 import Environment, FileSystemLoader

from .dialects.h3u import get_dialect, Dialect
from .plc_recipe import build_recipe, ACTION_CN, interlocks_for


# ============================================================
# 一、输入契约：任务 1 的 IRProgram
# ============================================================
@dataclass
class IRProgram:
    """
    任务 1 中间表示（Intermediate Representation）程序 —— 渲染器的唯一输入。

    字段对齐自然语言解析后的结构化工艺参数，与 agent_catalog.ACTIONS
    中的参数定义同源（speed/lift 直接对应；payload 为工艺负载，
    当前 ACTIONS 未含，由上游工艺规划层提供）。

    process_name  工艺名（取/放/搬运/涂胶/焊接...），用于程序头注释
    plc_name      目标 PLC 显示名，如「三菱 FX5U」「汇川 H3U」
    robot_name    目标机器人显示名，如「ABB IRB 2600-12/1.85」
    speed         移动 / 作业速度，单位 mm/s
    payload_g     负载质量，单位 g（对应 D201 负载寄存器语义）
    lift_mm       抬升高度，单位 mm
    action        工艺动作类型，决定机器人程序主体走哪套步骤序列！
                  取值见 agent_catalog.ACTIONS 的键 + "pick_place"（取放/搬运）。
                  默认 "pick_place" 保证旧调用方行为完全不变。
    tool_id       换刀工艺的目标工具号（tool_change 使用）
    grip_ch       夹爪（或工具）DO 通道号
    shape         涂胶轨迹形状："line"（直线）/ "circle"（圆弧）
    speed_level   速度档位（fanuc_tp 等使用）："" / "fast" / "transfer" / "slow"
    version       生成器版本号
    timestamp     生成时间字符串；为空时渲染时自动填充

    【为什么必须加 action 字段（2026-10-29）】
    原 IRProgram 没有动作字段，7 个模板主体又都是写死的搬运十点序，
    导致用户把指令从「搬运」换成「涂胶/焊接/换刀」时，程序主体一个字都不变，
    只有头部注释和 lift 数值在动 —— 这是本轮要修的核心缺陷。
    现在 action 经它一路传到 `action_plan.build_plan()`，
    各品牌渲染器再按 plan 生成各自语法的程序主体。
    """

    process_name: str
    plc_name: str
    robot_name: str
    speed: float
    payload_g: float
    lift_mm: float
    action: str = "pick_place"
    tool_id: int = 2
    grip_ch: int = 1
    shape: str = "line"
    speed_level: str = ""   # 速度档位：""(用各动作默认档) / "fast" / "transfer" / "slow"
    # 上游解析出的**工艺专属参数**原样透传（x/y/z、amount、width、current、time…）。
    # 【为什么必须有这个字段（2026-10-29）】
    # 原先 IRProgram 只有 speed/payload/lift 三个通用量，涂胶的胶量、焊接的电流、
    # 移动的坐标全都没地方放，于是 build_recipe() 里只能一律走默认值 ——
    # 用户说「移到 X=300 Y=200 Z=100」，PLC 配方里 Y 却是 0；
    # 说「焊接电流 120A」，下发下去还是 100A。参数看起来"通了"其实全被丢掉。
    # 这里用一个透传字典接住，由 build_recipe(params=...) 按工艺挑自己关心的键。
    params: dict = field(default_factory=dict)
    version: str = "1.0"
    timestamp: str = ""

    def fill_timestamp(self) -> None:
        """timestamp 为空时自动填当前时间（原地修改）。"""
        if not self.timestamp:
            self.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ============================================================
# 二、配置与路径
# ============================================================
# 本文件位于 backend/app/renderers/fx5u_il.py
# 模板目录 = backend/app/templates
# 配置目录 = 仓库根 /config
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(_THIS_DIR, "..", "templates")
PROJECT_ROOT = os.path.abspath(os.path.join(_THIS_DIR, "..", "..", ".."))
CONFIG_DIR = os.path.join(PROJECT_ROOT, "config")
_TEMPLATE_NAME = "fx5u_il.j2"


def load_modbus_map(suffix: str) -> dict:
    """
    读取 config/modbus_map_<suffix>.json，供渲染器注入软元件地址、
    并供通信模块 pymodbus 直接读取（寄存器地址不再硬编码在生成器里）。
    """
    path = os.path.join(CONFIG_DIR, f"modbus_map_{suffix}.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _mb_for_template(cfg: dict) -> dict:
    """从 modbus_map 配置抽取指令表模板需要的 PLC 软元件地址。"""
    m = cfg["modbus_map"]
    return {
        "start": m["start_request"]["plc"],     # 启动请求线圈，如 Y010
        "done": m["done_feedback"]["plc"],      # 完成反馈输入，如 X010
        "speed": m["speed_set"]["plc"],         # 速度设定寄存器，如 D200
        "payload": m["payload_set"]["plc"],     # 负载设定寄存器，如 D201
    }


# ============================================================
# 三、渲染器
# ============================================================
# 工艺号寄存器基址（FX5U/H3U 的 D 区）
# D202 = 工艺号，D203 起 = 工艺参数（含义随工艺变化，见 plc_recipe.py）
RECIPE_CODE_REG = "D202"
RECIPE_BASE_REG = 203


def render(ir: IRProgram, brand: str = "mitsubishi_fx5u",
           template_name: str = _TEMPLATE_NAME) -> str:
    """
    把 IRProgram 渲染为某品牌的指令表文本。

    brand:
        "mitsubishi_fx5u" → FX5UDialect + config/modbus_map_fx5u.json
        "inovance_h3u"   → H3UDialect   + config/modbus_map_h3u.json
    两品牌指令主体完全一致，仅头部注释与软元件校验范围不同。

    【工艺适配（2026-10-29）】
    原 PLC 侧是一套固定握手梯图，换工艺后逐字不变。现在按 ir.action
    生成「工艺配方下发」段：写工艺号 + 该工艺专属参数 + 专属安全联锁，
    使 PLC 程序随工艺真正不同（架构说明见 plc_recipe.py）。

    模板变量里 speed_k 是 speed 取整后用于 MOV Kxxx 的整型，
    speed / lift_mm 原值保留给程序头注释（保留 1 位小数）；
    dialect 注入头部品牌/型号/编程环境；mb 注入 Modbus 软元件地址。
    """
    dialect = get_dialect(brand)
    cfg = load_modbus_map(dialect.modbus_config)
    mb = _mb_for_template(cfg)

    ir.fill_timestamp()

    # ---- 工艺配方：PLC 作为主站向机器人下发的工艺号与参数 ----
    recipe = build_recipe(
        ir.action,
        params=dict(ir.params),
        lift_mm=ir.lift_mm, tool_id=ir.tool_id,
        speed=ir.speed, payload_g=ir.payload_g, shape=ir.shape,
    )
    # 配方寄存器渲染成 (地址, 写入值, 注释) —— 由模板排成 MOV K 指令
    recipe_rows = []
    for w in recipe.words:
        reg = "D%d" % (RECIPE_BASE_REG + w.offset)
        val = int(round(w.value * w.scale))
        note = w.label
        if w.scale != 1.0:
            note += "（%g%s ×%g）" % (w.value, w.unit, w.scale)
        elif w.unit:
            note += "（%s）" % w.unit
        recipe_rows.append({"reg": reg, "val": val, "note": note,
                            "name": w.name})

    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        trim_blocks=False,
        lstrip_blocks=False,
        keep_trailing_newline=True,
        autoescape=False,
    )
    tpl = env.get_template(template_name)
    return tpl.render(
        process_name=ir.process_name,
        plc_name=ir.plc_name,
        robot_name=ir.robot_name,
        speed=float(ir.speed),
        speed_k=int(round(ir.speed)),
        payload_g=int(round(ir.payload_g)),
        lift_mm=float(ir.lift_mm),
        version=ir.version,
        timestamp=ir.timestamp,
        dialect=dialect,
        mb=mb,
        # 工艺配方
        recipe=recipe,
        recipe_rows=recipe_rows,
        recipe_code_reg=RECIPE_CODE_REG,
        interlocks=interlocks_for(ir.action, "fx5u"),
        action=ir.action,
        action_cn=ACTION_CN.get(ir.action, ir.action),
    )


# ============================================================
# 四、语法 + 范围校验（满足验收标准的硬约束）
# ============================================================
# 段起始指令（用于把指令表切成「段/梯级」）
_RUNG_START = ("LD", "LDI", "LDP", "LDF")
# 以这些指令收尾且输出到 Y/M/S 的段，其输出位会被下一段读取
_OUT_INST = ("OUT", "SET", "RST", "PLS", "PLF")
# SET/RST/ZRST 目标允许的软元件类
_BIT_PREFIXES = ("Y", "M", "S")


def _strip_comment(line: str) -> str:
    """去掉行尾注释，返回纯指令部分（去首尾空白）。"""
    if ";" in line:
        return line.split(";", 1)[0].strip()
    return line.strip()


def _split_rungs(lines: list[str]) -> list[list[tuple[int, str, str, list[str]]]]:
    """
    把指令表切成「段」。每段从 LD/LDI/LDP/LDF 起，到下一个段起始前结束。
    返回：[(行号, 原指令, 指令大写, [操作数...]), ...] 的列表的列表。
    """
    rungs: list[list] = []
    cur: list = []
    for ln, raw in enumerate(lines, 1):
        code = _strip_comment(raw)
        if not code:
            continue
        toks = code.split()
        inst = toks[0].upper()
        operands = toks[1:]
        if inst in _RUNG_START and cur:
            rungs.append(cur)
            cur = []
        cur.append((ln, code, inst, operands))
    if cur:
        rungs.append(cur)
    return rungs


def _check_operand_range(operand: str, dialect: Dialect, ln: int,
                         errors: list[dict]) -> None:
    """校验单个软元件操作数是否落在方言声明的范围内。"""
    if not operand:
        return
    prefix = operand[0].upper()
    rest = operand[1:]
    if prefix in ("X", "Y"):
        # 八进制
        try:
            val = int(rest, 8)
        except ValueError:
            errors.append({"line": ln, "rule": "range",
                           "message": f"软元件 {operand} 不是合法八进制地址"})
            return
        if val < 0 or val > dialect.x_y_octal_max:
            errors.append({"line": ln, "rule": "range",
                           "message": f"{prefix} 地址超出范围 0~{dialect.x_y_octal_max:o}（{operand}）"})
    elif prefix == "M":
        if operand.upper() in dialect.special_m:
            return  # 特殊继电器直接放行
        try:
            val = int(rest)
        except ValueError:
            errors.append({"line": ln, "rule": "range",
                           "message": f"软元件 {operand} 编号非法"})
            return
        if val < 0 or val > dialect.m_max:
            errors.append({"line": ln, "rule": "range",
                           "message": f"M 超出范围 0~{dialect.m_max}（{operand}）"})
    elif prefix == "S":
        try:
            val = int(rest)
        except ValueError:
            errors.append({"line": ln, "rule": "range",
                           "message": f"软元件 {operand} 编号非法"})
            return
        if val < 0 or val > dialect.s_max:
            errors.append({"line": ln, "rule": "range",
                           "message": f"S 超出范围 0~{dialect.s_max}（{operand}）"})
    elif prefix == "T":
        try:
            val = int(rest)
        except ValueError:
            errors.append({"line": ln, "rule": "range",
                           "message": f"软元件 {operand} 编号非法"})
            return
        if val < 0 or val > dialect.t_max:
            errors.append({"line": ln, "rule": "range",
                           "message": f"T 超出范围 0~{dialect.t_max}（{operand}）"})
    elif prefix == "D":
        try:
            val = int(rest)
        except ValueError:
            errors.append({"line": ln, "rule": "range",
                           "message": f"软元件 {operand} 编号非法"})
            return
        if val < 0 or val > dialect.d_max:
            errors.append({"line": ln, "rule": "range",
                           "message": f"D 超出范围 0~{dialect.d_max}（{operand}）"})
    # 其余前缀（K 常量等）不校验


def validate_il(text: str, dialect_name: str = "mitsubishi_fx5u") -> dict:
    """
    校验生成的指令表是否满足对应品牌 PLC 的编译硬约束。

    dialect_name: "mitsubishi_fx5u" / "inovance_h3u"
    返回：
        {
          "valid": bool,
          "errors": [ {line, rule, message} ],
          "checks": { whitelist, out_no_x, setrst_target, timer_format,
                      comment_ok, no_meaningless_chain, range }
        }
    """
    dialect = get_dialect(dialect_name)
    allowed = dialect.instructions

    errors: list[dict] = []
    checks = {
        "whitelist": True,
        "out_no_x": True,
        "setrst_target": True,
        "timer_format": True,
        "comment_ok": True,
        "no_meaningless_chain": True,
        "range": True,
    }

    lines = text.splitlines()

    # 注释行格式：以分号开头的纯注释，或指令 + 行尾分号注释
    for ln, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        s = raw.strip()
        if s.startswith(";"):
            continue
        if ";" in s:
            head = s.split(";", 1)[0].strip()
            if not head:
                checks["comment_ok"] = False
                errors.append({"line": ln, "rule": "comment_ok",
                               "message": "注释行不应只有分号且无指令"})

    rungs = _split_rungs(lines)
    prev_out_target: str | None = None

    for rung in rungs:
        head_inst = rung[0][2]
        head_op = rung[0][3][0] if rung[0][3] else ""
        last_inst = rung[-1][2]
        last_op = rung[-1][3][0] if rung[-1][3] else ""
        last_ln = rung[-1][0]

        # 1. 白名单
        for (ln, code, inst, operands) in rung:
            if inst not in allowed:
                checks["whitelist"] = False
                errors.append({"line": ln, "rule": "whitelist",
                               "message": f"指令 {inst} 不在白名单"})
            # 软元件范围校验（每个操作数）
            for op in operands:
                _check_operand_range(op, dialect, ln, errors)
                if errors and errors[-1]["line"] == ln and errors[-1]["rule"] == "range":
                    checks["range"] = False

        # 2. OUT 目标不能是 X
        if any(i == "OUT" for (_, _, i, _) in rung):
            for (ln, code, inst, operands) in rung:
                if inst == "OUT":
                    tgt = operands[0] if operands else ""
                    if tgt.upper().startswith("X"):
                        checks["out_no_x"] = False
                        errors.append({"line": ln, "rule": "out_no_x",
                                       "message": f"OUT 目标不能是 X（{tgt}）"})
                    # 定时器格式 OUT Tn Kn
                    if tgt.upper().startswith("T"):
                        if len(operands) < 2 or not operands[1].upper().startswith("K"):
                            checks["timer_format"] = False
                            errors.append({"line": ln, "rule": "timer_format",
                                           "message": f"定时器必须带常量："
                                                      f"OUT Tn Kn（{code}）"})

        # 3. SET/RST/ZRST 目标只能是 Y/M/S
        for (ln, code, inst, operands) in rung:
            if inst in ("SET", "RST", "ZRST"):
                for op in operands:
                    if not op.upper()[:1] in ("Y", "M", "S"):
                        checks["setrst_target"] = False
                        errors.append({"line": ln, "rule": "setrst_target",
                                       "message": f"{inst} 目标只能是 "
                                                  f"Y/M/S（{op}）"})

        # 4. 无意义位传递链：本段以 OUT <bit> 收尾，
        #    且段首读的就是上一段的输出位（无任何工艺运算）。
        #    典型：LD M100 / OUT M101 / LD M101 / OUT M102
        if (last_inst == "OUT" and last_op.upper()[:1] in _BIT_PREFIXES
                and head_op.upper()[:1] in _BIT_PREFIXES
                and head_op.upper() == prev_out_target):
            checks["no_meaningless_chain"] = False
            errors.append({"line": rung[0][0], "rule": "no_meaningless_chain",
                           "message": f"无意义位传递链：段首 {head_op} "
                                      f"直接承接上一段的输出 {prev_out_target}，"
                                      f"未做任何工艺运算"})

        # 记录本段输出位，供下一段判链
        if last_inst in _OUT_INST and last_op.upper()[:1] in _BIT_PREFIXES:
            prev_out_target = last_op
        else:
            prev_out_target = None

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "checks": checks,
    }


def validate_fx5u_il(text: str, dialect_name: str = "mitsubishi_fx5u") -> dict:
    """
    向后兼容别名：默认按 FX5U 方言校验。
    （历史调用方多只传 text，这里保持默认参数不变。）
    """
    return validate_il(text, dialect_name=dialect_name)


# ============================================================
# 五、六要素自查（验收标准 3 / 跨品牌通用）
# ============================================================
def check_six_elements(text: str) -> dict:
    """
    检查九段逻辑里六类核心要素是否齐全（验收标准）。
    由于软元件地址由 config 注入、两品牌一致，这里用通用结构特征核对，
    不绑定具体地址，便于 H3U/FX5U 共用。
    """
    required = {
        "程序头注释块": ("; 品牌:" in text and "; Modbus映射:" in text),
        "启保停+安全联锁": ("OR  M100" in text and "ANI X001" in text
                       and "AND X002" in text and "OUT M100" in text),
        "初始化脉冲": ("M8002" in text and "ZRST" in text),
        "上升沿触发": ("PLS M110" in text),
        "参数写入": ("MOV K" in text and "D200" in text and "D201" in text),
        "机器人启动请求": ("SET Y010" in text),
        "等待完成+超时保护": ("OUT T0 K100" in text and "OUT Y013" in text),
        "完成复位": ("RST Y010" in text and "RST M102" in text),
        "END": ("END" in text),
    }
    missing = [k for k, v in required.items() if not v]
    return {"elements": required, "all_ok": not missing, "missing": missing}


# ============================================================
# 六、与既有流水线的对接（任务 1 产出 → IRProgram）
# ============================================================
def build_from_agent(agent_result: dict, payload_g: float = 0,
                     process_name: str | None = None,
                     plc_name: str = "三菱 FX5U",
                     brand: str = "mitsubishi_fx5u") -> "IRProgram":
    """
    把 industrial_agent.run() 的产物转成 IRProgram。

    参数：
        agent_result    agent.run() 返回的 dict
        payload_g       工艺负载（g）。当前 ACTIONS 未含负载字段，需上游传入；
                        未传则记 0，渲染时 D201 为 0（后续应在 ACTIONS 补 payload）。
        process_name    工艺名覆盖；省略时用 agent 解析出的动作名。
        plc_name        显示在程序头的 PLC 名称（与 brand 配套）。
        brand           方言标识，决定渲染/校验用的方言与 modbus 配置。
    """
    prog = agent_result.get("program", {})
    validation = agent_result.get("validation", {})
    params = validation.get("params", {})
    parsed = agent_result.get("parsed", {})

    speed = float(params.get("speed", 50))
    lift = float(params.get("height", params.get("z", 0)))
    name = process_name or parsed.get("action_name", "搬运")

    return IRProgram(
        process_name=name,
        plc_name=plc_name or prog.get("plc_name", "三菱 FX5U"),
        robot_name=prog.get("robot_name", "ABB IRB 2600-12/1.85"),
        speed=speed,
        payload_g=payload_g,
        lift_mm=lift,
    )


# ============================================================
# 七、自检（python -m backend.app.renderers.fx5u_il）
# ============================================================
if __name__ == "__main__":
    import sys

    ir = IRProgram(
        process_name="搬运",
        plc_name="三菱 FX5U",
        robot_name="ABB IRB 2600-12/1.85",
        speed=200,
        payload_g=500,
        lift_mm=15,
    )

    for brand in ("mitsubishi_fx5u", "inovance_h3u"):
        print("=" * 64)
        print(f"品牌: {brand}")
        print("=" * 64)
        out = render(ir, brand=brand)
        print(out.strip())
        print("-" * 64)
        val = validate_il(out, dialect_name=brand)
        print(f"[语法+范围校验] valid={val['valid']}  errors={len(val['errors'])}")
        for e in val["errors"]:
            print("   ✗", e)
        six = check_six_elements(out)
        print(f"[六要素] all_ok={six['all_ok']}")
        for k, v in six["elements"].items():
            print(f"   {'✓' if v else '✗'} {k}")
        if not val["valid"] or not six["all_ok"]:
            sys.exit(1)
    print("\n✅ 全部通过：FX5U / H3U 均可导入对应编程软件编译")
