"""
多工序序列生成测试
====================

覆盖官方模块1 阶段二：多工序序列 + 步序状态机 + 超时保护

核心原则：
  1. **零 ERROR** ——4款 PLC × 4 套模板 = 16 个组合全部零冲突
  2. **语法达标** —— 官方要求 ≥95%，实测必须 100%
  3. **状态机完整** —— 转移表能走到最后一步、不死循环
  4. **不破坏单工序** —— 改校验器后原有功能不能回归

运行：.venv/Scripts/python.exe backend/tests/test_sequence.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.services.industrial_agent import (  # noqa: E402
    PLC_DIALECTS,
    agent,
)
from backend.app.services.sequence_generator import (  # noqa: E402
    PROCESS_TEMPLATES,
    STATE_BASE,
    STEP_INDEX_REG_OFFSET,
    generate_sequence,
    describe_templates,
    validate_sequence,
)

PASS = 0
FAIL = 0

PLCS = ["mitsubishi_fx5u", "siemens_s7_1200", "siemens_s7_1500",
        "inovance_h3u"]


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


# ============================================================
# 1. 模板定义
# ============================================================
print("\n=== 1. 预置工艺模板 ===")

tpl = describe_templates()
check("至少 4 套预置模板", len(tpl["templates"]) >= 4,
      str(len(tpl["templates"])))
for t in tpl["templates"]:
    check(f"  「{t['name']}」至少 3 步", t["steps"] >= 3,
          f"{t['steps']} 步")
    check(f"    工序名非空", all(t["action_names"]))

# 官方点名的三类工序要出现在模板里
all_actions = set()
for t in tpl["templates"]:
    all_actions |= set(t["actions"])
check("含官方工序「机械手更换」", "tool_change" in all_actions)
check("含官方工序「物料搬运」（pick/place）",
      "pick" in all_actions and "place" in all_actions)
check("含官方工序「涂胶」", "glue" in all_actions)


# ============================================================
# 2. 全组合零 ERROR（最重要）
# ============================================================
print("\n=== 2. 4 PLC × 4 模板 全组合零 ERROR ===")

all_err = 0
worst_syntax = 1.0
for t in tpl["templates"]:
    row = []
    for plc in PLCS:
        r = generate_sequence(t["name"], plc=plc, robot="abb_irb120")
        v = r["validation"]
        errs = v["error_count"]
        sc = v["syntax"]["score"]
        worst_syntax = min(worst_syntax, sc)
        all_err += errs
        row.append(f"{plc[:9]}:{'OK' if errs == 0 else f'{errs}err'}"
                   f"({sc * 100:.0f}%)")
    check(f"  {t['name']}（{t['steps']}步）零冲突",
          all("OK" in x for x in row), " ".join(row))
    print(f"        {'  '.join(row)}")

check("16 个组合全部零 ERROR", all_err == 0, f"累计 {all_err} 个错误")
check(f"最低语法通过率 ≥95%", worst_syntax >= 0.95,
      f"实测 {worst_syntax * 100:.0f}%")
print(f"        最低语法通过率 {worst_syntax * 100:.0f}%")


# ============================================================
# 3. 状态机完整性
# ============================================================
print("\n=== 3. 步序状态机完整性 ===")

r = generate_sequence("完整装配线", plc="mitsubishi_fx5u",
                      robot="abb_irb120")
n = r["steps"]
check("步数与模板一致", n == 7, str(n))
check("转移表长度等于步数", len(r["transition_table"]) == n)

# 转移必须是一条链，不能断
for i, t in enumerate(r["transition_table"]):
    expected = i + 1 if i + 1 < n else "完成"
    check(f"  步{i} → {t['to']}", t["to"] == expected,
          f"期望 {expected}")

check("最后一步转移到「完成」",
      r["transition_table"][-1]["to"] == "完成",
      str(r["transition_table"][-1]["to"]))

# 步序继电器必须唯一
bits = [s["state_bit"] for s in r["step_info"]]
check("步序继电器唯一", len(set(bits)) == len(bits), str(bits))
check(f"步序继电器从 M{STATE_BASE} 起",
      bits[0] == f"M{STATE_BASE}", bits[0])

# 步骤输出必须唯一
outs = [s["output"] for s in r["step_info"]]
check("步骤输出地址唯一", len(set(outs)) == len(outs), str(outs))

# 每步都要有定时器与状态位
for s in r["step_info"]:
    check(f"  步{s['index']} 有状态位/定时器/输出",
          s["state_bit"] and s["timer"] and s["output"])
    check(f"    步{s['index']} 机器人指令非空",
          len(s["robot_instructions"]) > 0)


# ============================================================
# 4. 寄存器分配
# ============================================================
print("\n=== 4. 寄存器与 IO 分配 ===")

regs = r["registers"]
check("步序寄存器已分配", regs["step_index"].endswith(
    str(STEP_INDEX_REG_OFFSET)), regs["step_index"])
check("报警位已分配", regs["alarm_bit"].startswith("M"), regs["alarm_bit"])

io_items = r["io_map"]["items"]
check("IO 映射表非空", len(io_items) > 0, str(len(io_items)))

# 输入点应全工序共用（只登记一次）
from backend.app.services.logic_validator import IO_ROLE_INPUT  # noqa: E402
in_addrs = [x["addr"] for x in io_items if x["role"] == IO_ROLE_INPUT]
check("输入点全工序共用（不重复登记）",
      len(in_addrs) == len(set(in_addrs)),
      f"{len(in_addrs)} 个中有 {len(set(in_addrs))} 个唯一")

# 数据寄存器应按步偏移（不重叠）
from backend.app.services.logic_validator import IO_ROLE_WORD  # noqa: E402
words = [(x["addr"], x["size"]) for x in io_items if x["role"] == IO_ROLE_WORD]
check("数据寄存器按步分配", len(words) > 0, str(len(words)))
spans = []
for a, sz in words:
    z, num = a[0], int("".join(ch for ch in a[1:] if ch.isdigit()))
    spans.append((z, num, num + sz - 1))
overlap = 0
for i in range(len(spans)):
    for j in range(i + 1, len(spans)):
        if spans[i][0] == spans[j][0] and \
                spans[i][1] <= spans[j][2] and spans[j][1] <= spans[i][2]:
            overlap += 1
check("数据寄存器区间无重叠", overlap == 0, f"{overlap} 处重叠")


# ============================================================
# 5. 程序内容正确性
# ============================================================
print("\n=== 5. 生成程序内容 ===")

ladder = "\n".join(r["ladder"])
check("含初始化段", "初始化" in ladder)
check("含步序转移段", "步序转移" in ladder)
check("含超时检测段", "超时检测" in ladder)
check("含报警复位段", "报警复位" in ladder)
check("含步序寄存器引用", r["registers"]["step_index"] in ladder)
check("含每个状态位", all(b in ladder for b in bits))
check("三菱程序以 END 结尾",
      r["ladder"][-1].strip().upper() == "END",
      r["ladder"][-1])

# 西门子不能用 END（其指令集里没有）
r_sie = generate_sequence("标准上料加工", plc="siemens_s7_1200")
check("西门子程序不含 END",
      "END" not in [x.strip() for x in r_sie["ladder"]])

# 西门子必须用 CMP 做比较（不能用 = ，那是赋值）
sie_ladder = "\n".join(r_sie["ladder"])
check("西门子用 CMP == I 做步序比较",
      "CMP == I" in sie_ladder)
check("  西门子不用「= K」做比较（那是赋值）",
      "=    K" not in sie_ladder and "=K" not in sie_ladder)


# ============================================================
# 6. 自定义序列与错误处理
# ============================================================
print("\n=== 6. 自定义序列与错误处理 ===")

r2 = generate_sequence(actions=["pick", "move", "weld", "place"],
                       plc="mitsubishi_fx5u")
check("自定义动作列表可生成", r2["ok"] and r2["steps"] == 4,
      str(r2.get("steps")))

r3 = generate_sequence(actions=["pick", "不存在的动作"])
check("未知动作被拒并给出可选列表",
      r3["ok"] is False and "可选" in r3.get("error", ""),
      str(r3.get("error"))[:60])

r4 = generate_sequence(template="不存在的模板")
check("未知模板被拒", r4["ok"] is False)

r5 = generate_sequence()
check("既无模板也无动作被拒", r5["ok"] is False)


# ============================================================
# 7. 序列专项校验
# ============================================================
print("\n=== 7. 序列专项冲突检测 ===")

# 人为造重复输出
bad = generate_sequence("标准上料加工", plc="mitsubishi_fx5u")
for s in bad["step_info"]:
    s["output"] = "Y0"          # 全部改成同一个输出
v = validate_sequence(bad)
codes = {c["code"] for c in v["all_conflicts"]}
check("步骤输出重复被检出", "SEQ_DUP_OUTPUT" in codes, str(codes))

bad2 = generate_sequence("标准上料加工", plc="mitsubishi_fx5u")
for s in bad2["step_info"]:
    s["state_bit"] = "M110"
v2 = validate_sequence(bad2)
codes2 = {c["code"] for c in v2["all_conflicts"]}
check("步序继电器重复被检出", "SEQ_DUP_STATE" in codes2, str(codes2))

bad3 = generate_sequence("标准上料加工", plc="mitsubishi_fx5u")
v3 = validate_sequence(bad3)
check("正常序列零冲突", v3["error_count"] == 0,
      str([c["code"] for c in v3["all_conflicts"]][:3]))

one = generate_sequence(actions=["pick"], plc="mitsubishi_fx5u")
v4 = validate_sequence(one)
check("单步序列给出「未构成多工序」提示",
      any(c["code"] == "SEQ_TOO_SHORT"
          for c in v4["sequence_conflicts"]),
      str([c["code"] for c in v4["sequence_conflicts"]]))


# ============================================================
# 8. 性能
# ============================================================
print("\n=== 8. 性能（官方要求 ≤5 秒）===")

times = []
for t in tpl["templates"]:
    for plc in PLCS:
        r = generate_sequence(t["name"], plc=plc, robot="abb_irb120")
        times.append(r["elapsed_ms"])
check("全部组合生成耗时 ≤5 秒", max(times) <= 5000,
      f"最慢 {max(times):.2f}ms")
print(f"        最慢 {max(times):.2f}ms | "
      f"平均 {sum(times) / len(times):.2f}ms | "
      f"最快 {min(times):.2f}ms")


# ============================================================
# 9. 不破坏单工序（回归）
# ============================================================
print("\n=== 9. 单工序回归（改校验器不能破坏原功能）===")

CASES = [
    ("帮我把工件抓起来，速度150，夹持力45牛", "pick"),
    ("给工件涂胶，胶量0.8毫升，速度200", "glue"),
    ("给工件点焊，电流120安，时间0.5秒", "weld"),
    ("移动到x300 y100 z50", "move"),
    ("更换到3号工具，速度60", "tool_change"),
    ("把料放到工位上", "place"),
]
worst = 1.0
for plc in PLCS:
    for text, _ in CASES:
        rr = agent.run(text, plc=plc, robot="abb_irb120", use_llm=False)
        worst = min(worst, rr["syntax"]["score"])
check("24 个单工序组合语法通过率 ≥95%", worst >= 0.95,
      f"最低 {worst * 100:.0f}%")
check("24 个单工序组合零逻辑冲突",
      all(agent.run(t, plc=p, robot="abb_irb120",
                    use_llm=False)["layers"]["logic"]["error_count"] == 0
          for p in PLCS for t, _ in CASES))


# ============================================================
# 汇总
# ============================================================
print("\n" + "=" * 60)
print(f"结果: {PASS} 项通过, {FAIL} 项失败")
print("=" * 60)

sys.exit(1 if FAIL else 0)
