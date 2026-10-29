"""
validator 包测试套件（Task 7 验收）

验收目标：
  1. 每品牌 ≥1 条正确样例通过（overall == "passed"）
  2. 每品牌 ≥1 条故意错误样例被拦截（overall != "passed"，即不再是无脑放行）
  3. 4 PLC × 5 机器人 = 20 组合全部能生成 + 通过校验（两端 overall == "passed"）

校验器族（family）与型号（model_id）映射见 backend/app/renderers/registry.py。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app.renderers.registry import MODELS, render_model, _build_ir
from backend.app.validator.registry import validate_code

PLC_IDS = [k for k, v in MODELS.items() if v["category"] == "plc"]
ROBOT_IDS = [k for k, v in MODELS.items() if v["category"] == "robot"]

SAMPLE_TEXT = "搬运500g物料从工位A到工位B，高度提升15mm"


def _render_validate(model_id, text=SAMPLE_TEXT, lift_mm=15):
    """渲染某型号程序并校验，返回 (render_dict, Report)。"""
    m = MODELS[model_id]
    ir = _build_ir(text, m["name"], "测试机器人",
                   speed=200, payload_g=500, lift_mm=lift_mm)
    rd = render_model(model_id, ir)
    if rd["family"] == "krl":
        rep = validate_code("krl", rd["code"], dat=rd["dat"])
    elif rd["family"] == "efort":
        rep = validate_code("efort", rd["code"], lift_mm=int(round(lift_mm)))
    else:
        rep = validate_code(rd["family"], rd["code"])
    return rd, rep


def _revalidate(rd, bad_code, lift_mm=15):
    """对注入故障后的代码重新校验。"""
    if rd["family"] == "krl":
        return validate_code("krl", bad_code, dat=rd["dat"])
    if rd["family"] == "efort":
        return validate_code("efort", bad_code, lift_mm=lift_mm)
    return validate_code(rd["family"], bad_code)


def _fmt_fail(rep, label):
    items = "\n".join(
        f"  - {i.item}: passed={i.passed} ({i.severity}) {i.detail}"
        for i in rep.items
    )
    return f"[{label}] overall={rep.overall}\n{items}"


# ---------- 1. 每品牌正例：生成即通过 ----------
# family -> 代表型号
POSITIVE = {
    "fx5u_il": "mitsubishi_fx5u",
    "h3u_il": "inovance_h3u",
    "scl": "siemens_s7_1200",
    "rapid": "abb_irb2600",
    "krl": "kuka_kr6",
    "tp": "fanuc_lr_mate_200id",
    "efort": "efort_er6a_c10",
}


@pytest.mark.parametrize("family,model_id", list(POSITIVE.items()))
def test_positive_passes(family, model_id):
    rd, rep = _render_validate(model_id)
    assert rep.overall == "passed", _fmt_fail(rep, f"{family}/{model_id}")


# ---------- 2. 每品牌反例：故意错误被拦截 ----------
# family -> (型号, 注入的故障代码)
# 注入的都是「其它语言混入 / 语法越界」这类明确错误，验证校验器不是空转。
NEGATIVE = {
    "fx5u_il": ("mitsubishi_fx5u", "OUT X0\n"),       # OUT 指向输入点 X（语法错误）
    "h3u_il": ("inovance_h3u", "OUT X0\n"),          # 同上
    "scl": ("siemens_s7_1200", "MoveJ pX;\n"),       # 混入 RAPID 语法
    "rapid": ("abb_irb2600", "PTP HOME\n"),          # 混入 KUKA 语法
    "krl": ("kuka_kr6", "MoveJ pX;\n"),              # 混入 RAPID 语法
    "tp": ("fanuc_lr_mate_200id", "MoveJ pX\n"),     # 混入 RAPID 语法
    "efort": ("efort_er6a_c10", "MoveJ pX;\n"),      # 混入 RAPID 语法
}


@pytest.mark.parametrize("family, payload", list(NEGATIVE.items()))
def test_negative_rejected(family, payload):
    model_id, inject = payload
    rd, rep = _render_validate(model_id)
    bad = rd["code"] + "\n" + inject
    bad_rep = _revalidate(rd, bad)
    assert bad_rep.overall != "passed", (
        f"{family} 故障未被拦截:\n" + _fmt_fail(bad_rep, f"{family}/{model_id}")
    )


# ---------- 3. FX5U 双线圈专项：告警（warn）而非致命 ----------
def test_fx5u_double_coil_warns():
    rd, rep = _render_validate("mitsubishi_fx5u")
    bad = rd["code"] + "\nOUT Y010\nOUT Y010\n"
    bad_rep = validate_code("fx5u_il", bad)
    assert bad_rep.overall == "warning", _fmt_fail(bad_rep, "fx5u double coil")
    dbl = [i for i in bad_rep.items if i.item == "双线圈检测"]
    assert dbl, "应包含『双线圈检测』校验项"
    assert not dbl[0].passed, "双线圈应被标记为未通过"
    assert dbl[0].severity == "warn", "双线圈应为告警级别"


# ---------- 4. 20 组合全部生成 + 通过 ----------
def test_twenty_combos_generate_and_pass():
    failures = []
    for pid in PLC_IDS:
        for rid in ROBOT_IDS:
            pm = MODELS[pid]
            rm = MODELS[rid]
            ir = _build_ir(SAMPLE_TEXT, pm["name"], rm["name"])

            pr = render_model(pid, ir)
            if pr["family"] == "efort":
                pre = validate_code("efort", pr["code"], lift_mm=15)
            else:
                pre = validate_code(pr["family"], pr["code"])
            if pre.overall != "passed":
                failures.append((pid, "plc", pre.overall))

            rr = render_model(rid, ir)
            if rr["family"] == "krl":
                rre = validate_code("krl", rr["code"], dat=rr["dat"])
            elif rr["family"] == "efort":
                rre = validate_code("efort", rr["code"], lift_mm=15)
            else:
                rre = validate_code(rr["family"], rr["code"])
            if rre.overall != "passed":
                failures.append((rid, "robot", rre.overall))

    assert not failures, f"以下组合未通过校验: {failures}"


# ---------- 5. 指令覆盖数注册完整（前端『支持型号』面板数据源）----------
def test_coverage_registered():
    from backend.app.validator.registry import coverage
    cov = coverage()
    for fam in ("fx5u_il", "h3u_il", "scl", "rapid", "krl", "tp", "efort"):
        assert cov.get(fam, 0) > 0, f"{fam} 指令覆盖数为 0"
