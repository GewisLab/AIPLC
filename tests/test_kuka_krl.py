"""
KUKA KRL 渲染器测试套件

覆盖验收标准：
1. 正常渲染 .SRC + .DAT（lift=15 / payload=500）通过校验
2. ABB 语法混入 .SRC 被拦截（MoveJ / WaitDI / robtarget / ! 注释）
3. .SRC 硬编码点位数值被拦截
4. A_above / B_above 的 Z = 工作点 Z + lift_mm
5. .DAT 含五个点位；KR16 变体同样通过
"""
import sys
import os
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.renderers.kuka_krl import (
    IRProgram, render, validate_krl, check_above_z, get_model_config,
)


@pytest.fixture
def ir():
    return IRProgram(
        process_name="搬运500g物料从工位A到工位B",
        plc_name="",
        robot_name="KUKA KR 6 R900",
        speed=200,
        payload_g=500,
        lift_mm=15,
    )


def test_valid_sample_passes(ir):
    out = render(ir, model="kr6")
    val = validate_krl(out["src"], out["dat"], lift_mm=ir.lift_mm)
    assert val["valid"], val["errors"]
    assert val["checks"]["no_abb_syntax"]
    assert val["checks"]["no_hardcoded_points"]
    assert val["checks"]["dat_points_complete"]
    assert val["checks"]["src_has_def_end"]
    assert val["checks"]["uses_ptp_lin"]
    assert val["checks"]["uses_io"]


def test_kr16_variant_passes(ir):
    out = render(ir, model="kr16")
    val = validate_krl(out["src"], out["dat"], lift_mm=ir.lift_mm)
    assert val["valid"], val["errors"]
    # KR16 行程更大，Z 值应随型号变化但 above = work + lift 仍成立
    az = check_above_z(out["dat"], float(ir.lift_mm))
    assert az["all_ok"]


def test_abb_movej_rejected(ir):
    out = render(ir, model="kr6")
    bad_src = out["src"].replace("PTP XA_above", "MoveJ XA_above")
    val = validate_krl(bad_src, out["dat"], lift_mm=ir.lift_mm)
    assert not val["valid"]
    assert not val["checks"]["no_abb_syntax"]


def test_abb_waitdi_rejected(ir):
    out = render(ir, model="kr6")
    bad_src = out["src"].replace("WAIT FOR $IN[2]", "WaitDI diGripOK, 1")
    val = validate_krl(bad_src, out["dat"], lift_mm=ir.lift_mm)
    assert not val["valid"]
    assert not val["checks"]["no_abb_syntax"]


def test_abb_bang_comment_rejected(ir):
    out = render(ir, model="kr6")
    bad_src = out["src"] + "\n! this is RAPID comment\n"
    val = validate_krl(bad_src, out["dat"], lift_mm=ir.lift_mm)
    assert not val["valid"]
    assert not val["checks"]["no_abb_syntax"]


def test_hardcoded_point_in_src_rejected(ir):
    out = render(ir, model="kr6")
    # 在 .SRC 里写死一个坐标字面量，应被拦截
    bad_src = out["src"].replace(
        "LIN XPick Vel=0.2 m/s",
        "LIN {X 400.0,Y 200.0,Z 100.0,A 0.0,B 0.0,C 0.0,S 6,T 5} Vel=0.2 m/s",
    )
    val = validate_krl(bad_src, out["dat"], lift_mm=ir.lift_mm)
    assert not val["valid"]
    assert not val["checks"]["no_hardcoded_points"]


def test_dat_contains_five_points(ir):
    out = render(ir, model="kr6")
    for name in ("XHome", "XPick", "XA_above", "XPlace", "XB_above"):
        assert f"E6POS {name}" in out["dat"], f".DAT 缺少 {name}"


def test_above_z_equals_work_z_plus_lift(ir):
    out = render(ir, model="kr6")
    az = check_above_z(out["dat"], float(ir.lift_mm))
    assert az["all_ok"]
    for p in az["pairs"]:
        assert p["above_z"] == pytest.approx(p["work_z"] + ir.lift_mm)
    # 具体数值符合验收标准 3：XPick.Z=100 -> XA_above.Z=115
    pick = [l for l in out["dat"].splitlines() if "XPick" in l][0]
    above = [l for l in out["dat"].splitlines() if "XA_above" in l][0]
    assert "Z 100.0" in pick
    assert "Z 115.0" in above


def test_src_uses_only_named_points(ir):
    """确认 .SRC 中所有点位都通过 .DAT 里的名字引用，无裸露坐标。"""
    out = render(ir, model="kr6")
    for tok in ("XA_above", "XPick", "XB_above", "XPlace", "HOME"):
        assert tok in out["src"], f".SRC 未引用 {tok}"
    # 不存在 X 后紧跟数字的硬编码坐标
    import re
    assert not re.search(r"\bX\s+\d", out["src"])
    assert not re.search(r"\{X\s", out["src"])


def test_velocity_mapping(ir):
    """speed=200mm/s -> LIN 接近速度 0.2 m/s；PTP 固定 100%。"""
    out = render(ir, model="kr6")
    assert "LIN XPick Vel=0.2 m/s" in out["src"]
    assert "PTP HOME Vel=100%" in out["src"]
    assert "PTP XA_above Vel=100% C_PTP" in out["src"]
