"""
EFORT ESTAR 渲染器测试套件
验证：渲染正确 + 语法校验能真正拦截违规（非空转）
"""
import sys
import os
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app.renderers.efort import (
    IRProgram, render, validate_efort, get_model_config,
)


def _sample_ir():
    return IRProgram(
        process_name="搬运500g物料从工位A到工位B",
        plc_name="",
        robot_name="埃夫特 ESTAR ER6A-C10",
        speed=200, payload_g=500, lift_mm=15,
    )


# ---------- 1. 正常渲染 + 校验 ----------
def test_er6a_sample_passes_validation():
    out = render(_sample_ir(), model="er6a_c10")
    val = validate_efort(out, lift_mm=15)
    assert val["valid"], val["errors"]
    # 关键结构断言
    assert "MOVJ P=1 V=100 BL=0 VBL=0" in out
    assert "DOUT DO=1 VALUE=1" in out and "DOUT DO=1 VALUE=0" in out
    assert "TIMER T=500" in out and "TIMER T=300" in out
    assert out.strip().endswith("END") or "END" in out
    assert out.count("END") >= 1


def test_er3a_and_er10a_render():
    for model in ("er3a_c60", "er10a_c10"):
        out = render(_sample_ir(), model=model)
        val = validate_efort(out, lift_mm=15)
        assert val["valid"], (model, val["errors"])
        assert get_model_config(model)["display"] in out


# ---------- 2. 跨语言语法隔离（负向）----------
@pytest.mark.parametrize("foreign", [
    "MoveJ",        # ABB
    "WaitDI",       # ABB / Fanuc
    "J P[1]",       # Fanuc
    "DO[1]=ON",     # Fanuc
    "PAYLOAD[1]",   # Fanuc
    "LBL[99]",      # Fanuc
    "PTP HOME",     # KUKA
    "LIN XPick",    # KUKA
    "$OUT[1]",      # KUKA
    "E6POS",        # KUKA
])
def test_foreign_syntax_rejected(foreign):
    out = render(_sample_ir(), model="er6a_c10")
    out = out + f"\n; injected {foreign}\n{foreign}\n"  # 注入其它语言标记
    val = validate_efort(out, lift_mm=15)
    assert not val["valid"], f"应拦截非法标记 {foreign}"
    assert not val["checks"]["no_foreign_syntax"]


# ---------- 3. 结构缺失（负向）----------
def test_missing_end_rejected():
    out = render(_sample_ir(), model="er6a_c10").replace("END", "")
    val = validate_efort(out, lift_mm=15)
    assert not val["valid"]
    assert not val["checks"]["end_ok"]


def test_missing_gripper_io_rejected():
    out = render(_sample_ir(), model="er6a_c10").replace("DOUT DO=1 VALUE=1", "DOUT DO=1 VALUE=2")
    val = validate_efort(out, lift_mm=15)
    assert not val["valid"]
    assert not val["checks"]["io_ok"]


def test_point_out_of_range_rejected():
    out = render(_sample_ir(), model="er6a_c10").replace("P=5", "P=2000")
    val = validate_efort(out, lift_mm=15)
    assert not val["valid"]
    assert not val["checks"]["p_in_range"]


# ---------- 4. 十点序列点位齐全 ----------
def test_p_sequence_1_to_5_present():
    out = render(_sample_ir(), model="er6a_c10")
    for n in (1, 2, 3, 4, 5):
        assert f"P={n}" in out, f"缺少 P={n}"


# ---------- 5. 提升高度仅出现在参考表注释 ----------
def test_lift_in_position_table():
    out = render(_sample_ir(), model="er6a_c10")
    val = validate_efort(out, lift_mm=15)
    assert val["checks"]["lift_in_table"], "P=2/P=4 的 Z 推导应含 +15mm"
    # 运动指令里不得出现 15 作为绝对坐标（只应是符号 P=n）
    for raw in out.splitlines():
        if raw.strip().startswith(("MOVJ", "MOVL")):
            assert "15" not in raw.split(";")[0], f"运动指令不应硬编码坐标: {raw}"
