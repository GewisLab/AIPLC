# -*- coding: utf-8 -*-
"""
梯形图解释器测试 —— 路线 A（逻辑正确性）

【这个测试文件守的是什么】
1. 解析器能不能正确处理三家PLC 的语法差异
2. 执行器有没有正确实现 IEC 60483 扫描周期语义
3. 动作断言能不能像真的一样抓出行为缺陷
4. 官方指标 8「程序编译执行成功率」是不是真的 ≥95%

第3 点最有价值 —— 2026-10-21 这个模块的首版就靠它抓到一个真实 bug：
三菱版 pick 用 `LD D202`（数据寄存器）当位触点，
导致 Y20 永不导通，**而静态校验给的是 valid=True / score=1.0**。

跑法：
    .venv/Scripts/python.exe backend/tests/test_ladder_exec.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.services import ladder_runtime as LR
from backend.app.services.agent_catalog import ACTIONS, PLC_DIALECTS
from backend.app.services.ladder import LadderGenerator

PASS = 0
FAIL = 0
PLCS = ["siemens_s7_1200", "mitsubishi_fx5u", "inovance_h3u"]


def check(name: str, cond: bool, detail: str = "") -> bool:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")
    return bool(cond)


print("=" * 74)
print("梯形图解释器测试 —— 官方指标 8「程序编译执行成功率」取证")
print("=" * 74)


# ============================================================
print()
print("【一】地址归一化与分类")
print("-" * 74)
check("去空格并大写",
      LR.normalize_addr("  m100 ") == "M100")
check("西门子输出位 Q0.0 → output",
      LR.addr_class("Q0.0") == "output")
check("西门子输入位 I0.1 → input",
      LR.addr_class("I0.1") == "input")
check("三菱输出位 Y21 → output",
      LR.addr_class("Y21") == "output")
check("中间位 M100 → bit",
      LR.addr_class("M100") == "bit")
check("寄存器 D200 → reg",
      LR.addr_class("D200") == "reg")
check("DB 块地址 DB1.DBD0 → db",
      LR.addr_class("DB1.DBD0") == "db")
check("立即数 K150 → 150",
      LR._strip_literal("K150") == "150")
check("浮点立即数 F5 → 5",
      LR._strip_literal("F5") == "5")
check("进制字面量 16#FF → 255",
      LR._strip_literal("16#FF") == "255")


# ============================================================
print()
print("【二】解析器")
print("-" * 74)
gen = LadderGenerator()
lad_sie = gen.generate("pick", {"speed": 150}, plc="siemens_s7_1200")["ladder"]
lad_mit = gen.generate("pick", {"speed": 150}, plc="mitsubishi_fx5u")["ladder"]

p_sie = LR.parse(lad_sie)
p_mit = LR.parse(lad_mit)

check("西门子梯形图能解析", len(p_sie) > 0, f"{len(p_sie)} 条")
check("三菱梯形图能解析", len(p_mit) > 0, f"{len(p_mit)} 条")
check("解析出 PLC 元信息", p_sie.meta.get("plc") == "西门子 S7-1200",
      str(p_sie.meta))
check("解析出机器人元信息", "IRB" in str(p_sie.meta.get("robot")),
      str(p_sie.meta))
check("西门子助记符归一化正确",
      all(i.op in ("LOAD", "OUT", "SET", "RESET", "MOV")
          for i in p_sie.instructions),
      str({i.op for i in p_sie.instructions}))
check("三菱 LD→LOAD、OUT→OUT 归一化正确",
      "LOAD" in {i.op for i in p_mit.instructions}
      and "OUT" in {i.op for i in p_mit.instructions})

# 未知助记符必须报错，而不是静默跳过
try:
    LR.parse(["      XYZ  M100"], strict=True)
    check("未知助记符应报错", False, "竟然解析通过了")
except LR.PLCExecutionError as e:
    check("未知助记符报错且带行号",
          "PARSE_UNKNOWN_OPCODE" in e.code and e.line_no > 0, str(e))

# 非严格模式应跳过未知助记符
try:
    prog = LR.parse(["      XYZ  M100", "      A  M100"], strict=False)
    check("非严格模式跳过未知助记符", len(prog) == 1, f"{len(prog)} 条")
except Exception as e:
    check("非严格模式跳过未知助记符", False, str(e))


# ============================================================
print()
print("【三】执行器 —— IEC 60483 扫描周期")
print("-" * 74)
rt = LR.PLCRuntime()
rt.program = p_sie
rt.set_start(True)
rt.scan_once()

check("启动后中间位 M101 置位（条件成立）",
      rt.state.read_bit(LR.PLCRuntime.STAGE_BIT))
check("顺序执行语义生效：写了M101 后能读到",
      rt.state.read_bit(LR.PLCRuntime.STAGE_BIT))
check("输出点 Q0.0 导通",
      rt.output_states.get("Q0.0") is True,
      str(rt.output_states))
check("寄存器被正确写入",
      abs(rt.state.read_reg("DB1.DBD0") - 30.0) < 1e-6,
      str(rt.state.regs))

# 复位启动信号后，输出应回落
rt2 = LR.PLCRuntime()
rt2.program = p_sie
rt2.set_start(False)
rt2.run(cycles=3)
check("未启动时中间位不置位",
      not rt2.state.read_bit(LR.PLCRuntime.STAGE_BIT))
check("未启动时输出不导通",
      not any(rt2.output_states.values()),
      str(rt2.output_states))

# 多周期幂等：跑 10 周期与 1 周期结果一致
rt3 = LR.PLCRuntime(); rt3.program = p_sie; rt3.set_start(True); rt3.run(cycles=1)
rt4 = LR.PLCRuntime(); rt4.program = p_sie; rt4.set_start(True); rt4.run(cycles=10)
check("多扫描周期幂等（稳定后状态不变）",
      rt3.output_states == rt4.output_states,
      f"{rt3.output_states} vs {rt4.output_states}")

# 三菱版：夹爪输出 Y20 必须导通（这是 2026-10-21 修掉的 bug）
rt5 = LR.PLCRuntime(); rt5.program = p_mit; rt5.set_start(True); rt5.run(cycles=3)
check("三菱版夹爪输出 Y20 导通（曾因LD D202 而永不导通）",
      rt5.output_states.get("Y20") is True,
      str(rt5.output_states))
check("三菱版参数寄存器写入正确",
      abs(rt5.state.read_reg("D200") - 150.0) < 1e-6,
      str(rt5.state.regs))

# 寄存器不能被当位触点读
check("梯形图中不存在「用数据寄存器当位触点」的写法",
      not any(
          any(i.op.startswith("LOAD") and a.upper().startswith("D")
              for a in i.args)
          for prog in (p_sie, p_mit) for i in prog.instructions
      ),
      "发现 LD Dxxx —— 数据寄存器与中间位是不同的存储区")


# ============================================================
print()
print("【四】动作断言")
print("-" * 74)
rt6 = LR.PLCRuntime(); rt6.program = p_sie; rt6.set_start(True); rt6.run(cycles=5)
a_ok = LR.assert_action(rt6, expect_outputs=["Q0.0"])
check("断言通过（输出符合预期）", a_ok["ok"], str(a_ok["problems"]))

a_bad = LR.assert_action(rt6, expect_outputs=["Y99"])
check("断言能抓出「输出点该通不通」（这里故意要 Y99）",
      not a_bad["ok"] and len(a_bad["problems"]) > 0,
      str(a_bad["problems"]))

# 期望输出计算要按PLC 方言过滤（西门子 Q0.0 / 三菱 Y20，不能混）
d_sie = PLC_DIALECTS["siemens_s7_1200"]
d_mit = PLC_DIALECTS["mitsubishi_fx5u"]
check("西门子期望输出算成 Q0.0",
      LR.expected_outputs_for("pick", d_sie) == ["Q0.0"],
      str(LR.expected_outputs_for("pick", d_sie)))
check("三菱期望输出算成 Y20",
      LR.expected_outputs_for("pick", d_mit) == ["Y20"],
      str(LR.expected_outputs_for("pick", d_mit)))
check("工具更换期望输出西门子 Q0.1 / 三菱 Y21",
      LR.expected_outputs_for("tool_change", d_sie) == ["Q0.1"]
      and LR.expected_outputs_for("tool_change", d_mit) == ["Y21"])
check("涂胶无物理输出",
      LR.expected_outputs_for("glue", d_mit) == [])


# ============================================================
print()
print("【五】官方指标 8 —— 工艺 × PLC 执行成功率矩阵")
print("-" * 74)
m = LR.run_matrix()

print(f"  {'工艺':<12}{'PLC':<16}{'指令':>4} {'期望输出':<9}{'实际输出':<11}结果")
print("  " + "-" * 68)
for c in m["cells"]:
    exp = ",".join(c["expected_outputs"]) or "-"
    got = ",".join(c["outputs_on"]) or "-"
    mark = "PASS" if c["ok"] else "FAIL"
    print(f"  {c['action_name']:<12}{c['plc_name'][:14]:<16}"
          f"{c['instructions']:>4} {exp:<9}{got:<11}{mark}")
    for pb in c["problems"]:
        print(f"        - {pb}")
print("  " + "-" * 68)

check("矩阵覆盖 6 工艺 × 3 PLC = 18 格", m["total"] == 18, str(m["total"]))
check("执行成功率 ≥95%（官方指标 8）", m["metric_ok"],
      f"{m['success_rate']}%")
check("全部单元格通过", m["failed"] == 0,
      f"{m['failed']} 格失败")
check("矩阵结果可复现（再跑一次结论一致）",
      LR.run_matrix()["passed"] == m["passed"])


# ============================================================
print()
print("=" * 74)
print(f"结果：{PASS}/{PASS + FAIL} 通过")
print("=" * 74)
if FAIL:
    sys.exit(1)