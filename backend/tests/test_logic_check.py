"""
逻辑冲突与 IO 端口冲突检测测试
=================================

覆盖官方 2.2.1 明文要求：
「内置语法校验引擎，检测语法错误、**逻辑冲突**、**IO 端口冲突**」

核心验证原则：
  1. **零误报**——正常程序必须全部通过，任何误报都会干扰现场判断
  2. **高检出**——各类典型冲突必须能检出
  3. **按型号判定**——同一地址在不同 PLC 上容量不同，判定要跟着型号变

运行：.venv/Scripts/python.exe backend/tests/test_logic_check.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.services.industrial_agent import (  # noqa: E402
    ACTIONS,
    PLC_DIALECTS,
    agent,
)
from backend.app.services.logic_validator import (  # noqa: E402
    IO_ROLE_INPUT,
    IO_ROLE_OUTPUT,
    IO_ROLE_WORD,
    LogicValidator,
    addr_key,
    describe_capacities,
    split_addr,
    standard_io_map,
)

PASS = 0
FAIL = 0

# 各动作配一个能正确解析的输入（给集成测试用）
SAMPLE_TEXT = {
    "pick": "帮我把工件抓起来，速度150，夹持力45牛",
    "place": "把料放到工位上，速度100",
    "glue": "给工件涂胶，胶量0.8毫升，速度200",
    "weld": "给工件点焊，电流120安，时间0.5秒",
    "move": "移动到x300 y100 z50",
    "tool_change": "更换到3号工具，速度60",
}


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


IO = standard_io_map("mitsubishi_fx5u", "pick").items


def run(prog, io=None, plc="mitsubishi_fx5u", action=None):
    return LogicValidator.validate(
        prog, io if io is not None else IO,
        plc=plc, action=action)


def codes_of(result):
    return {c["code"] for c in result["conflicts"]}


# ============================================================
# 1. 地址解析：区号必须参与寻址
# ============================================================
print("\n=== 1. 地址解析（区号参与寻址）===")

check("X0 解析为区 X 序号 0", split_addr("X0") == ("X", 0))
check("M101 解析为区 M 序号 101", split_addr("M101") == ("M", 101))
check("西门子位地址 Q0.1 解析为区 Q 序号 1",
      split_addr("Q0.1") == ("Q", 1))
check("西门子位地址 I0.3 解析为区 I 序号 3",
      split_addr("I0.3") == ("I", 3))
check("西门子数据块 DB1.DBD0 解析为区 DB 偏移 0",
      split_addr("DB1.DBD0") == ("DB", 0))
check("西门子数据块 DB2.DBW10 解析为区 DB 偏移 10",
      split_addr("DB2.DBW10") == ("DB", 10))
check("裸数字 0 解析出区号为空", split_addr("0") == ("", 0))

check("X0 与 Y0 是不同物理点",
      addr_key("X0", IO_ROLE_INPUT) != addr_key("Y0", IO_ROLE_OUTPUT))
check("西门子 Q0.1 与 Q0.2 是不同位",
      addr_key("Q0.1") != addr_key("Q0.2"))
check("西门子同一数据块不同偏移是不同的字",
      addr_key("DB1.DBD0") != addr_key("DB1.DBD2"))
check("裸序号按 role 补区号（输入→X）",
      addr_key(0, IO_ROLE_INPUT) == "X0")
check("裸序号按 role 补区号（输出→Y）",
      addr_key(0, IO_ROLE_OUTPUT) == "Y0")
check("同区同号才是同一地址", addr_key("X0") == addr_key("X0"))


# ============================================================
# 2. 零误报（最重要）
# ============================================================
print("\n=== 2. 正常程序零误报 ===")

NORMAL_PROGRAMS = [
    ("单线圈", ["LD X0", "OUT Y0", "END"]),
    ("多线圈", ["LD X0", "OUT Y0", "", "LD X1", "OUT Y1", "", "END"]),
    ("串联条件", ["LD X0", "AND X2", "AND X3", "OUT Y2", "END"]),
    ("并联条件", ["LD X0", "OR X1", "OUT Y0", "END"]),
    ("常闭触点", ["LDI X1", "OUT Y0", "END"]),
    ("置位复位", ["LD X0", "SET Y0", "", "LDI X1", "RST Y0", "END"]),
    ("定时器", ["LD X0", "TON T1 K50", "OUT Y0", "END"]),
    ("数据寄存器", ["LD X0", "MOV D200 K300", "MOV D202 K100", "END"]),
    ("先到位后夹爪", ["LD X0", "OUT Y2", "", "LD X3", "SET M101", "",
                   "LD M101", "OUT Y3", "END"]),
    ("带注释", [";取件程序", "LD X0", "OUT Y0", "", ";结束", "END"]),
    ("无空格写法", ["LDX0", "OUTY0", "END"]),
    ("空程序", []),
]

for label, prog in NORMAL_PROGRAMS:
    r = run(prog)
    check(f"正常程序「{label}」零冲突", len(r["conflicts"]) == 0,
          str([c["code"] for c in r["conflicts"]]))
    check(f"  「{label}」valid=True", r["valid"])


# ============================================================
# 3. 逻辑冲突检测
# ============================================================
print("\n=== 3. 逻辑冲突检出 ===")

r = run(["LD X0", "OUT Y0", "", "LD X2", "OUT Y0", "END"])
check("双线圈驱动被检出", "LOGIC_DOUBLE_COIL" in codes_of(r))
check("  双线圈判为 ERROR", any(c["level"] == "ERROR"
                            for c in r["conflicts"] if
                            c["code"] == "LOGIC_DOUBLE_COIL"))
check("  双线圈 valid=False", r["valid"] is False)

r = run(["LD X0", "AND LDI X0", "OUT Y0", "END"])
check("常开常闭短路被检出", "LOGIC_SHORT_CIRCUIT" in codes_of(r))

r = run(["LD X0", "AND ANI X0", "OUT Y0", "END"])
check("西门子式 AN ANI 短路被检出", "LOGIC_SHORT_CIRCUIT" in codes_of(r))

r = run(["LD X0", "SET Y0", "SET Y1", "END"])
check("互锁矛盾被检出", "LOGIC_INTERLOCK_CONFLICT" in codes_of(r))

r = run(["LD X0", "TON T1 K50", "OUT Y0", "", "LD X2", "TON T1 K80", "END"])
check("定时器重复赋值被检出", "LOGIC_TIMER_CONFLICT" in codes_of(r))
check("  定时器冲突判为 WARNING（能跑但有风险）",
      any(c["level"] == "WARNING" for c in r["conflicts"] if
          c["code"] == "LOGIC_TIMER_CONFLICT"))
check("  WARNING 不影响 valid", r["valid"] is True)

r = run(["OUT Y0", "END"])
check("悬空线圈被检出", "LOGIC_DANGLING_COIL" in codes_of(r))

r = run(["LD X0", "OUT Y3", "", "LD X3", "SET M101", "END"], action="pick")
check("动作顺序矛盾被检出（夹爪早于到位）",
      "LOGIC_ACTION_ORDER" in codes_of(r))

r = run(["LD X3", "SET M101", "", "LD M101", "OUT Y3", "END"], action="pick")
check("正确顺序（先到位后夹爪）不报",
      "LOGIC_ACTION_ORDER" not in codes_of(r))

r = run(["LD X0", "OUT Y3", "END"], action="move")
check("非依赖到位的动作不检查顺序",
      "LOGIC_ACTION_ORDER" not in codes_of(r))

r = run(["LD X0", "OUT Y0", "END"], action="pick")
check("无到位信号时不检查顺序（单动作程序）",
      "LOGIC_ACTION_ORDER" not in codes_of(r))


# ============================================================
# 4. IO 端口冲突检测
# ============================================================
print("\n=== 4. IO 端口冲突检出 ===")

prog = ["LD X0", "OUT Y0", "END"]

r = run(prog, io=IO + [{"addr": "X999", "role": IO_ROLE_INPUT,
                      "label": "越界传感器", "line": 1}])
check("地址超容量被检出", "IO_OVER_CAPACITY" in codes_of(r))

r = run(prog, io=IO + [{"addr": "X0", "role": IO_ROLE_OUTPUT,
                      "label": "误当输出", "line": 1}])
check("方向错用被检出", "IO_DIRECTION_CONFLICT" in codes_of(r))

r = run(prog, io=IO + [{"addr": "X0", "role": IO_ROLE_INPUT,
                      "label": "安全门", "line": 1}])
check("同址多用途被检出", "IO_MULTI_ASSIGN" in codes_of(r))

r = run(prog, io=IO + [
    {"addr": "D200", "role": IO_ROLE_WORD, "label": "坐标X", "size": 2, "line": 1},
    {"addr": "D201", "role": IO_ROLE_WORD, "label": "坐标Y", "size": 2, "line": 2}])
check("寄存器区间重叠被检出", "IO_WORD_OVERLAP" in codes_of(r))

# X0 与 Y0 不可被判成同址冲突
r = run(["LD X0", "OUT Y0", "END"], io=IO)
check("X0 输入与 Y0 输出不算冲突", "IO_MULTI_ASSIGN" not in codes_of(r))
check("X0 输入与 Y0 输出不算方向冲突",
      "IO_DIRECTION_CONFLICT" not in codes_of(r))

# 连续地址不应触发不连续告警
cont = [{"addr": f"X{i}", "role": IO_ROLE_INPUT, "label": f"输入{i}",
         "line": i} for i in range(10)]
r = run(prog, io=cont)
check("连续输入地址不报不连续",
      "IO_DISCONTINUOUS" not in codes_of(r))

# 1 个空洞属于正常预留（现场常见），不报
one_gap = [{"addr": f"X{i}", "role": IO_ROLE_INPUT, "label": f"输入{i}",
           "line": i} for i in [0, 1, 2, 6, 7]]
r = run(prog, io=one_gap)
check("仅 1 处空洞（预留点）不报不连续",
      "IO_DISCONTINUOUS" not in codes_of(r))

# 2 处以上空洞才报（三段共6 点：0-2 / 6-7 / 12-13）
gap = [{"addr": f"X{i}", "role": IO_ROLE_INPUT, "label": f"输入{i}",
        "line": i} for i in [0, 1, 2, 6, 7, 12, 13]]
r = run(prog, io=gap)
check("多空洞的输入地址报不连续（3 段 2 处空洞）",
      "IO_DISCONTINUOUS" in codes_of(r),
      str(sorted(set(i for i in [0, 1, 2, 6, 7, 12, 13]))))
check("  不连续判为 WARNING（工程建议，不阻塞）",
      any(c["level"] == "WARNING" for c in r["conflicts"] if
          c["code"] == "IO_DISCONTINUOUS"))

# 中间继电器不连续不该报（程序内部规划本就分段）
bits = [{"addr": f"M{x}", "role": "bit", "label": f"位{x}", "line": x}
        for x in [100, 101, 102, 200, 201, 202]]
r = run(prog, io=bits)
check("中间继电器分段不报不连续（不检查该区）",
      "IO_DISCONTINUOUS" not in codes_of(r))


# ============================================================
# 5. 容量按型号判定
# ============================================================
print("\n=== 5. 容量按型号判定 ===")

prog2 = ["LD X0", "OUT Y0", "END"]

# S7-1200 是 256 点，M 区 1024
io_1200 = [{"addr": "M1200", "role": "bit", "label": "超容量位", "line": 1}]
r = run(prog2, io=io_1200, plc="siemens_s7_1200")
check("S7-1200 的 M1200 超容量被检出",
      "IO_OVER_CAPACITY" in codes_of(r))

# S7-1500 M 区 4096，同样地址合法
r = run(prog2, io=io_1200, plc="siemens_s7_1500")
check("S7-1500 的 M1200 不超容量（同地址换型号结果不同）",
      "IO_OVER_CAPACITY" not in codes_of(r))

caps = describe_capacities()
check("容量表列出全部 4 款 PLC", len(caps["models"]) == 4)
check("  容量表含输入点上限",
      all(m["input_points"] for m in caps["models"]))
check("  S7-1200 与 S7-1500 容量不同（按实际规格）",
      PLC_DIALECTS["siemens_s7_1200"]["capacity"]["bit_memory"]
      != PLC_DIALECTS["siemens_s7_1500"]["capacity"]["bit_memory"])


# ============================================================
# 6. 标准 IO 模板自身无冲突
# ============================================================
print("\n=== 6. 标准 IO 模板自身无冲突 ===")

for action in ACTIONS:
    tmpl = standard_io_map("mitsubishi_fx5u", action).items
    r = run(["LD X0", "OUT Y0", "END"], io=tmpl)
    errs = [c for c in r["conflicts"] if c["level"] == "ERROR"]
    check(f"「{ACTIONS[action]['name']}」模板零 ERROR 冲突",
          len(errs) == 0, str([c["code"] for c in errs]))

for plc in PLC_DIALECTS:
    tmpl = standard_io_map(plc, "pick").items
    r = run(["LD X0", "OUT Y0", "END"], io=tmpl, plc=plc)
    errs = [c for c in r["conflicts"] if c["level"] == "ERROR"]
    check(f"{PLC_DIALECTS[plc]['name']} 模板零 ERROR 冲突",
          len(errs) == 0, str([c["code"] for c in errs]))


# ============================================================
# 7. 与智能体集成：三层校验
# ============================================================
print("\n=== 7. 智能体三层校验集成 ===")

r = agent.run("帮我把工件抓起来，速度150，夹持力45牛",
              plc="mitsubishi_fx5u", robot="abb_irb120", use_llm=False)
check("返回结果含 layers（三层校验汇总）", "layers" in r)
check("  含安全校验层", "safety" in r["layers"])
check("  含语法校验层", "syntax" in r["layers"])
check("  含逻辑与 IO 冲突层", "logic" in r["layers"])
check("  含 deployable（可否下发现场）", "deployable" in r)
check("  正常程序 deployable=True", r["deployable"] is True)
check("  同步产出 IO 分配表（AI 生成 → 对接闭环）",
      r["io_map"]["count"] > 0)
check("  IO 表带区号（X0 而非裸 0）",
      all("X" in str(i["key"]) or "M" in str(i["key"])
          or "D" in str(i["key"]) or "Y" in str(i["key"])
          or "T" in str(i["key"])
          for i in r["io_map"]["items"]))

# 全 PLC × 全工序：语法过 且 零逻辑冲突
all_ok = True
for plc in PLC_DIALECTS:
    for act in ACTIONS:
        txt = SAMPLE_TEXT.get(act, "帮我把工件抓起来")
        rr = agent.run(txt, plc=plc, robot="abb_irb120", use_llm=False)
        if not rr["layers"]["syntax"]["valid"]:
            all_ok = False
            print(f"    语法不过: {plc} / {act}")
        if rr["layers"]["logic"]["error_count"] > 0:
            all_ok = False
            print(f"    逻辑冲突: {plc} / {act} "
                  f"{rr['layers']['logic']['error_count']} 处")
check("全部 PLC × 工序组合零 ERROR", all_ok)

# 耗时仍在官方指标内
r = agent.run("帮我把工件抓起来，速度150", plc="mitsubishi_fx5u",
              use_llm=False)
check("加入冲突检测后仍 ≤5 秒（官方要求）", r["metric_ok"],
      f"{r['cost_ms']}ms")
print(f"    实测生成耗时 {r['cost_ms']}ms")


# ============================================================
# 汇总
# ============================================================
print("\n" + "=" * 60)
print(f"结果: {PASS} 项通过, {FAIL} 项失败")
print("=" * 60)

sys.exit(1 if FAIL else 0)
