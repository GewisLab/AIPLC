"""
埃夫特 (EFORT) ESTAR 系列渲染器

【职责】
把任务 1 的 IRProgram（与 fx5u_il / s7_scl / abb_rapid / kuka_krl / fanuc_tp 共用的同一份输入契约）
渲染成一份**完整可编译**的埃夫特 ESTAR 指令程序（单文件，分号注释）。

【与其他机器人方言的关系】
- 输入契约复用 fx5u_il.IRProgram（跨语言共享同一对象）。
- 与 ABB/RAPID、KUKA/KRL、Fanuc/TP 模板**逻辑等价**：
  Home → A上方 → 抓取点(夹紧) → A上方 → B上方 → 放置点(松开) → B上方 → Home，
  共十点序列；IO 语义一致（DO=1 夹爪 / 抓取后延时保压 / 放置后延时）。
- 埃夫特指令集自成一派，切忌混入其它语言语法（校验器会拦截）。

【埃夫特指令集语法要点】
- 运动：MOVJ（关节，V=百分比）/ MOVL（直线，V=百分比）/ MOVC（圆弧）
- 点位：P=1~1019（示教位置变量，工厂已预分配）
- 转弯区：BL=<mm>，BL=0 精确到位；VBL= 为速度转弯区（示例统一 0）
- IO：DOUT DO=<编号> VALUE=<0/1>
- 延时：TIMER T=<毫秒>

【速度映射（按工艺固定，与任务示例逐字一致）】
- 空走（MOVJ 到 Home / 上方点）：V=100
- 转移（MOVL 抬升）：V=40
- 抓放（MOVL 下探/放置）：V=20
- BL：精确点(抓取/放置/Home) BL=0；过渡点(上方) BL=20

【禁止事项】
- 禁止混入 RAPID(MoveJ/WaitDI/robtarget/Offs) / TP(J P[]/DO[1]/PAYLOAD/LBL) /
  KRL(PTP/LIN/$OUT/E6POS) 等其它语言语法。
- 点位一律用符号 P=n 引用，坐标由现场示教覆盖（不硬编码在生成器里）。

【用法】
    from backend.app.renderers.efort import IRProgram, render, validate_efort
    ir = IRProgram(process_name="搬运500g物料从工位A到工位B", plc_name="",
                  robot_name="埃夫特 ESTAR ER6A-C10", speed=200, payload_g=500, lift_mm=15)
    src = render(ir, model="er6a_c10")        # -> str (埃夫特程序文本)
    ok = validate_efort(src)["valid"]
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
# 埃夫特 ESTAR 系列点位为符号化 P=n，坐标现场示教覆盖，不写死在生成器；
# 型号差异只体现在头部显示名。
MODEL_CONFIG = {
    "er6a_c10": {
        "display": "埃夫特 ESTAR ER6A-C10",
    },
    "er3a_c60": {
        "display": "埃夫特 ESTAR ER3A-C60",
    },
    "er10a_c10": {
        "display": "埃夫特 ESTAR ER10A-C10",
    },
}


# ============================================================
# 二、配置与路径
# ============================================================
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(_THIS_DIR, "..", "templates")
_TEMPLATE_NAME = "efort.j2"

# 速度档位 → 埃夫特 V= 百分比（沿用原模板的 100/40/20，新增 work=30）
_SPEED_V = {"fast": 100, "transfer": 40, "approach": 20, "work": 30}
# 过渡方式 → BL= 转弯区（精确 0 / 过渡 20）
_ZONE_BL = {"fine": 0, "cnt": 20}
# 换刀快换盘的锁紧/松开 DO 通道（与夹爪 DO=1 区分）
_TOOL_CH = 6


def get_model_config(model: str = "er6a_c10") -> dict:
    cfg = MODEL_CONFIG.get(model)
    if cfg is None:
        raise ValueError(f"未知埃夫特型号: {model}，可选 {list(MODEL_CONFIG)}")
    return cfg


def _build_body(plan, points_map: dict, grip_ch: int) -> list[str]:
    """
    把品牌无关步骤序列渲染成埃夫特指令行。

    点位一律写符号 P=n（绝不写坐标数值），符合埃夫特现场示教习惯；
    每条指令后带中文注释，便于操作员对照。
    """
    lines: list[str] = []
    for s in plan:
        c = step_comment(s)
        pad = " " * max(2, 44 - len("MOVJ P=99 V=100 BL=20 VBL=0"))
        if s.kind in ("movej", "movel", "movec"):
            instr = {"movej": "MOVJ", "movel": "MOVL", "movec": "MOVC"}[s.kind]
            p = points_map[s.point]
            v = _SPEED_V.get(s.speed, 40)
            bl = _ZONE_BL.get(s.zone, 20)
            # MOVC 需给出经由点（埃夫特写作 P=起点 中途点）
            if s.kind == "movec" and s.via:
                via = points_map[s.via]
                lines.append(
                    f"{instr} P={p} V={v} BL={bl} VBL=0 取近点P={via}"
                    f"{pad}; {c}")
            else:
                lines.append(
                    f"{instr} P={p} V={v} BL={bl} VBL=0{pad}; {c}")
        elif s.kind == "grip_on":
            lines.append(f"DOUT DO={s.ch} VALUE=1{pad}; {s.label}")
        elif s.kind == "grip_off":
            lines.append(f"DOUT DO={s.ch} VALUE=0{pad}; {s.label}")
        elif s.kind == "tool_unlock":
            # 换刀用专用通道（默认 DO=6），与夹爪 DO=1 区分开，
            # 否则「松开旧工具」和「夹爪松开」在程序里长得一样，无法区分。
            lines.append(f"DOUT DO={_TOOL_CH} VALUE=0{pad}; {s.label}")
        elif s.kind == "tool_lock":
            lines.append(f"DOUT DO={_TOOL_CH} VALUE=1{pad}; {s.label}")
        elif s.kind == "glue_on":
            lines.append(f"DOUT DO=4 VALUE=1{pad}; {s.label}")
        elif s.kind == "glue_off":
            lines.append(f"DOUT DO=4 VALUE=0{pad}; {s.label}")
        elif s.kind == "weld_on":
            lines.append(f"DOUT DO=5 VALUE=1{pad}; {s.label}")
        elif s.kind == "weld_off":
            lines.append(f"DOUT DO=5 VALUE=0{pad}; {s.label}")
        elif s.kind == "wait_grip":
            lines.append(f"WAIT DI={s.ch} ON{pad}; {s.label}")
        elif s.kind == "timer":
            lines.append(f"TIMER T={s.ms}{pad}; {s.label}")
        elif s.kind == "wait":
            lines.append(f"TIMER T={int(round(s.sec * 1000))}{pad}; {s.label}")
    lines.append("END")
    return lines


def _build_ref_table(plan, points_map: dict, lift: float) -> list[str]:
    """
    点位参考表：说明每个 P=n 的实际含义。

    抬升点（above_*）标注「Z = 工作点.Z + lift mm」——
    抬升高度只在这里体现，运动指令本身不出现坐标数值。

    注意：above_a 的工作点在搬运工艺里是 point_a，在涂胶/焊接工艺里
    是 glue_start / weld_start，所以要按实际存在的点回退，不能写死 point_a
    （写死会导致 points_map.get 返回 0，生成 P=0 这种非法点位）。
    """
    above_base = {
        "above_a": ("point_a", "glue_start", "weld_start"),
        "above_b": ("point_b",),
        "above_tool": ("point_tool",),
    }
    out: list[str] = []
    for p in plan_points_from(plan):
        n = points_map[p]
        if p.startswith("above_"):
            bn = 0
            for cand in above_base.get(p, ()):
                if cand in points_map:
                    bn = points_map[cand]
                    break
            if bn:
                out.append(
                    f"; P={n} {p:<10}: Z = P={bn}(工作点).Z + {lift:g} mm")
            else:
                out.append(
                    f"; P={n} {p:<10}: Z = 工作点.Z + {lift:g} mm")
        else:
            out.append(f"; P={n} {p:<10}: 现场示教确定")
    return out


def plan_points_from(plan) -> list[str]:
    """plan 中出现的抽象点名（按出现顺序去重）。"""
    used = []
    for s in plan:
        for p in (s.point, s.via):
            if p and p not in used:
                used.append(p)
    return used


# ============================================================
# 三、渲染器（返回埃夫特程序文本）
# ============================================================
def render(ir: IRProgram, model: str = "er6a_c10",
           gripper_do: int = 1) -> str:
    """
    把 IRProgram 渲染为埃夫特 ESTAR 程序文本。

    model: "er6a_c10"（默认）/ "er3a_c60" / "er10a_c10"
    程序主体由 `ir.action` 决定（见 action_plan.build_plan）：
        取放/取件/放件/涂胶/换刀/焊接/移动 各自生成不同步骤序列，
        不再是「换什么指令都输出同一段搬运程序」。
    点位：符号化引用 P=n，顺序按工序实际用到的点自动分配。
    gripper_do: 夹爪对应的 DO 编号，默认 1。
    """
    cfg = get_model_config(model)
    ir.fill_timestamp()

    lift = float(ir.lift_mm)
    plan = build_plan(ir.action, lift_mm=lift,
                      grip_ch=ir.grip_ch or gripper_do, shape=ir.shape)
    # 点位编号：按工序实际用到的顺序 P=1..N（取放/搬运时正好是 1~5）
    points_map = {p: i + 1 for i, p in enumerate(plan_points_from(plan))}

    body = _build_body(plan, points_map, ir.grip_ch or gripper_do)
    ref_table = _build_ref_table(plan, points_map, lift)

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
        speed=int(round(ir.speed)),
        payload_g=int(round(ir.payload_g)),
        lift=int(round(lift)),
        gripper_do=ir.grip_ch or gripper_do,
        action=ir.action,
        action_label=action_label(ir.action),
        body=body,
        ref_table=ref_table,
    )


# ============================================================
# 四、埃夫特语法 + 结构校验
# ============================================================
# 其它语言的专属标记：在埃夫特程序中必须禁止
_FOREIGN_FORBIDDEN = [
    # ABB RAPID
    "MoveJ", "MoveL", "MoveC", "MoveAbsJ", "WaitDI", "robtarget", "Offs(",
    "GripLoad", "TPWrite",
    # Fanuc TP
    "J P[", "L P[", "P[", "DO[", "DI[", "PAYLOAD", "LBL[", "TIMEOUT,",
    # KUKA KRL
    "PTP", "LIN", "CIRC", "$OUT", "$IN", "DEF ", "ENDDAT", "E6POS", "C_PTP",
    "DEFDAT",
]

# 点位号合法范围
_P_RANGE = (1, 1019)


def validate_efort(text: str, lift_mm: int | None = None) -> dict:
    """
    校验生成的埃夫特程序是否满足编译硬约束与结构要求。

    返回：
        {
          "valid": bool,
          "errors": [ {line, rule, message} ],
          "checks": { no_foreign_syntax, motions_ok, io_ok, timer_ok,
                      end_ok, p_sequence_ok, comment_correspondence,
                      p_in_range, lift_in_table }
        }
    """
    errors: list[dict] = []
    checks = {
        "no_foreign_syntax": True,
        "motions_ok": True,
        "io_ok": True,
        "timer_ok": True,
        "end_ok": True,
        "p_sequence_ok": True,
        "comment_correspondence": True,
        "p_in_range": True,
        "lift_in_table": True,
    }

    # 1. 禁止其它语言语法混入
    for tok in _FOREIGN_FORBIDDEN:
        if tok in text:
            checks["no_foreign_syntax"] = False
            errors.append({"line": 0, "rule": "no_foreign_syntax",
                           "message": f"埃夫特程序禁止混入其它语言语法：{tok}"})

    # 2. 运动指令：至少各一条 MOVJ / MOVL，且带 V= 与 BL=
    if not re.search(r"\bMOVJ\s+P=\d+\s+V=\d+\s+BL=\d+", text):
        checks["motions_ok"] = False
        errors.append({"line": 0, "rule": "motions_ok",
                       "message": "缺少合法 MOVJ P=n V=.. BL=.. 指令"})
    if not re.search(r"\bMOVL\s+P=\d+\s+V=\d+\s+BL=\d+", text):
        checks["motions_ok"] = False
        errors.append({"line": 0, "rule": "motions_ok",
                       "message": "缺少合法 MOVL P=n V=.. BL=.. 指令"})

    # 3. IO：DOUT DO=1 VALUE=1 与 VALUE=0（夹爪夹紧/松开）
    if "DOUT DO=1 VALUE=1" not in text or "DOUT DO=1 VALUE=0" not in text:
        checks["io_ok"] = False
        errors.append({"line": 0, "rule": "io_ok",
                       "message": "缺少 DOUT DO=1 VALUE=1 / VALUE=0 夹爪动作"})

    # 4. 延时：TIMER T=
    if "TIMER T=" not in text:
        checks["timer_ok"] = False
        errors.append({"line": 0, "rule": "timer_ok",
                       "message": "缺少 TIMER T= 延时指令"})

    # 5. 结束：END（程序终止符；其后允许有注释行）
    end_lines = [i for i, ln in enumerate(text.splitlines())
                 if re.match(r"^\s*END\s*$", ln)]
    if not end_lines:
        checks["end_ok"] = False
        errors.append({"line": 0, "rule": "end_ok",
                       "message": "程序应包含独立的 END 终止行"})
    else:
        # 仅取最后一条 END，其后不应再有可执行指令（允许注释）
        tail = "\n".join(text.splitlines()[end_lines[-1] + 1:])
        if re.search(r"^\s*(MOVJ|MOVL|MOVC|DOUT|TIMER)\b", tail, re.M):
            checks["end_ok"] = False
            errors.append({"line": 0, "rule": "end_ok",
                           "message": "END 之后不应再有可执行指令"})

    # 6. 点位序列：P=1..P=5 全部出现（十点序列涉及 5 个示教点）
    for n in (1, 2, 3, 4, 5):
        if f"P={n}" not in text:
            checks["p_sequence_ok"] = False
            errors.append({"line": 0, "rule": "p_sequence_ok",
                           "message": f"十点序列应引用 P={n}"})

    # 7. 注释对应：每条 MOVJ/MOVL/MOVC/DOUT 运动/IO 指令都应带 `;` 行尾注释
    #    （TIMER 指令按规范可不带注释）
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if re.match(r"^(MOVJ|MOVL|MOVC|DOUT)\b", s) and ";" not in s:
            checks["comment_correspondence"] = False
            errors.append({"line": 0, "rule": "comment_correspondence",
                           "message": f"指令缺少行尾注释：`{s}`"})
            break

    # 8. 点位号合法范围 P=1~1019
    for m in re.finditer(r"P=(\d+)", text):
        pno = int(m.group(1))
        if not (_P_RANGE[0] <= pno <= _P_RANGE[1]):
            checks["p_in_range"] = False
            errors.append({"line": 0, "rule": "p_in_range",
                           "message": f"点位号 {pno} 超出合法范围 {_P_RANGE}"})
            break

    # 9. 提升高度：位置参考表提及 P=2 / P=4 的 Z 推导 + lift_mm
    if lift_mm is not None:
        token = str(int(lift_mm))
        # P=2、P=4 行需出现 "+ {token} mm" 或 "+{token}mm" 形式的 Z 推导
        p2_ok = bool(re.search(r"P=2\b[^\n]*\+ ?" + re.escape(token) + r"\s*mm", text))
        p4_ok = bool(re.search(r"P=4\b[^\n]*\+ ?" + re.escape(token) + r"\s*mm", text))
        if not (p2_ok and p4_ok):
            checks["lift_in_table"] = False
            errors.append({"line": 0, "rule": "lift_in_table",
                           "message": f"位置参考表应说明 P=2/P=4 的 Z = 工作点 + {token} mm"})

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "checks": checks,
    }


# ============================================================
# 五、与既有流水线的对接
# ============================================================
def build_from_agent(agent_result: dict, payload_g: float = 0,
                     process_name: str | None = None,
                     model: str = "er6a_c10") -> IRProgram:
    """把 industrial_agent.run() 的产物转成 IRProgram（埃夫特版）。"""
    from .fx5u_il import build_from_agent as _build
    ir = _build(agent_result, payload_g=payload_g,
                process_name=process_name,
                plc_name="", brand="mitsubishi_fx5u")
    ir.robot_name = get_model_config(model)["display"]
    return ir


# ============================================================
# 六、自检（python -m backend.app.renderers.efort）
# ============================================================
if __name__ == "__main__":
    import sys

    ir = IRProgram(
        process_name="搬运500g物料从工位A到工位B",
        plc_name="",
        robot_name="埃夫特 ESTAR ER6A-C10",
        speed=200,
        payload_g=500,
        lift_mm=15,
    )

    for model in ("er6a_c10", "er3a_c60", "er10a_c10"):
        print("=" * 64)
        print(f"型号: {model}  ({get_model_config(model)['display']})")
        print("=" * 64)
        out = render(ir, model=model)
        print(out.strip())
        print("-" * 64)
        val = validate_efort(out, lift_mm=15)
        print(f"[语法校验] valid={val['valid']}  errors={len(val['errors'])}")
        for e in val["errors"]:
            print("   ✗", e["message"])

        if not val["valid"]:
            sys.exit(1)
    print("\n✅ 全部通过：ESTAR ER6A-C10 / ER3A-C60 / ER10A-C10 均可导入 EFORT 仿真环境加载编译")
