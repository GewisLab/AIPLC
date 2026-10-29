"""
Fanuc TP 渲染器测试套件

覆盖验收标准：
1. 正常渲染 .LS（lift=15 / payload=500）通过校验
2. 行号从 1 起连续、主程序段末行为 END、超时跳转 LBL[99] 存在
3. 其他语言语法混入被拦截（MoveJ / PTP / $OUT / WaitDI 等）
4. 速度档位映射（speed_level: fast/transfer/slow）
5. 位置参考表覆盖主体里用到的每一个 P[n]，并说明抬升点的 Z 推导
6. 六种工艺各自生成**不同的程序主体**（这是本轮改造的核心目的：
   换命令不能只换头部注释，主体必须真的变）
"""
import os
import re
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest

from backend.app.renderers.fanuc_tp import (
    IRProgram, render, validate_tp, SPEED_TABLE, DEFAULT_SPEEDS, get_model_config,
)


# ============================================================
# 小工具：从生成文本里取结构化信息
# ============================================================
def _main_lines(ls: str) -> list[tuple[int, str]]:
    """主程序段（行号 < 90）的 (行号, 内容)。"""
    out = []
    for raw in ls.splitlines():
        m = re.match(r"^\s*(\d+)\s*:\s*(.*)$", raw)
        if m and int(m.group(1)) < 90:
            out.append((int(m.group(1)), m.group(2)))
    return out


def _pt_of(ls: str, name: str) -> int:
    """取点位名对应的 P 编号，例如 _pt_of(ls, "A上方") -> 2。"""
    m = re.search(r"P\[(\d+):%s\]" % re.escape(name), ls)
    assert m, f"程序里没有点位 {name}"
    return int(m.group(1))


@pytest.fixture
def ir():
    return IRProgram(
        process_name="搬运500g物料从工位A到工位B",
        plc_name="",
        robot_name="FANUC LR Mate 200iD",
        speed=200,
        payload_g=500,
        lift_mm=15,
    )


# ============================================================
# 一、基础可编译性
# ============================================================
def test_valid_sample_passes(ir):
    ls = render(ir, model="lr_mate_200id")
    val = validate_tp(ls)
    assert val["valid"], val["errors"]
    for k in ("no_foreign_syntax", "payload_present", "motions_ok", "io_ok",
              "lbl99_present", "timeout_jump_present", "main_end_ok",
              "line_numbers_ok", "position_ref_ok"):
        assert val["checks"][k], (k, val["errors"])


def test_line_numbers_continuous_and_end_and_lbl99(ir):
    ls = render(ir)
    main = _main_lines(ls)

    # 行号从 1 起连续无重号缺号（总行数随工艺变化，不写死 15）
    nums = [n for n, _ in main]
    assert nums == list(range(1, len(nums) + 1)), nums

    # 主程序段末行是 END
    assert main[-1][1].strip().startswith("END")

    # 超时报警子程序独立编号，>= 90
    tail = [int(m) for m in re.findall(r"(?m)^\s*(\d+)\s*:\s*LBL\[99\]", ls)]
    assert tail and min(tail) >= 90

    # LBL[99] 与超时跳转语句配对
    assert "LBL[99]" in ls
    assert "WAIT DI[2]=ON TIMEOUT, LBL[99]" in ls


def test_foreign_syntax_rejected(ir):
    ls = render(ir)
    bad = ls.replace("J P[1:Home]", "MoveJ P[1:Home]")
    val = validate_tp(bad)
    assert not val["valid"]
    assert not val["checks"]["no_foreign_syntax"]


def test_missing_lbl99_rejected(ir):
    ls = render(ir).replace("LBL[99]", "LBL[88]")
    val = validate_tp(ls)
    assert not val["valid"]
    assert not val["checks"]["lbl99_present"]


def test_main_end_replaced_rejected(ir):
    """把主程序段的 END 换成跳转，应判不合格（不依赖固定行号）。"""
    ls = render(ir)
    end_no = _main_lines(ls)[-1][0]
    bad = ls.replace(f"{end_no}: END ;", f"{end_no}: JMP LBL[1] ;")
    assert bad != ls
    val = validate_tp(bad)
    assert not val["valid"]
    assert not val["checks"]["main_end_ok"]


# ============================================================
# 二、速度档位
# ============================================================
def _assert_speed(ls: str, speeds: dict):
    """按档位断言：关节用 %，精确直线用 l_fine，过渡直线用 l_cnt。"""
    above_a = _pt_of(ls, "A上方")
    grab = _pt_of(ls, "抓取点")
    assert f"J P[1:Home] {speeds['j']} FINE" in ls
    assert f"L P[{grab}:抓取点] {speeds['l_fine']} FINE" in ls
    assert f"L P[{above_a}:A上方] {speeds['l_cnt']} CNT50" in ls


def test_speed_level_fast(ir):
    ir.speed_level = "fast"
    ls = render(ir)
    _assert_speed(ls, SPEED_TABLE["fast"])
    val = validate_tp(ls)
    assert val["valid"], val["errors"]


def test_speed_level_transfer(ir):
    ir.speed_level = "transfer"
    ls = render(ir)
    _assert_speed(ls, SPEED_TABLE["transfer"])
    val = validate_tp(ls)
    assert val["valid"], val["errors"]


def test_speed_level_slow(ir):
    ir.speed_level = "slow"
    ls = render(ir)
    _assert_speed(ls, SPEED_TABLE["slow"])
    val = validate_tp(ls)
    assert val["valid"], val["errors"]


def test_default_matches_example_speeds(ir):
    # 默认（speed_level 空）应复现任务示例数值
    ls = render(ir)
    _assert_speed(ls, DEFAULT_SPEEDS)


# ============================================================
# 三、位置参考表
# ============================================================
def test_position_reference_table(ir):
    """参考表必须覆盖主体里出现的每一个 P[n]，且抬升点写清 Z 推导。"""
    ls = render(ir)
    body_pts = {int(m) for m in re.findall(r"P\[(\d+):", ls.split("=====")[0])}
    ref_pts = {int(m) for m in re.findall(r"(?m)^\s*!\s*P\[(\d+):", ls)}
    assert body_pts and body_pts <= ref_pts, (body_pts, ref_pts)
    assert "+ 15 mm" in ls


def test_position_ref_missing_point_rejected(ir):
    """手动删掉参考表里的一行，应被 position_ref_ok 抓到。"""
    ls = render(ir)
    bad = re.sub(r"(?m)^\s*!\s*P\[5:[^\n]*\n", "", ls)
    assert bad != ls
    val = validate_tp(bad)
    assert not val["valid"]
    assert not val["checks"]["position_ref_ok"]


# ============================================================
# 四、IO 与载荷
# ============================================================
def test_io_mapping(ir):
    ls = render(ir)
    assert "DO[1]=ON" in ls
    assert "DO[1]=OFF" in ls
    assert "DI[2]=ON" in ls
    assert "DO[3]=ON" in ls   # 超时报警输出
    assert "PAYLOAD[1]" in ls


def test_two_models_pass(ir):
    for m in ("lr_mate_200id", "lr_mate_200ic"):
        ls = render(ir, model=m)
        val = validate_tp(ls)
        assert val["valid"], (m, val["errors"])
        assert get_model_config(m)["display"] in ls


# ============================================================
# 五、六种工艺：各自主体必须不同且都合格
# ============================================================
ACTIONS = ("pick_place", "pick", "place", "glue", "tool_change", "weld", "move")


def _bodies() -> dict[str, str]:
    """渲染全部工艺，返回 {工艺: 主体指令串}（剔除注释后的可执行行）。"""
    out = {}
    for act in ACTIONS:
        ir = IRProgram(
            process_name=f"测试{act}", plc_name="", robot_name="FANUC LR Mate 200iD",
            speed=200, payload_g=500, lift_mm=15, action=act,
        )
        ls = render(ir)
        out[act] = "\n".join(c.split("!")[0].strip() for _, c in _main_lines(ls))
    return out


def test_all_actions_generate_distinct_bodies():
    bodies = _bodies()
    # 两两不同
    for i, a in enumerate(ACTIONS):
        for b in ACTIONS[i + 1:]:
            assert bodies[a] != bodies[b], f"{a} 与 {b} 主体相同 —— 工艺没生效"


def test_all_actions_validate():
    for act in ACTIONS:
        ir = IRProgram(
            process_name=f"测试{act}", plc_name="", robot_name="FANUC LR Mate 200iD",
            speed=200, payload_g=500, lift_mm=15, action=act,
        )
        ls = render(ir)
        val = validate_tp(ls)
        assert val["action"] == act
        assert val["valid"], (act, val["errors"])


def test_glue_circular_uses_arc():
    """圆弧涂胶应出现 C（圆弧）指令并引用中间点。"""
    ir = IRProgram(
        process_name="圆形涂胶", plc_name="", robot_name="FANUC LR Mate 200iD",
        speed=200, payload_g=500, lift_mm=15, action="glue", shape="circle",
    )
    ls = render(ir)
    assert re.search(r"(?m)^\s*\d+:\s*C\s+P\[\d+", ls), "圆弧涂胶缺少 C 指令"
    assert "涂胶中间点" in ls
    assert validate_tp(ls)["valid"]


def test_weld_uses_weld_io_not_gripper():
    """焊接不该出现夹爪 IO，应出现焊枪 DO[5]。"""
    ir = IRProgram(
        process_name="点焊", plc_name="", robot_name="FANUC LR Mate 200iD",
        speed=200, payload_g=500, lift_mm=15, action="weld",
    )
    ls = render(ir)
    assert "DO[5]=ON" in ls and "DO[5]=OFF" in ls
    assert "DO[1]=ON" not in ls
    assert "DI[2]=ON" not in ls


def test_tool_change_uses_tool_io():
    ir = IRProgram(
        process_name="更换末端工具", plc_name="", robot_name="FANUC LR Mate 200iD",
        speed=200, payload_g=500, lift_mm=15, action="tool_change",
    )
    ls = render(ir)
    assert "DO[6]=ON" in ls and "DO[6]=OFF" in ls
    assert "换刀点" in ls
    assert validate_tp(ls)["valid"]


def test_move_has_no_io():
    """纯点位移动：只有 J 运动，无任何 IO，无 LBL[99]。"""
    ir = IRProgram(
        process_name="移动到指定坐标", plc_name="", robot_name="FANUC LR Mate 200iD",
        speed=200, payload_g=500, lift_mm=15, action="move",
    )
    ls = render(ir)
    assert "DO[" not in ls
    assert "LBL[99]" not in ls
    assert re.search(r"(?m)^\s*\d+:\s*J\s+P\[\d+:目标点\]", ls)
    assert validate_tp(ls)["valid"]