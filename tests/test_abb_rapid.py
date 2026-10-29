"""
ABB RAPID 渲染器测试套件。

覆盖验收标准：
1. IRB2600 样例渲染 + 校验通过，负载/提升高度正确注入
2. 切换 IRB120：头部型号变化、load1 负载在额定（≤4kg）内
3. 废弃错误语法彻底禁止（mm/s / Zone= / X=/V=/Acc=）
4. WaitDI 带 \\MaxTime + \\TimeFlag；过渡点全部用 Offs()
5. 提升高度 15mm 只出现在 Offs 的 Z 参数（程序头/注释/绝对坐标均无）
"""
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.renderers.abb_rapid import (
    IRProgram, render, validate_rapid, check_lift_only_in_offs, get_model_config,
)


def _ir():
    return IRProgram(
        process_name="搬运500g物料从工位A到工位B",
        plc_name="", robot_name="ABB IRB 2600-12/1.85",
        speed=200, payload_g=500, lift_mm=15,
    )


def test_irb2600_renders_and_validates():
    out = render(_ir(), model="irb2600")
    res = validate_rapid(out, max_load_kg=get_model_config("irb2600")["max_load_kg"])
    assert res["valid"], res["errors"]
    assert '"Gripper timeout"' in out   # 含超时分支
    assert "MoveJ pHome, v500, fine" in out


def test_irb120_header_and_load_within_capacity():
    out = render(_ir(), model="irb120")
    # 头部型号变化
    assert "ABB IRB 120" in out
    assert "ABB IRB 2600" not in out
    # load1 质量 = 500g / 1000 = 0.5kg，远低于 IRB120 额定 3kg
    import re
    m = re.search(r'PERS loaddata load1 := \[([0-9.]+),', out)
    mass = float(m.group(1))
    assert mass <= 4.0, f"IRB120 负载应 ≤4kg，实际 {mass}kg"
    res = validate_rapid(out, max_load_kg=get_model_config("irb120")["max_load_kg"])
    assert res["valid"], res["errors"]


def test_forbidden_syntax_absent():
    out = render(_ir(), model="irb2600")
    assert "mm/s" not in out
    assert "Zone=" not in out and "zone=" not in out
    assert "X=" not in out
    assert " V=" not in out and " Acc=" not in out
    # 速度/zone 用常量
    assert "v100" in out and "v800" in out
    assert "fine" in out and "z50" in out


def test_waitdi_has_maxtime_timeflag():
    out = render(_ir(), model="irb2600")
    assert "\\MaxTime" in out
    assert "\\TimeFlag" in out
    # 且两者在同一行 WaitDI 指令上（排除注释行）
    waitdi_line = [l for l in out.splitlines() if "WaitDI diGripOK" in l][0]
    assert "\\MaxTime" in waitdi_line and "\\TimeFlag" in waitdi_line


def test_offs_transitions():
    out = render(_ir(), model="irb2600")
    # 4 处过渡点全部使用 Offs()，从 pPick/pPlace 推导
    offs = [l for l in out.splitlines() if "Offs(p" in l]
    assert len(offs) == 4, f"期望 4 处 Offs 过渡点，实际 {len(offs)}"
    # 终态精确点直接引用 robtarget（非绝对坐标）
    assert "MoveL pPick," in out
    assert "MoveL pPlace," in out


def test_lift_only_in_offs():
    out = render(_ir(), model="irb2600")
    lift = check_lift_only_in_offs(out, 15)
    assert lift["all_ok"], lift
    assert lift["offs_occurrences"] == 4
    assert lift["stray_occurrences"] == 0
