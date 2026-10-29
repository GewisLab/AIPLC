"""
H3U 渲染能力测试（验收标准）。

覆盖：
1. 同一句任务渲染两个品牌，逐行 diff 仅出现在头部注释块；
2. H3U 样例通过校验；故意写 M9000 被拦截（超范围）；
3. H3U 特有指令（IMPS 等）在 H3U 白名单内、在 FX5U 白名单外；
4. 八进制 X/Y 范围校验；
5. Modbus 配置文件结构相同、设备 IP 不同。
"""
import json
import os
import sys

import pytest

# 仓库根加入 sys.path，保证 backend.app.* 可导入
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app.renderers.fx5u_il import (  # noqa: E402
    IRProgram, render, validate_il, check_six_elements,
)
from backend.app.renderers.dialects.h3u import (  # noqa: E402
    FX5UDialect, H3UDialect, get_dialect, BASE_INSTRS, H3U_EXTRA_INSTRS,
)


def _make_ir():
    return IRProgram(
        process_name="搬运",
        plc_name="三菱 FX5U",
        robot_name="ABB IRB 2600-12/1.85",
        speed=200,
        payload_g=500,
        lift_mm=15,
    )


# ---------------------------------------------------------------
# 验收 1：同一句任务双品牌渲染，diff 仅限头部注释块
# ---------------------------------------------------------------
def test_fx5u_h3u_diff_only_in_header():
    ir = _make_ir()
    out_fx = render(ir, brand="mitsubishi_fx5u").splitlines()
    out_h3 = render(ir, brand="inovance_h3u").splitlines()

    diff_lines = [out_fx[i] for i in range(min(len(out_fx), len(out_h3)))
                  if out_fx[i] != out_h3[i]]
    # 不同行必须全部是注释行（头部注释块），主体指令逐字一致
    assert diff_lines, "两品牌渲染结果竟然完全相同，头部应至少有一行差异"
    for ln in diff_lines:
        assert ln.strip().startswith(";"), f"非头部注释行出现差异：{ln!r}"
    # 指令主体（去掉全部注释行后）必须完全一致
    body_fx = [l for l in out_fx if not l.strip().startswith(";")]
    body_h3 = [l for l in out_h3 if not l.strip().startswith(";")]
    assert body_fx == body_h3, "指令主体不一致（禁止复制新模板）"


# ---------------------------------------------------------------
# 验收 2：H3U 样例通过校验；M9000 超范围被拦截
# ---------------------------------------------------------------
def test_h3u_sample_passes_validation():
    ir = _make_ir()
    out = render(ir, brand="inovance_h3u")
    val = validate_il(out, dialect_name="inovance_h3u")
    assert val["valid"], f"H3U 样例应校验通过，实际错误：{val['errors']}"
    six = check_six_elements(out)
    assert six["all_ok"], f"六要素缺失：{six['missing']}"


def test_m9000_out_of_range_rejected():
    # 故意写 M9000（汇川 M 上限 7999），应被范围校验拦截
    bad = "LD  M9000\nOUT M9000\nEND"
    val = validate_il(bad, dialect_name="inovance_h3u")
    assert not val["valid"], "M9000 应被拦截"
    assert any(e["rule"] == "range" for e in val["errors"]), \
        f"应触发 range 规则，实际错误：{val['errors']}"


def test_fx5u_sample_still_passes():
    ir = _make_ir()
    out = render(ir, brand="mitsubishi_fx5u")
    val = validate_il(out, dialect_name="mitsubishi_fx5u")
    assert val["valid"], f"FX5U 回归失败：{val['errors']}"


# ---------------------------------------------------------------
# H3U 特有指令白名单
# ---------------------------------------------------------------
def test_h3u_extra_instructions_in_whitelist():
    h3u = get_dialect("inovance_h3u")
    for inst in H3U_EXTRA_INSTRS:
        assert inst in h3u.instructions, f"{inst} 应在 H3U 白名单内"


def test_h3u_specific_instruction_valid_only_for_h3u():
    # IMPS 是汇川特有指令
    prog = "LD  X000\nIMPS M0\nOUT M0\nEND"
    # H3U 应放行
    assert validate_il(prog, dialect_name="inovance_h3u")["valid"]
    # FX5U 白名单不含 IMPS，应拒绝
    fx = validate_il(prog, dialect_name="mitsubishi_fx5u")
    assert not fx["valid"]
    assert any(e["rule"] == "whitelist" for e in fx["errors"])


# ---------------------------------------------------------------
# 八进制 X/Y 范围
# ---------------------------------------------------------------
def test_octal_x_out_of_range_rejected():
    # X008 含非法八进制数字 8；X400 八进制=256 超出 0~377
    assert not validate_il("LD  X008\nEND", dialect_name="inovance_h3u")["valid"]
    assert not validate_il("LD  X400\nEND", dialect_name="inovance_h3u")["valid"]
    # X377 合法（八进制 255）
    assert validate_il("LD  X377\nEND", dialect_name="inovance_h3u")["valid"]


# ---------------------------------------------------------------
# Modbus 配置：结构相同、IP 不同，供 pymodbus 读取
# ---------------------------------------------------------------
def test_modbus_configs_structure_and_ip_differ():
    cfg_dir = os.path.join(ROOT, "config")
    with open(os.path.join(cfg_dir, "modbus_map_fx5u.json"), encoding="utf-8") as f:
        fx = json.load(f)
    with open(os.path.join(cfg_dir, "modbus_map_h3u.json"), encoding="utf-8") as f:
        h3 = json.load(f)

    # 结构相同
    assert set(fx.keys()) == set(h3.keys())
    assert set(fx["modbus_map"].keys()) == set(h3["modbus_map"].keys())
    # 寄存器地址（plc 软元件）相同，确保指令主体一致
    for k in fx["modbus_map"]:
        assert fx["modbus_map"][k]["plc"] == h3["modbus_map"][k]["plc"]
    # 设备 IP 不同
    assert fx["device"]["ip"] != h3["device"]["ip"]
    # 模型标识不同
    assert fx["model"] != h3["model"]


def test_renderer_loads_modbus_from_config():
    # 渲染器从 config 注入地址，不依赖硬编码
    ir = _make_ir()
    out = render(ir, brand="inovance_h3u")
    assert "Y010" in out and "X010" in out and "D200" in out and "D201" in out
