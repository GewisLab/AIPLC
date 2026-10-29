"""
西门子 SCL 渲染器测试套件。

覆盖验收标准：
1. S7-1200 / S7-1500 样例通过校验与六要素等价
2. 负向：故意写违规（缺 END_IF / 缺分号 / 无 R_TRIG / 无超时）被拦截
3. S7-1200 与 S7-1500 渲染主体逐字一致，仅头部 CPU 注释不同
"""
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.renderers.s7_scl import (
    IRProgram, render, validate_scl, check_six_elements_scl,
)


def _ir():
    return IRProgram(
        process_name="搬运",
        plc_name="西门子 S7-1200",
        robot_name="ABB IRB 2600-12/1.85",
        speed=200, payload_g=500, lift_mm=15,
    )


def test_s7_1200_passes_validation():
    out = render(_ir(), cpu="s7_1200")
    val = validate_scl(out)
    assert val["valid"], val["errors"]
    six = check_six_elements_scl(out)
    assert six["all_ok"], six["missing"]


def test_s7_1500_passes_validation():
    out = render(_ir(), cpu="s7_1500")
    val = validate_scl(out)
    assert val["valid"], val["errors"]
    six = check_six_elements_scl(out)
    assert six["all_ok"], six["missing"]


def test_param_written_correctly():
    out = render(_ir(), cpu="s7_1200")
    assert '"DB_Params".Speed   := 200;' in out
    assert '"DB_Params".Payload := 500;' in out


def test_missing_end_if_rejected():
    bad = (
        'FUNCTION "F" : Void\n'
        'VERSION : 0.1\n'
        'BEGIN\n'
        '   IF TRUE THEN\n'
        '       #X := TRUE;\n'
        'END_FUNCTION\n'
    )
    res = validate_scl(bad)
    assert not res["valid"]
    assert not res["checks"]["if_end_balance"]


def test_missing_semicolon_rejected():
    bad = (
        'FUNCTION "F" : Void\n'
        'VERSION : 0.1\n'
        'BEGIN\n'
        '   #X := TRUE\n'          # 故意漏掉分号
        'END_FUNCTION\n'
    )
    res = validate_scl(bad)
    assert not res["valid"]
    assert not res["checks"]["semicolon_termination"]


def test_no_edge_detection_rejected():
    bad = (
        'FUNCTION "F" : Void\n'
        'VERSION : 0.1\n'
        'BEGIN\n'
        '   #Y := #X;\n'
        'END_FUNCTION\n'
    )
    res = validate_scl(bad)
    assert not res["checks"]["edge_detection"]


def test_no_timeout_rejected():
    bad = (
        'FUNCTION "F" : Void\n'
        'VERSION : 0.1\n'
        'BEGIN\n'
        '   #Y := #X;\n'
        'END_FUNCTION\n'
    )
    res = validate_scl(bad)
    assert not res["checks"]["timeout"]


def test_1200_1500_diff_is_header_only():
    a = render(_ir(), cpu="s7_1200").splitlines()
    b = render(_ir(), cpu="s7_1500").splitlines()
    diffs = [(i + 1, x, y) for i, (x, y) in enumerate(zip(a, b)) if x != y]
    # 仅头部 CPU 标注行不同（其余指令主体逐字一致）
    assert len(diffs) == 1, f"差异行不止 1 处: {diffs}"
    ln, x, y = diffs[0]
    assert "CPU:" in x and "CPU:" in y
