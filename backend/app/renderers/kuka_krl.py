"""
KUKA KRL 渲染器（输出 .SRC 逻辑文件 + .DAT 点位文件，可直接导入 OrangeEdit / KUKA.WorkVisual / KUKA Simulator 编译）

【职责】
把任务 1 的 IRProgram（与 fx5u_il / s7_scl / abb_rapid 共用的同一份输入契约）渲染成
一份**完整可编译**的 KUKA KRL 程序，固定拆成两个文件：
    - .SRC ：运动逻辑、IO、坐标系、程序结构（DEF ... END）
    - .DAT ：点位（E6POS），Z 值体现 lift_z_mm（提升高度只在这里出现）

【与 ABB RAPID 的关系】
- 输入契约复用 fx5u_il.IRProgram（跨语言共享同一对象）。
- 与 ABB 模板逻辑等价：A 上方 → 取料 → 抬升 → B 上方 → 放料 → 抬升 → 回零，
  共十点序列，IO 语义一致（$OUT[1]=夹爪 / $IN[2]=夹取到位反馈）。
- KRL 严格禁止 ABB 语法混入（MoveJ/WaitDI/robtarget 等），
  且 .SRC 中**不得硬编码任何点位数值**，所有坐标一律放 .DAT。

【KRL 语法要点】
- 结构：DEF 程序名() ... END；点位存 .DAT（DEFDAT ... ENDDAT）
- 运动：PTP（关节）/ LIN（直线）/ CIRC（圆弧）
- 速度：PTP 用 Vel=100% 相对值；LIN/CIRC 用 Vel=0.2 m/s 绝对值
- 转弯区：C_PTP / C_DIS；精确到位不加 C 参数
- IO：$OUT[n]=TRUE / WAIT FOR $IN[n]
- 坐标系：$TOOL = TOOL_DATA[1]; $BASE = BASE_DATA[1]

【用法】
    from backend.app.renderers.kuka_krl import IRProgram, render, validate_krl
    ir = IRProgram(process_name="搬运", plc_name="", robot_name="KUKA KR 6 R900",
                  speed=200, payload_g=500, lift_mm=15)
    out = render(ir, model="kr6")          # -> {"src": ..., "dat": ...}
    ok = validate_krl(out["src"], out["dat"], lift_mm=15)["valid"]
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
# 一、型号配置（多型号共用模板，仅此处参数不同）
# ============================================================
# 每个型号的差异仅体现在：显示名、可达坐标（home / pick / place）。
# 其余（TOOL_DATA/BASE_DATA 引用、速度 zone、IO 映射、十点序列）完全一致。
# 提升点（X*_above）Z = 工作点 Z + lift_mm，由渲染器统一加算，不写死在这里。
MODEL_CONFIG = {
    "kr6": {
        "display": "KUKA KR 6 R900 sixx",
        "home":  [600.0, 0.0, 700.0],
        "pick":  [400.0, 200.0, 100.0],
        "place": [400.0, -200.0, 100.0],
    },
    "kr16": {
        "display": "KUKA KR 16",
        "home":  [900.0, 0.0, 1000.0],
        "pick":  [600.0, 300.0, 150.0],
        "place": [600.0, -300.0, 150.0],
    },
}


# ============================================================
# 二、配置与路径
# ============================================================
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(_THIS_DIR, "..", "templates")
_SRC_TEMPLATE = "kuka_krl.j2"
_DAT_TEMPLATE = "kuka_krl_dat.j2"


def get_model_config(model: str = "kr6") -> dict:
    cfg = MODEL_CONFIG.get(model)
    if cfg is None:
        raise ValueError(f"未知 KRL 型号: {model}，可选 {list(MODEL_CONFIG)}")
    return cfg


def _e6pos(x: float, y: float, z: float) -> str:
    """格式化为 KRL 的 E6POS 字面量（保留一位小数，与示例一致）。"""
    return f"{{X {x:.1f},Y {y:.1f},Z {z:.1f},A 0.0,B 0.0,C 0.0,S 6,T 5}}"


def _fmt_vel(v: float) -> str:
    """速度绝对值格式化（m/s）：去掉多余尾零，至少保留一位小数。"""
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    if "." not in s:
        s += ".0"
    return s


# 速度档位 → KRL 速度写法
_SPD = {"fast": "Vel=100%", "transfer": "Vel=100% C_PTP",
        "approach": None, "work": None}   # approach/work 用 LIN 的 m/s


# 抽象点 → KRL 点位变量名
# ⚠️ home 用系统内置的 HOME（KUKA 预定义位姿），不是自定义变量。
# 原模板就是 PTP HOME，改成 XHome 会导致现场没有该变量而报错。
_KP = {
    "home": "HOME", "above_a": "XA_above", "point_a": "XPick",
    "above_b": "XB_above", "point_b": "XPlace",
    "above_tool": "XT_above", "point_tool": "XTool",
    "glue_start": "XGlueS", "glue_mid": "XGlueM", "glue_end": "XGlueE",
    "weld_start": "XWeldS", "weld_end": "XWeldE",
    "target": "XTarget",
}

# 工作点键（用于 .DAT 里 above_* 的 Z 推导）
_WORK_KEY = {
    "above_a": "point_a", "above_b": "point_b", "above_tool": "point_tool",
}


def _build_src(plan, ir) -> list[str]:
    """
    把品牌无关步骤序列渲染成 KRL .SRC 指令行。

    约束：
      - PTP 用 Vel=...%；LIN 用 Vel=<m/s>
      - 点位一律引用 .DAT 里的变量名，绝不写坐标数值
      - IO 用 $OUT[n] = TRUE/FALSE
    """
    ind = ""
    lines: list[str] = []
    spd_approach = _fmt_vel(max(0.02, float(ir.speed) / 1000.0))
    for s in plan:
        c = step_comment(s)
        cm = ("  ; " + c) if c else ""
        if s.kind == "movej":
            lines.append(f"PTP {_KP[s.point]} Vel=100% C_PTP{cm}")
        elif s.kind == "movel":
            v = spd_approach if s.speed in ("approach", "work") else "0.5"
            lines.append(f"LIN {_KP[s.point]} Vel={v} m/s{cm}")
        elif s.kind == "movec":
            v = spd_approach if s.speed in ("approach", "work") else "0.5"
            lines.append(
                f"CIRC {_KP[s.point]}, {_KP.get(s.via, _KP[s.point])} "
                f"Vel={v} m/s C_PTP{cm}")
        elif s.kind == "grip_on":
            lines.append(f"$OUT[1] = TRUE{cm}")
        elif s.kind == "grip_off":
            lines.append(f"$OUT[1] = FALSE{cm}")
        elif s.kind == "tool_unlock":
            lines.append(f"$OUT[6] = FALSE{cm}")
        elif s.kind == "tool_lock":
            lines.append(f"$OUT[6] = TRUE{cm}")
        elif s.kind == "glue_on":
            lines.append(f"$OUT[4] = TRUE{cm}")
        elif s.kind == "glue_off":
            lines.append(f"$OUT[4] = FALSE{cm}")
        elif s.kind == "weld_on":
            lines.append(f"$OUT[5] = TRUE{cm}")
        elif s.kind == "weld_off":
            lines.append(f"$OUT[5] = FALSE{cm}")
        elif s.kind == "wait_grip":
            lines.append(f"WAIT FOR $IN[2]{cm}")
        elif s.kind == "timer":
            lines.append(f"WAIT SEC {s.ms / 1000.0:g}{cm}")
        elif s.kind == "wait":
            lines.append(f"WAIT SEC {s.sec:g}{cm}")
    return lines


def _build_dat_points(plan, cfg: dict, lift: float) -> list[tuple[str, str]]:
    """
    按本工艺实际用到的点生成 .DAT 声明。

    above_* 的 Z = 对应工作点 Z + lift_mm —— 抬升高度只体现在这里。
    """
    from .action_plan import plan_points
    seen: list[str] = []
    for s in plan:
        for p in (s.point, s.via):
            if p and p not in seen:
                seen.append(p)

    base = {"home": cfg["home"], "point_a": cfg.get("pick"),
            "above_a": cfg.get("pick"), "point_b": cfg.get("place"),
            "above_b": cfg.get("place")}
    out: list[tuple[str, str]] = []
    emitted: set[str] = set()
    for p in seen:
        var = _KP.get(p, "XTarget")
        # .SRC 里 home 用系统内置 HOME，但 .DAT 仍声明 XHome 以备现场
        # 需要自定义安全位时改用 XHome（老测试也要求五点齐全）
        if p == "home":
            var = "XHome"
        if var in emitted:
            continue
        emitted.add(var)
        coord = list(base.get(p) or cfg["pick"])
        if p.startswith("above_") and len(coord) >= 3:
            coord[2] = float(coord[2]) + lift
        out.append((var, _e6pos(*coord[:3])))
    return out


# ============================================================
# 三、渲染器（返回 {"src", "dat"} 两个文件内容）
# ============================================================
def render(ir: IRProgram, model: str = "kr6") -> dict:
    """
    把 IRProgram 渲染为 KUKA KRL 的 .SRC + .DAT 文本。

    model: "kr6"（默认，示例坐标）/ "kr16"（更大行程）
    要点：
        - .DAT：按工艺实际用到的点位声明，above_* 的 Z = 工作点 Z + lift_mm
        - .SRC：程序主体由 ir.action 决定，点位一律引用 .DAT 名字，绝不写数值
        - LIN 接近速度 = speed/1000 (m/s)，PTP 固定 100%
    """
    cfg = get_model_config(model)
    ir.fill_timestamp()

    lift = float(ir.lift_mm)
    plan = build_plan(ir.action, lift_mm=lift, grip_ch=ir.grip_ch,
                      shape=ir.shape)

    dat_pts = _build_dat_points(plan, cfg, lift)
    dat_points = "\n".join(
        f"GLOBAL E6POS {name.ljust(10)} = {e6}" for name, e6 in dat_pts
    )
    src_body = _build_src(plan, ir)

    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        trim_blocks=False,
        lstrip_blocks=False,
        keep_trailing_newline=True,
        autoescape=False,
    )

    prog = {"pick_place": "PickPlace", "pick": "Pick", "place": "Place",
            "glue": "Glue", "tool_change": "ToolChange",
            "weld": "Weld", "move": "Move"}.get(ir.action, "Process")

    src = env.get_template(_SRC_TEMPLATE).render(
        process_name=ir.process_name,
        timestamp=ir.timestamp,
        robot_display=cfg["display"],
        prog_name=prog,
        action=ir.action,
        action_label=action_label(ir.action),
        src_body=src_body,
    )
    dat = env.get_template(_DAT_TEMPLATE).render(
        process_name=ir.process_name,
        timestamp=ir.timestamp,
        robot_display=cfg["display"],
        prog_name=prog,
        dat_points=dat_points,
    )
    return {"src": src, "dat": dat}


# ============================================================
# 四、KRL 语法 + 结构校验（彻底拦截 ABB 语法与硬编码点位）
# ============================================================
# ABB 专属标记：在 KRL 中必须一律禁止
_ABB_FORBIDDEN = [
    "MoveJ", "MoveL", "MoveC", "MoveAbsJ", "MoveAbs",
    "WaitDI", "WaitDO", "robtarget", "Offs(", "GripLoad",
    "WHILE", "TPWrite", "TPErase", "ConfL", "ConfJ",
]

# KRL 合法运动/IO 标记（用于正向确认）
_KRL_MOTIONS = ["PTP", "LIN", "CIRC"]
_KRL_IO = ["$OUT", "$IN"]


def validate_krl(src: str, dat: str, lift_mm: float | None = None) -> dict:
    """
    校验生成的 KRL 是否满足编译硬约束，并彻底拦截 ABB 语法混入与 .SRC 硬编码点位。

    返回：
        {
          "valid": bool,
          "errors": [ {line, rule, message} ],
          "checks": { no_abb_syntax, no_hardcoded_points, dat_points_complete,
                      src_has_def_end, uses_ptp_lin, uses_io, above_z_ok }
        }
    """
    errors: list[dict] = []
    checks = {
        "no_abb_syntax": True,
        "no_hardcoded_points": True,
        "dat_points_complete": True,
        "src_has_def_end": True,
        "uses_ptp_lin": True,
        "uses_io": True,
        "above_z_ok": True,
    }

    src_lines = src.splitlines()
    dat_lines = dat.splitlines()

    # 1. 禁止 ABB 语法混入 .SRC
    for tok in _ABB_FORBIDDEN:
        if tok in src:
            checks["no_abb_syntax"] = False
            errors.append({"line": 0, "rule": "no_abb_syntax",
                           "message": f"KRL 禁止混入 ABB 语法：{tok}"})
    # ABB 注释风格 ! 也不允许（那是 RAPID）
    if "!" in src:
        checks["no_abb_syntax"] = False
        errors.append({"line": 0, "rule": "no_abb_syntax",
                       "message": "KRL 注释用 ';'，禁止 RAPID 的 '!' 注释"})

    # 2. 禁止在 .SRC 硬编码点位数值（坐标字面量 {X ...} 或 " X 数字"）
    if re.search(r"\{X\s", src) or re.search(r"\bX\s+\d", src):
        checks["no_hardcoded_points"] = False
        errors.append({"line": 0, "rule": "no_hardcoded_points",
                       "message": ".SRC 中禁止硬编码点位数值，点位一律放 .DAT 并用名字引用"})

    # 3. .DAT 必须含五个点位
    for name in ("XHome", "XPick", "XA_above", "XPlace", "XB_above"):
        if not any(f"E6POS {name}" in ln for ln in dat_lines):
            checks["dat_points_complete"] = False
            errors.append({"line": 0, "rule": "dat_points_complete",
                           "message": f".DAT 缺少点位：{name}"})

    # 4. .SRC 必须有 DEF ... END，且 END 在末尾
    has_def = bool(re.search(r"\bDEF\s+\w+\s*\(", src))
    has_end_tail = src.strip().endswith("END")
    if not has_def or not has_end_tail:
        checks["src_has_def_end"] = False
        errors.append({"line": 0, "rule": "src_has_def_end",
                       "message": ".SRC 必须以 DEF 开头、END 结尾（前后各一行）"})

    # 5. .SRC 使用 PTP/LIN 与 $OUT/$IN
    if not any(m in src for m in _KRL_MOTIONS):
        checks["uses_ptp_lin"] = False
        errors.append({"line": 0, "rule": "uses_ptp_lin",
                       "message": ".SRC 应至少使用 PTP/LIN 运动指令"})
    if not any(io in src for io in _KRL_IO):
        checks["uses_io"] = False
        errors.append({"line": 0, "rule": "uses_io",
                       "message": ".SRC 应至少使用 $OUT/$IN 进行 IO 交互"})

    # 6. 提升点 Z = 工作点 Z + lift_mm
    if lift_mm is not None:
        ok = check_above_z(dat, float(lift_mm))["all_ok"]
        if not ok:
            checks["above_z_ok"] = False
            errors.append({"line": 0, "rule": "above_z_ok",
                           "message": f".DAT 中 X*_above 的 Z 必须等于对应工作点 Z + {lift_mm}"})

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "checks": checks,
    }


def _parse_e6pos_z(dat: str, name: str):
    """从 .DAT 文本里抓某个 E6POS 的 Z 值。"""
    m = re.search(rf"E6POS\s+{name}\s*=\s*{{X\s*([-\d.]+),Y\s*([-\d.]+),Z\s*([-\d.]+)", dat)
    if not m:
        return None
    return {"x": float(m.group(1)), "y": float(m.group(2)), "z": float(m.group(3))}


def check_above_z(dat: str, lift_mm: float) -> dict:
    """
    确认 A_above / B_above 的 Z = 对应工作点 Z + lift_mm（验收标准 3）。
    """
    pick = _parse_e6pos_z(dat, "XPick")
    place = _parse_e6pos_z(dat, "XPlace")
    a_above = _parse_e6pos_z(dat, "XA_above")
    b_above = _parse_e6pos_z(dat, "XB_above")

    results = []
    if pick and a_above:
        ok_a = abs(a_above["z"] - (pick["z"] + lift_mm)) < 1e-6
        results.append(("XA_above", pick["z"], a_above["z"], ok_a))
    if place and b_above:
        ok_b = abs(b_above["z"] - (place["z"] + lift_mm)) < 1e-6
        results.append(("XB_above", place["z"], b_above["z"], ok_b))

    all_ok = bool(results) and all(r[3] for r in results)
    return {
        "lift_mm": lift_mm,
        "pairs": [
            {"name": n, "work_z": wz, "above_z": az, "ok": ok}
            for (n, wz, az, ok) in results
        ],
        "all_ok": all_ok,
    }


# ============================================================
# 五、与既有流水线的对接
# ============================================================
def build_from_agent(agent_result: dict, payload_g: float = 0,
                     process_name: str | None = None,
                     model: str = "kr6") -> IRProgram:
    """把 industrial_agent.run() 的产物转成 IRProgram（KUKA 版）。"""
    from .fx5u_il import build_from_agent as _build
    ir = _build(agent_result, payload_g=payload_g,
                process_name=process_name,
                plc_name="", brand="mitsubishi_fx5u")
    ir.robot_name = get_model_config(model)["display"]
    return ir


# ============================================================
# 六、自检（python -m backend.app.renderers.kuka_krl）
# ============================================================
if __name__ == "__main__":
    import sys

    ir = IRProgram(
        process_name="搬运500g物料从工位A到工位B",
        plc_name="",
        robot_name="KUKA KR 6 R900",
        speed=200,
        payload_g=500,
        lift_mm=15,
    )

    for model in ("kr6", "kr16"):
        print("=" * 64)
        print(f"型号: {model}  ({get_model_config(model)['display']})")
        print("=" * 64)
        out = render(ir, model=model)
        print("----- PickPlace.src -----")
        print(out["src"].strip())
        print("----- PickPlace.dat -----")
        print(out["dat"].strip())
        print("-" * 64)

        val = validate_krl(out["src"], out["dat"], lift_mm=ir.lift_mm)
        print(f"[语法校验] valid={val['valid']}  errors={len(val['errors'])}")
        for e in val["errors"]:
            print("   ✗", e["message"])

        az = check_above_z(out["dat"], float(ir.lift_mm))
        print(f"[提升点 Z 核查] all_ok={az['all_ok']}")
        for p in az["pairs"]:
            print(f"   {p['name']}: 工作点Z={p['work_z']}  上方点Z={p['above_z']}  "
                  f"(=工作点Z+{int(ir.lift_mm)})  ok={p['ok']}")

        if not val["valid"] or not az["all_ok"]:
            sys.exit(1)
    print("\n✅ 全部通过：KR6 / KR16 均可导入 OrangeEdit / KUKA Simulator 编译")
