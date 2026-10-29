"""
工艺参数透传测试 —— 防「参数看起来通了、其实被默认值吞掉」。

【这组测试拦的是什么】
IRProgram 原先只有 speed / payload_g / lift_mm 三个通用量，
涂胶的胶量、焊接的电流、移动的 x/y/z 全都没地方放，
于是 build_recipe() 里一律走默认值：

    「移动到坐标 X=300 Y=200 Z=100」→ PLC 配方 R_y = 0
    「点焊电流 120A」              → PLC 配方 R_current = 100

程序照样生成、校验照样 passed，从界面上完全看不出参数被丢了 ——
这属于「静默降级」，比直接报错更难发现。

现在 IRProgram.params 透传上游解析结果，本文件正向锁死这条通路。
"""

from __future__ import annotations

import re

import pytest

from backend.app.renderers import fx5u_il, s7_scl
from backend.app.renderers.plc_recipe import build_recipe
from backend.app.renderers.registry import (build_ir_from_text,
                                            parse_text_fields)


def _ir(text: str):
    return build_ir_from_text(text, "三菱 FX5U", "ABB IRB 2600-12/1.85")


def _recipe_of(text: str):
    ir = _ir(text)
    return build_recipe(ir.action, params=dict(ir.params),
                        lift_mm=ir.lift_mm, tool_id=ir.tool_id,
                        speed=ir.speed, payload_g=ir.payload_g,
                        shape=ir.shape)


def _word(recipe, name):
    for w in recipe.words:
        if w.name == name:
            return w
    raise AssertionError(f"配方里没有 {name}，实际有：{[w.name for w in recipe.words]}")


# ---------------------------------------------------------------- 透传本体

def test_move_xyz_from_text():
    """三个坐标必须全部来自文本，一个都不能是默认值。"""
    r = _recipe_of("移动到坐标X=300 Y=200 Z=100")
    assert r.action == "move"
    assert _word(r, "x").value == 300
    assert _word(r, "y").value == 200, "Y 坐标被默认值 0 覆盖了"
    assert _word(r, "z").value == 100


def test_weld_current_and_time_from_text():
    r = _recipe_of("点焊作业，电流120A，时间0.8s")
    assert r.action == "weld"
    assert _word(r, "current").value == 120
    # 时间 0.8s 按 ×100 存整数，即 80
    assert _word(r, "time").value == pytest.approx(0.8)


def test_glue_amount_from_text():
    r = _recipe_of("涂胶，胶量0.8mL，胶宽5mm")
    assert r.action == "glue"
    assert _word(r, "amount").value == pytest.approx(0.8)
    assert _word(r, "width").value == pytest.approx(5)


def test_tool_id_from_text():
    r = _recipe_of("更换3号工具，高度提升15mm")
    assert r.action == "tool_change"
    assert _word(r, "tool_id").value == 3


def test_shape_circle_from_text():
    r = _recipe_of("沿直径100mm圆形轨迹涂胶")
    assert _word(r, "shape").value == 1, "「圆形」没有转成 shape=1"


def test_shape_line_default():
    r = _recipe_of("直线涂胶，胶量0.5mL")
    assert _word(r, "shape").value == 0


# ---------------------------------------------------- 参数确实写进了 PLC 程序

def test_fx5u_mov_contains_parsed_values():
    """FX5U 梯形图里 MOV 的立即数必须是解析值，不能是默认值。"""
    ir = _ir("移动到坐标X=300 Y=200 Z=100")
    code = fx5u_il.render(ir, brand="mitsubishi_fx5u")
    # 配方段 D203 = x, D204 = y, D205 = z
    assert re.search(r"MOV\s+K300\s+D203", code), "X 未写入 D203"
    assert re.search(r"MOV\s+K200\s+D204", code), "Y=200 未写入 D204"
    assert re.search(r"MOV\s+K100\s+D205", code), "Z 未写入 D205"


def test_s7_scl_assigns_parsed_values():
    ir = _ir("点焊作业，电流120A，时间0.8s")
    code = s7_scl.render(ir, cpu="s7_1200")
    assert re.search(r'"DB_Params"\.ActionCode\s*:=\s*6', code)
    assert re.search(r'"DB_Params"\.R_current\s*:=\s*120', code)
    # 0.8s ×100 = 80
    assert re.search(r'"DB_Params"\.R_time\s*:=\s*80', code)


def test_scale_applied_for_glue():
    """胶量 0.5mL 存整数会变 0，必须放大 1000 倍存。"""
    ir = _ir("涂胶，胶量0.5mL")
    code = fx5u_il.render(ir, brand="mitsubishi_fx5u")
    assert re.search(r"MOV\s+K500\s+D203", code), "胶量未按 ×1000 落成 500"


# ------------------------------------------------------------ 解析层一致性

def test_parse_text_fields_action():
    assert parse_text_fields("圆形涂胶，半径50mm")["action"] == "glue"
    assert parse_text_fields("更换2号工具")["action"] == "tool_change"
    assert parse_text_fields("点焊作业")["action"] == "weld"
    assert parse_text_fields("移动到坐标X=300")["action"] == "move"
    assert parse_text_fields("搬运500g物料")["action"] == "pick_place"


def test_panel_ir_carries_params():
    """build_ir_from_text 必须把 params 挂到 IR 上，否则渲染器读不到。"""
    ir = build_ir_from_text("移动到坐标X=300 Y=200 Z=100",
                            "三菱 FX5U", "ABB IRB 2600-12/1.85")
    assert ir.params.get("x") == 300
    assert ir.params.get("y") == 200
    assert ir.params.get("z") == 100


def test_panel_ir_lift_from_explicit_input():
    """面板上「提升 mm」输入框是显式输入，应优先于文本。"""
    ir = build_ir_from_text("涂胶，胶量0.5mL", "三菱 FX5U",
                            "ABB IRB 2600-12/1.85", lift_mm=25)
    r = build_recipe(ir.action, params=dict(ir.params), lift_mm=ir.lift_mm,
                     tool_id=ir.tool_id, speed=ir.speed,
                     payload_g=ir.payload_g, shape=ir.shape)
    assert _word(r, "height").value == 25