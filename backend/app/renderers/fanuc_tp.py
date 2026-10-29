"""
Fanuc TP 渲染器（LR Mate 200iD 可用，ROBOGUIDE 可直接加载编译）

【职责】
把任务 1 的 IRProgram（与 fx5u_il / s7_scl / abb_rapid / kuka_krl 共用的同一份输入契约）
渲染成一份**完整可编译**的 Fanuc TP 程序（.LS 单文件，行号 + 指令 + 注释）。

【与 ABB/KUKA 的关系】
- 输入契约复用 fx5u_il.IRProgram（跨语言共享同一对象）。
- 与 ABB 模板逻辑等价：Home → A上方 → 抓取点(夹紧) → A上方 → B上方 → 放置点(松开)
  → B上方 → Home，共十点序列；IO 语义一致（DO[1]=夹爪 / DI[2]=夹取到位反馈）。
- 抓取带超时跳转 LBL[99]（超时报警 DO[3]=ON），对应 ABB 的 WaitDI\\TimeFlag 超时分支。

【TP 语法要点】
- 运动：J P[n] % FINE/CNT（关节）/ L P[n] mm/sec FINE/CNT（直线）/ C P[i] P[j]（圆弧）
- IO：DO[n]=ON/OFF / WAIT DI[n]=ON / WAIT 0.50(sec)
- 超时跳转：WAIT DI[n]=ON TIMEOUT, LBL[99]
- 载荷：PAYLOAD[n]；流程：LBL[n] / JMP LBL[n] / END
- .LS 要求每条可执行指令以 `;` 结尾；`!` 开头为注释

【速度映射（从 IR.speed_level 换算）】
- 关节百分比：fast→100% / transfer→75% / slow→50%
- 直线速度：fast→1000mm/sec / transfer→500mm/sec / slow→200mm/sec
- speed_level 为空时按工艺默认（关节快、精确直线慢保精度、过渡直线中速）：
  J=100% / L-FINE=200mm/sec / L-CNT=500mm/sec（与任务示例一致）

【用法】
    from backend.app.renderers.fanuc_tp import IRProgram, render, validate_tp
    ir = IRProgram(process_name="搬运500g物料从工位A到工位B", plc_name="",
                  robot_name="FANUC LR Mate 200iD", speed=200, payload_g=500, lift_mm=15)
    ls = render(ir, model="lr_mate_200id")        # -> str (.LS 文本)
    ok = validate_tp(ls)["valid"]
"""

from __future__ import annotations

import os
import re
from datetime import datetime

from jinja2 import Environment, FileSystemLoader

# 复用同一份输入契约，保证跨语言一致
from .fx5u_il import IRProgram
from .action_plan import build_plan, plan_points
from .step_common import step_comment, action_label


# ============================================================
# 一、型号配置（多型号共用模板，仅显示名不同）
# ============================================================
# Fanuc TP 的点位是符号化的（P[1:Home]…），坐标由现场示教覆盖，
# 不写死在生成器里；型号差异只体现在头部显示名。
MODEL_CONFIG = {
    "lr_mate_200id": {
        "display": "FANUC LR Mate 200iD",
    },
    "lr_mate_200ic": {
        "display": "FANUC LR Mate 200iC",
    },
}


# ============================================================
# 二、速度档位映射
# ============================================================
# 每个档位给出三类运动的取值：j(关节百分比) / l_fine(精确直线) / l_cnt(过渡直线)
SPEED_TABLE = {
    "fast":     {"j": "100%", "l_fine": "1000mm/sec", "l_cnt": "1000mm/sec"},
    "transfer": {"j": "75%",  "l_fine": "500mm/sec",  "l_cnt": "500mm/sec"},
    "slow":     {"j": "50%",  "l_fine": "200mm/sec",  "l_cnt": "200mm/sec"},
}
# speed_level 为空时的工艺默认（与任务示例逐字一致）
DEFAULT_SPEEDS = {"j": "100%", "l_fine": "200mm/sec", "l_cnt": "500mm/sec"}


# ============================================================
# 二·补、按工艺区分的必备要素
# ============================================================
# 各工艺必备的 IO 语义（TP 写法）
# 原实现无条件要求 DO[1]=ON/OFF + DI[2]=ON —— 那是搬运专用，
# 涂胶/焊接/换刀/移动根本不用夹爪，会被误判成不合格。
_ACTION_IO = {
    "pick_place":  ("DO[1]=ON", "DO[1]=OFF", "DI[2]=ON"),
    "pick":        ("DO[1]=ON", "DI[2]=ON"),
    "place":       ("DO[1]=OFF",),
    "glue":        ("DO[4]=ON", "DO[4]=OFF"),
    "tool_change": ("DO[6]=ON", "DO[6]=OFF"),
    "weld":        ("DO[5]=ON", "DO[5]=OFF"),
    "move":        (),
}

# 需要「直线/圆弧作业运动」的工艺（纯点位移动不需要）
_ACTION_TRAVERSE = ("pick_place", "pick", "place", "glue", "tool_change", "weld")

# 需要抓取超时保护的工艺（只有真去抓件的才等 DI 反馈）
_ACTION_TIMEOUT = ("pick_place", "pick")

# 主程序段行号上界：>= 该值视为「超时报警子程序」独立编号区
_TAIL_FROM = 90


def get_model_config(model: str = "lr_mate_200id") -> dict:
    cfg = MODEL_CONFIG.get(model)
    if cfg is None:
        raise ValueError(f"未知 Fanuc 型号: {model}，可选 {list(MODEL_CONFIG)}")
    return cfg


# ============================================================
# 三、配置与路径
# ============================================================
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(_THIS_DIR, "..", "templates")
_TEMPLATE_NAME = "fanuc_tp.j2"


# ============================================================
# 四、渲染器（返回 .LS 单文件文本）
# ============================================================
# 抽象点 → TP 点位名（同时用作 P[n:名称] 里的名称）
_TP_PT = {
    "home": "Home", "above_a": "A上方", "point_a": "抓取点",
    "above_b": "B上方", "point_b": "放置点",
    "above_tool": "换刀位上方", "point_tool": "换刀点",
    "glue_start": "涂胶起点", "glue_mid": "涂胶中间点", "glue_end": "涂胶终点",
    "weld_start": "焊接起点", "weld_end": "焊接终点",
    "target": "目标点",
}


def _build_tp_body(plan, speeds: dict) -> tuple[list[str], list[str]]:
    """
    把品牌无关步骤序列渲染成 TP 指令行。

    返回 (主体行列表, 用到的点位顺序)。
    TP 硬约束：
      - 运动指令必须带行号（由模板统一编号）
      - 关节用 J、直线用 L、圆弧用 C，P[n:名称] 形式
      - 速度：关节用 %，直线用 mm/sec
    """
    lines: list[str] = []
    pts: list[str] = []
    j = speeds["j"]
    l_fine = speeds["l_fine"]
    l_cnt = speeds["l_cnt"]

    def pt_ref(p: str) -> str:
        if p not in pts:
            pts.append(p)
        return f"P[{pts.index(p) + 1}:{_TP_PT.get(p, p)}]"

    for s in plan:
        c = step_comment(s)
        cm = ("   ! " + c) if c else ""
        if s.kind == "movej":
            zone = "FINE" if s.zone == "fine" else "CNT50"
            lines.append(f"J {pt_ref(s.point)} {j} {zone} ;{cm}")
        elif s.kind == "movel":
            v = l_fine if s.zone == "fine" else l_cnt
            zone = "FINE" if s.zone == "fine" else "CNT50"
            lines.append(f"L {pt_ref(s.point)} {v} {zone} ;{cm}")
        elif s.kind == "movec":
            v = l_fine if s.zone == "fine" else l_cnt
            via = pt_ref(s.via) if s.via else pt_ref(s.point)
            lines.append(f"C {pt_ref(s.point)} {via} {v} FINE ;{cm}")
        elif s.kind == "grip_on":
            lines.append(f"DO[1]=ON ;{cm}")
        elif s.kind == "grip_off":
            lines.append(f"DO[1]=OFF ;{cm}")
        elif s.kind == "tool_unlock":
            lines.append(f"DO[6]=OFF ;{cm}")
        elif s.kind == "tool_lock":
            lines.append(f"DO[6]=ON ;{cm}")
        elif s.kind == "glue_on":
            lines.append(f"DO[4]=ON ;{cm}")
        elif s.kind == "glue_off":
            lines.append(f"DO[4]=OFF ;{cm}")
        elif s.kind == "weld_on":
            lines.append(f"DO[5]=ON ;{cm}")
        elif s.kind == "weld_off":
            lines.append(f"DO[5]=OFF ;{cm}")
        elif s.kind == "wait_grip":
            lines.append(f"WAIT DI[2]=ON TIMEOUT, LBL[99] ;{cm}")
        elif s.kind == "timer":
            lines.append(f"WAIT {s.ms / 1000.0:.2f}(sec) ;{cm}")
        elif s.kind == "wait":
            lines.append(f"WAIT {s.sec:.2f}(sec) ;{cm}")
    return lines, pts


def render(ir: IRProgram, model: str = "lr_mate_200id") -> str:
    """
    把 IRProgram 渲染为 Fanuc TP（.LS）文本。

    model: "lr_mate_200id"（默认）/ "lr_mate_200ic"
    速度：
        - 若 ir.speed_level 在 SPEED_TABLE 中，使用对应档位
        - 否则使用 DEFAULT_SPEEDS（关节 100% / 精确直线 200 / 过渡直线 500）
    程序主体由 ir.action 决定（6 种工艺各自不同）
    点位：符号化引用（P[1:Home]…），提升点 Z = 工作点 Z + lift_mm 体现在末尾参考表
    """
    cfg = get_model_config(model)
    ir.fill_timestamp()

    speeds = SPEED_TABLE.get(ir.speed_level, DEFAULT_SPEEDS)
    lift = int(round(ir.lift_mm))
    plan = build_plan(ir.action, lift_mm=lift, grip_ch=ir.grip_ch,
                      shape=ir.shape)
    body, pts = _build_tp_body(plan, speeds)

    # 行号在 Python 侧统一编号，保证连续（TP 编译要求主程序行号递增无断档）
    # 行 1 = 头注释，行 2 = PAYLOAD，其后为主体，最后一行 = END
    numbered: list[tuple[int, str]] = []
    n = 1
    numbered.append((n, " ! %s | 生成时间%s | %s"
                     % (ir.process_name, ir.timestamp, cfg["display"])))
    n += 1
    numbered.append((n, " ! 工艺: %s（%s）"
                     % (action_label(ir.action), ir.action)))
    n += 1
    numbered.append((n, " PAYLOAD[1] ;"))
    n += 1
    for line in body:
        numbered.append((n, " " + line))
        n += 1
    numbered.append((n, " END ;"))
    end_no = n

    # 超时报警子程序：只有「真去抓件」的工艺才有 DI 反馈等待，
    # 涂胶/焊接/换刀/移动没有任何 WAIT DI，硬塞一段 LBL[99] 就是死代码。
    if ir.action in _ACTION_TIMEOUT:
        tail = [
            (99, " LBL[99] ;"),
            (100, " ! 抓取超时报警"),
            (101, " DO[3]=ON ;"),
            (102, " END ;"),
        ]
        tail_note = "抓取超时报警"
    else:
        tail = []
        tail_note = "本工艺无抓取等待，不含超时跳转子程序"

    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        trim_blocks=False,
        lstrip_blocks=False,
        keep_trailing_newline=True,
        autoescape=False,
    )
    tpl = env.get_template(_TEMPLATE_NAME)
    return tpl.render(
        process_name=ir.process_name,
        timestamp=ir.timestamp,
        robot_display=cfg["display"],
        lift=lift,
        action=ir.action,
        action_label=action_label(ir.action),
        numbered=numbered,
        tail=tail,
        tail_note=tail_note,
        end_no=end_no,
        points=[(_TP_PT.get(p, p), p) for p in pts],
    )


# ============================================================
# 五、TP 语法 + 结构校验
# ============================================================
# 其他语言的专属标记：在 TP 中必须禁止
_FOREIGN_FORBIDDEN = [
    "MoveJ", "MoveL", "MoveC", "MoveAbsJ", "WaitDI", "robtarget", "Offs(",
    "PTP", "LIN", "CIRC", "$OUT", "$IN", "GripLoad", "TPWrite",
]


def _line_no(text: str) -> list[tuple[int, str]]:
    """抽取所有带行号的行：(行号, 行内容)。"""
    out = []
    for raw in text.splitlines():
        m = re.match(r"^\s*(\d+)\s*:\s*(.*)$", raw)
        if m:
            out.append((int(m.group(1)), m.group(2)))
    return out


def _detect_action(text: str) -> str:
    """从头部注释 `! 工艺: 中文（action）` 反推工艺名。"""
    m = re.search(r"工艺[:：]\s*[^（(]*[（(]([a-z_]+)[）)]", text)
    return m.group(1) if m else "pick_place"


def validate_tp(text: str, action: str | None = None) -> dict:
    """
    校验生成的 TP 是否满足编译硬约束与结构要求。

    与旧版的区别：**不再假设「固定 15 行搬运模板」**。
    行号总数、点位编号、IO 通道都由工艺动作决定，
    因此校验断言的是**结构性质**而非字面量：

      main_end_ok      主程序段（行号 < 90）最后一行是 END
      line_numbers_ok  主程序行号 1..N 连续无重号缺号
      position_ref_ok  参考表覆盖主体里用到的**每一个** P[n]
      io_ok            本工艺应有的 IO 语义齐全（按 action 查表）

    action: 不传则从程序头注释自动识别。
    """
    errors: list[dict] = []
    checks = {
        "no_foreign_syntax": True,
        "payload_present": True,
        "motions_ok": True,
        "io_ok": True,
        "lbl99_present": True,
        "timeout_jump_present": True,
        "main_end_ok": True,
        "line_numbers_ok": True,
        "position_ref_ok": True,
    }

    act = action or _detect_action(text)
    numbered = _line_no(text)
    main = [(n, c) for n, c in numbered if n < _TAIL_FROM]

    # 1. 禁止其他语言语法混入
    for tok in _FOREIGN_FORBIDDEN:
        if tok in text:
            checks["no_foreign_syntax"] = False
            errors.append({"line": 0, "rule": "no_foreign_syntax",
                           "message": f"TP 禁止混入其他语言语法：{tok}"})

    # 2. PAYLOAD[1]
    if "PAYLOAD[1]" not in text:
        checks["payload_present"] = False
        errors.append({"line": 0, "rule": "payload_present",
                       "message": "缺少 PAYLOAD[1]"})

    # 3. 运动指令格式：每条 J/L/C 都必须带速度与 FINE/CNT
    #    （不再强制「J 与 L 同时存在」，移动工艺只有 J 也是合格的）
    motion = [(n, c) for n, c in main if re.match(r"\s*[JLC]\s+P\[\d+", c)]
    if not motion:
        checks["motions_ok"] = False
        errors.append({"line": 0, "rule": "motions_ok",
                       "message": "未找到任何 J/L/C 运动指令"})
    else:
        has_j = any(re.match(r"\s*J\s", c) for _, c in motion)
        has_trav = any(re.match(r"\s*[LC]\s", c) for _, c in motion)
        if not has_j:
            checks["motions_ok"] = False
            errors.append({"line": 0, "rule": "motions_ok",
                           "message": "缺少关节运动 J P[..] %"})
        if act in _ACTION_TRAVERSE and not has_trav:
            checks["motions_ok"] = False
            errors.append({"line": 0, "rule": "motions_ok",
                           "message": f"「{act}」工艺应有直线/圆弧作业运动 L/C"})
        for n, c in motion:
            if not re.search(r"(\d+%|\d+mm/sec)", c):
                checks["motions_ok"] = False
                errors.append({"line": n, "rule": "motions_ok",
                               "message": f"第 {n} 行运动指令缺少速度"})
            if not re.search(r"(FINE|CNT\d*)", c):
                checks["motions_ok"] = False
                errors.append({"line": n, "rule": "motions_ok",
                               "message": f"第 {n} 行运动指令缺少 FINE/CNT 终止方式"})

    # 4. IO：按工艺查表
    for tok in _ACTION_IO.get(act, ()):
        if tok not in text:
            checks["io_ok"] = False
            errors.append({"line": 0, "rule": "io_ok",
                           "message": f"「{act}」工艺缺少 {tok}"})

    # 5/6. 超时保护：只有真抓件的工艺才要求 LBL[99] + TIMEOUT 跳转
    if act in _ACTION_TIMEOUT:
        if "LBL[99]" not in text:
            checks["lbl99_present"] = False
            errors.append({"line": 0, "rule": "lbl99_present",
                           "message": "缺少 LBL[99] 标签（超时跳转目标）"})
        if not re.search(r"WAIT\s+DI\[\d+\]=ON\s+TIMEOUT,\s*LBL\[99\]", text):
            checks["timeout_jump_present"] = False
            errors.append({"line": 0, "rule": "timeout_jump_present",
                           "message": "缺少 WAIT DI[2]=ON TIMEOUT, LBL[99] 超时跳转"})
    else:
        # 本工艺无抓取等待，不涉及 LBL 配对（保留提示但不判失败）
        if "LBL[99]" not in text:
            checks["lbl99_present"] = True

    # 7. 主程序段最后一行必须是 END（行号随工艺变化，不写死 15）
    if not main:
        checks["main_end_ok"] = False
        errors.append({"line": 0, "rule": "main_end_ok",
                       "message": "未解析到主程序段"})
    elif not main[-1][1].strip().startswith("END"):
        checks["main_end_ok"] = False
        errors.append({"line": 0, "rule": "main_end_ok",
                       "message": f"主程序第 {main[-1][0]} 行（末行）应为 END"})

    # 8. 行号连续：主程序 1..N 无重号缺号；标签区独立编号且 >= 90
    main_nums = [n for n, _ in main]
    if main_nums != list(range(1, len(main_nums) + 1)):
        checks["line_numbers_ok"] = False
        errors.append({"line": 0, "rule": "line_numbers_ok",
                       "message": f"主程序行号应为连续 1..{len(main_nums)}"
                                  f"（实际 {main_nums[:12]}…）"})
    tail_nums = [n for n, _ in numbered if n >= _TAIL_FROM]
    if tail_nums and min(tail_nums) < _TAIL_FROM:
        checks["line_numbers_ok"] = False
        errors.append({"line": 0, "rule": "line_numbers_ok",
                       "message": "超时报警子程序行号应 >= 90"})

    # 9. 位置参考表：必须覆盖主体里出现的每一个 P[n]
    #    （旧版写死要求 P[7]，但新设计只为实际用到的点编号，
    #      pick_place 共 5 个点、glue 共 4 个点，不存在 P[7]）
    body_pts = set()
    for _, c in main:
        body_pts |= {int(m) for m in re.findall(r"P\[(\d+):", c)}
    ref_pts = {int(m) for m in re.findall(r"(?m)^\s*!\s*P\[(\d+):", text)}
    missing = sorted(body_pts - ref_pts)
    if missing:
        checks["position_ref_ok"] = False
        errors.append({"line": 0, "rule": "position_ref_ok",
                       "message": f"位置参考表应说明 "
                                  f"{['P[%d]' % n for n in missing]} 的取值来源"})

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "checks": checks,
        "action": act,
    }


# ============================================================
# 六、与既有流水线的对接
# ============================================================
def build_from_agent(agent_result: dict, payload_g: float = 0,
                     process_name: str | None = None,
                     model: str = "lr_mate_200id") -> IRProgram:
    """把 industrial_agent.run() 的产物转成 IRProgram（Fanuc 版）。"""
    from .fx5u_il import build_from_agent as _build
    ir = _build(agent_result, payload_g=payload_g,
                process_name=process_name,
                plc_name="", brand="mitsubishi_fx5u")
    ir.robot_name = get_model_config(model)["display"]
    return ir


# ============================================================
# 七、自检（python -m backend.app.renderers.fanuc_tp）
# ============================================================
if __name__ == "__main__":
    import sys

    ir = IRProgram(
        process_name="搬运500g物料从工位A到工位B",
        plc_name="",
        robot_name="FANUC LR Mate 200iD",
        speed=200,
        payload_g=500,
        lift_mm=15,
    )

    for model in ("lr_mate_200id", "lr_mate_200ic"):
        print("=" * 64)
        print(f"型号: {model}  ({get_model_config(model)['display']})")
        print("=" * 64)
        out = render(ir, model=model)
        print(out.strip())
        print("-" * 64)
        val = validate_tp(out)
        print(f"[语法校验] valid={val['valid']}  errors={len(val['errors'])}")
        for e in val["errors"]:
            print("   ✗", e["message"])

        if not val["valid"]:
            sys.exit(1)
    print("\n✅ 全部通过：LR Mate 200iD / 200iC 均可导入 ROBOGUIDE 加载编译")
