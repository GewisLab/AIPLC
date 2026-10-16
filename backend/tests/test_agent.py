"""
工业控制 AI 智能体测试

验证官方模块1 阶段一覆盖的4 项指标：
  指标 1  支持 PLC 型号 ≥1 款
  指标 2  支持机器人型号 ≥1 款
  指标 3  单工序程序生成 ≤5 秒
  指标 4  程序语法校验通过率 ≥95%

另验证安全校验层（越界拦截）与关键词降级兜底。

运行：
    cd D:\\\\ai-robot-competition
    .venv\\Scripts\\python.exe backend\\tests\\test_agent.py
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.services.industrial_agent import (
    IndustrialAgent, LadderGenerator, LadderValidator,
    PLC_DIALECTS, ROBOT_MODELS, ACTIONS)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


agent = IndustrialAgent()

print("=" * 64)
print("工业控制 AI 智能体测试（模块1 阶段一）")
print("=" * 64)

# ---------- 指标 1：支持 PLC 型号 ≥1 款 ----------
check("指标1 支持 PLC 型号 ≥1 款（官方要求3 款）",
      len(PLC_DIALECTS) >= 3, f"实装 {len(PLC_DIALECTS)} 款："
      + "、".join(v["name"] for v in PLC_DIALECTS.values()))

# 官方点名的 PLC 型号必须都在
OFFICIAL_PLC = ["西门子", "三菱", "汇川"]
for kw in OFFICIAL_PLC:
    hit = any(kw in v["name"] for v in PLC_DIALECTS.values())
    check(f"  含官方列举的 {kw}系列", hit)

# ---------- 指标 2：支持机器人型号 ≥1 款 ----------
check("指标2 支持机器人型号 ≥1 款（官方要求4 款）",
      len(ROBOT_MODELS) >= 4, f"实装 {len(ROBOT_MODELS)} 款："
      + "、".join(v["name"] for v in ROBOT_MODELS.values()))

# 官方点名的四家机器人必须都在
for kw in ["ABB", "库卡", "发那科", "埃夫特"]:
    hit = any(kw in v["name"] for v in ROBOT_MODELS.values())
    check(f"  含官方列举的 {kw}", hit)

# ---------- 多PLC 语法确实不同（不是同一份换名字）----------
mits = LadderGenerator.generate("pick", {}, plc="mitsubishi_fx5u")["ladder"]
siem = LadderGenerator.generate("pick", {}, plc="siemens_s7_1200")["ladder"]
check("不同 PLC 生成的语法不同（真实多型号支持）",
      mits != siem and any("LD" in l for l in mits)
      and any("A " in l for l in siem),
      "三菱用 LD/OUT，西门子用 A/=/S")

# ---------- 指标 4：程序语法校验通过率 ≥95% ----------
# 遍历所有 PLC × 所有动作，全组合都要通过
total_progs = 0
passed_progs = 0
total_lines = 0
passed_lines = 0
failures = []

for plc in PLC_DIALECTS:
    for act in ACTIONS:
        total_progs += 1
        prog = LadderGenerator.generate(act, {}, plc=plc)
        v = LadderValidator.validate(prog["ladder"], plc=plc)
        total_lines += v["total"]
        passed_lines += v["passed"]
        if v["valid"] and v["score"] >= 0.95:
            passed_progs += 1
        else:
            failures.append(f"{plc}/{act}: {v['score']:.0%} "
                            f"{v['errors'][:1]}")

line_rate = passed_lines / total_lines * 100 if total_lines else 0
check("指标4 语法校验通过率 ≥95%",
      line_rate >= 95,
      f"行级通过率 {line_rate:.1f}%（{passed_lines}/{total_lines} 行）")
check("所有 PLC×动作组合全部通过校验",
      passed_progs == total_progs,
      f"{passed_progs}/{total_progs}")
if failures:
    for f in failures[:5]:
        print("        失败：", f)

# ---------- 校验器能抓出错误（不能只会说OK）----------
bad = ["LD   M100", "FOO  X1", "MOV  Z999  D200"]
v = LadderValidator.validate(bad, plc="mitsubishi_fx5u")
check("校验器能抓出错助记符",
      not v["valid"] and any("FOO" in e["message"] for e in v["errors"]),
      f"抓到 {len(v['errors'])} 处错误")
v2 = LadderValidator.validate(["LD   M100", "OUT  M101"], plc="mitsubishi_fx5u")
check("校验器能抓出缺 END",
      not v2["valid"], f"错误: {v2['errors'][0]['message'][:24]}")

# ---------- 指标 3：单工序程序生成 ≤5 秒 ----------
times = []
for _ in range(20):
    t0 = time.perf_counter()
    agent.run("速度 50 夹持力 30 的取件动作", use_llm=False)
    times.append((time.perf_counter() - t0) * 1000)
avg = sum(times) / len(times)
mx = max(times)
check("指标3 单工序生成 ≤5 秒",
      mx <= 5000, f"平均 {avg:.2f}ms / 最慢 {mx:.2f}ms")

# ---------- 安全校验层：越界拦截 ----------
cases = [
    ("pick", {"speed": 9999}, "speed", "SPEED_LIMIT", "速度超上限"),
    ("pick", {"grip_f": 5000}, "grip_f", "GRIP_FORCE_LIMIT", "夹持力超限"),
    ("move", {"x": 99999}, "x", "COORD_OUT_OF_WORKSPACE", "坐标超工作空间"),
    ("move", {"y": -99999}, "y", "COORD_OUT_OF_WORKSPACE", "负坐标超界"),
    ("weld", {"current": 0.1}, "current", None, "焊接电流过低"),
]
ok_cnt = 0
for act, params, pname, code, desc in cases:
    r = agent.validate(act, params)
    viol = [v for v in r["violations"] if v["param"] == pname]
    if viol:
        ok_cnt += 1
        if code and viol[0]["code"] != code:
            print(f"        {desc}: code={viol[0]['code']}（预期 {code}）")
    else:
        print(f"        {desc}: 未被拦截！")
check("安全校验层拦截越界参数",
      ok_cnt == len(cases), f"{ok_cnt}/{len(cases)} 拦截成功")

# 正常参数不应被拦
r = agent.validate("pick", {"speed": 50, "acc": 100, "grip_f": 30})
check("正常参数不被拦截（无误报）",
      r["passed"], f"违反项 {len(r['violations'])}")

# ---------- 关键词兜底 ----------
CASES = [
    ("帮我抓一个工件", "pick"),
    ("把料放到工位上", "place"),
    ("沿着边涂胶", "glue"),
    ("给这个点焊一下", "weld"),
    ("移动到 300 100 50", "move"),
    # 回归用例：move 的同义词曾含单字「到」，
    # 导致「更换到3号工具」被误判成 move（Step22 修）
    ("更换到3号工具", "tool_change"),
    ("换刀到2号工具", "tool_change"),
    ("机械手更换，速度80", "tool_change"),
]
hit = 0
misses = []
for text, expect in CASES:
    p = agent._parse_with_keywords(text)
    if p["action"] == expect:
        hit += 1
    else:
        misses.append(f"{text} -> {p['action']}（预期 {expect}）")
rate = hit / len(CASES) * 100
check("关键词兜底动作识别 ≥90%（断网可用）",
      rate >= 90, f"{hit}/{len(CASES)} = {rate:.0f}%")
if misses:
    for m in misses:
        print("        ", m)

# ---------- 数字参数抽取 ----------
p = agent._parse_with_keywords("速度 150 夹持力 45 抓取工件")
check("数字参数抽取正确",
      p["params"].get("speed") == 150 and p["params"].get("grip_f") == 45,
      str(p["params"]))

# ---------- 回归：轨迹类型中文转枚举（Step22 修）----------
p = agent._parse_with_keywords("沿圆形轨迹涂胶，胶量0.8，半径50")
check("「圆形」正确转为 shape=circle",
      p["action"] == "glue" and p["params"].get("shape") == "circle",
      str(p["params"]))
p = agent._parse_with_keywords("直线涂胶，胶量0.5")
check("「直线」正确转为 shape=line",
      p["params"].get("shape") == "line", str(p["params"]))
# 圆弧应生成各家圆弧指令
for rb, kw in [("abb_irb120", "Circle"), ("kuka_kr_agilus", "CIRC"),
               ("efort_estar", "MOVC")]:
    prog = LadderGenerator.generate("glue", {"shape": "circle", "radius": 50},
                                    robot=rb)
    hit = any(kw in l for l in prog["robot_program"])
    check(f"  {rb} 圆弧生成 {kw}", hit)

# ---------- 异常输入不崩 ----------
try:
    agent.run("", use_llm=False)
    agent.validate("不存在的动作", {})
    agent._parse_with_keywords("!!!???")
    agent._parse_with_keywords("抓" * 200)
    ok = True
except Exception as e:
    ok = False
    print("        异常:", type(e).__name__, e)
check("异常输入不崩溃", ok)

# ---------- 完整流程输出结构 ----------
r = agent.run("涂胶 速度 200", use_llm=False)
need = ["parsed", "validation", "program", "syntax", "cost_ms", "metric_ok"]
miss = [k for k in need if k not in r]
check("run() 返回结构完整", not miss, f"缺: {miss}" if miss else "")
check("生成结果含 PLC 梯形图与机器人指令",
      len(r["program"]["ladder"]) > 0, f"梯形图 {len(r['program']['ladder'])} 行")

# ---------- 能力清单 ----------
caps = agent.get_capabilities()
need_keys = ["plc_models", "robot_models", "actions", "safety_rules", "stats"]
miss = [k for k in need_keys if k not in caps]
check("能力清单字段完整", not miss, f"缺: {miss}" if miss else "")
check("安全规则已定义", len(caps["safety_rules"]) >= 3,
      f"{len(caps['safety_rules'])} 条")

print("=" * 64)
passed = sum(1 for _, c in results if c)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 64)

if passed < total:
    print("未通过项：")
    for n, c in results:
        if not c:
            print(f"  - {n}")
    sys.exit(1)
print("全部通过")
