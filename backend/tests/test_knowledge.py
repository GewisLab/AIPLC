"""
知识库与智能问答测试

验证官方两项指标：
  - 内置知识条目 ≥20 条，涵盖控制原理/操作流程/常见故障排查
  - 知识问答响应 ≤3 秒

另验证检索准确率（目标 ≥85%）与降级兜底能力。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_knowledge.py
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.services.knowledge_base import knowledge_base as kb

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 64)
print("知识库与智能问答测试")
print("=" * 64)

# ---------- 1. 条目数量（官方要求 ≥20）----------
check("知识条目 ≥20 条（官方要求）",
      len(kb.entries) >= 20, f"实装 {len(kb.entries)} 条")

# ---------- 2. 三类覆盖（官方要求「涵盖」）----------
cats = {}
for e in kb.entries:
    cats[e["category"]] = cats.get(e["category"], 0) + 1
need = ["控制原理", "操作流程", "故障排查"]
missing = [c for c in need if cats.get(c, 0) == 0]
check("三大类全覆盖（控制原理/操作流程/故障排查）",
      not missing, f"{cats}" + (f" 缺{missing}" if missing else ""))

# ---------- 3. 字段完整性 ----------
bad = [e["id"] for e in kb.entries
       if not all(k in e for k in ("id", "category", "title", "keywords", "content"))]
check("所有条目字段完整", not bad, f"缺字段: {bad}" if bad else "")

empty_kw = [e["id"] for e in kb.entries if not e["keywords"]]
check("所有条目都有检索关键词", not empty_kw)

# ---------- 4. ID 唯一 ----------
ids = [e["id"] for e in kb.entries]
check("条目 ID 唯一", len(ids) == len(set(ids)))

# ---------- 5. 检索准确率（目标 ≥85%）----------
# 用「期望命中标题关键词」的方式判定
CASES = [
    ("伺服电机坏了怎么办", ["伺服"]),
    ("程序跑飞了", ["跑飞", "偏移"]),
    ("报警码AL.E001是什么意思", ["报警码"]),
    ("怎么从手动切到自动", ["手动", "自动"]),
    ("夹爪不动作", ["夹爪"]),
    ("温度过高怎么办", ["温度"]),
    ("Modbus TCP和RTU有什么区别", ["Modbus"]),
    ("什么是闭环控制", ["闭环"]),
    ("通信中断怎么排查", ["通信", "通讯"]),
    ("电机过载报警", ["过载"]),
    ("怎么回零", ["原点", "回零"]),
    ("IO和AI有什么区别", ["IO", "模拟量"]),
    ("梯形图怎么执行", ["梯形图", "PLC"]),
    ("急停后怎么复位", ["急停"]),
    ("程序下载流程", ["下载", "调试"]),
    ("换型生产怎么调", ["换型"]),
    ("碰撞了怎么办", ["碰撞"]),
    ("编码器有什么作用", ["编码器"]),
    ("开环和闭环区别", ["开环", "闭环"]),
    ("夹持力怎么调", ["夹爪", "夹持"]),
]

hit = 0
misses = []
for q, expect in CASES:
    r = kb.search(q, limit=3)
    titles = " ".join(x["title"] for x in r)
    ok = any(k in titles for k in expect)
    if ok:
        hit += 1
    else:
        misses.append((q, titles[:40] or "无结果"))

rate = hit / len(CASES) * 100
check("检索准确率 ≥85%",
      rate >= 85, f"{hit}/{len(CASES)} = {rate:.0f}%")
if misses:
    print("       未命中：")
    for q, t in misses:
        print(f"        - {q}  ->  {t}")

# ---------- 6. 检索耗时 ----------
t0 = time.perf_counter()
for _ in range(100):
    kb.search("电机过载报警怎么处理", limit=3)
sr = (time.perf_counter() - t0) / 100 * 1000
check("检索耗时 <50ms", sr < 50, f"{sr:.2f} ms/次")

# ---------- 7. 问答总耗时（官方 ≤3 秒）----------
# 先测不走 LLM 的降级路径（不依赖网络）
r = kb.ask("报警码AL.E001是什么意思", use_llm=False)
check("降级路径响应 ≤3 秒（官方要求）",
      r["cost_ms"] <= 3000, f"{r['cost_ms']} ms")
check("降级路径有答案", bool(r["answer"]), f"{len(r['answer'])} 字")
check("降级来源标记为 keyword", r["source"] == "keyword")

# ---------- 7b. 异步模式：连问 5 次也不能被大模型拖慢 ----------
t0 = time.perf_counter()
for q in ["伺服报警怎么办", "程序跑飞", "通信中断", "夹爪不动作", "温度过高"]:
    kb.ask(q, use_llm=True)
multi_ms = (time.perf_counter() - t0) * 1000
check("连续 5 次提问总耗时 ≤3 秒（异步不阻塞）",
      multi_ms <= 3000, f"{multi_ms:.1f} ms")
r3 = kb.ask("伺服报警怎么办", use_llm=True)
check("异步模式仍立即返回答案",
      r3["cost_ms"] <= 100 and bool(r3["answer"]),
      f"{r3['cost_ms']} ms")

# 【2026-10-28 修复 review：后台任务持有信号量会污染后续用例】
# 上面这轮 ask(use_llm=True) 启动了**真实 GLM-4 后台任务**，
# 它会一直持有 `_ai_semaphore` 直到请求结束（实测 6.26 秒）。
# ⇒ 后续要测「信号量空闲」时拿到的是「其实被占着」的状态，
# 断言变成时序相关的假绿/假红。
#
# 修法：这里把信号量换成一个**全新的空信号量** ——
# 后台 worker 持有的是旧对象（它已经拿到许可了，不受影响），
# 而后续用例面对的是一个干净的、确定空闲的信号量。
# 不依赖任何外部请求的完成时机 ⇒ 测试可重复。
import threading as _threading

kb._ai_semaphore = _threading.Semaphore(1)   # 全新、确定空闲
# 【2026-10-27 修正这条断言】
# 原来写的是 `r3["ai_pending"] is True`。
# 那条断言依赖「上面连问 5 次的 AI 任务恰好都已结束」这个**时序巧合** ——
# AI 并发被信号量限制为 1，5 个任务不可能同时跑完，
# 所以第 6 次提问多半抢不到许可，于是 ai_pending 是 False，
# 断言就挂了。
#
# 更要紧的是：那个 True 本来就是**谎报** ——
# 抢不到许可时后台任务根本没启动，答应用例无从生成，
# 却告诉前端「正在生成」，前端会拿着一个永远不会出结果的 job_id
# 白等到 TTL 过期。
#
# 现在改为断言**契约**（不依赖时序）：
#   ai_pending 为 True ⟺ 真的有个在跑的 AI 任务（有 job_id）
#
# 分两种情况各验一次：
#   ① 信号量空闲 → 任务能启动 → pending 与 job_id 都为真
#   ② 信号量占满 → 任务起不来 → pending 与 job_id 都为假（不谎报）
# 【2026-10-28 修复 review：acquire() 不能无超时阻塞】
# 原来这里写的是 `kb._ai_semaphore.acquire()`（**无 timeout**）——
# 而那个信号量可能正被一个**跑真实 GLM-4 HTTP 请求**的 worker 持有
# （前面那几轮 ask(use_llm=True) 启动了后台任务）。
#
# 失败模式：只要那个外部请求变慢或网络卡住，
# 主线程就**永久阻塞**在 acquire() 上 ——
# 本文件是 check() 脚本（末尾 sys.exit(1)，没有 pytest 的 per-test 超时），
# ⇒ 整个套件挂着、CI 永远拿不到退出码。
# 比原来那条「时序巧合断言失败」更糟。
#
# 修法（按评审建议）：临时把信号量换成 **Semaphore(0)** ——
# 它天生就是「占满」的，不依赖任何真实网络请求的状态，
# 且 acquire(blocking=False) 立刻失败、绝不阻塞。
# 用完在 finally 里换回原信号量。
import threading as _threading

kb._ai_store.clear()
_orig_sem = kb._ai_semaphore
kb._ai_semaphore = _threading.Semaphore(0)   # 0 许可 = 永久占满
try:
    r_busy = kb.ask("伺服报警怎么办", use_llm=True)
finally:
    kb._ai_semaphore = _orig_sem              # 换回原信号量

kb._ai_store.clear()
r_free = kb.ask("伺服报警怎么办", use_llm=True)

check("信号量占满时 ai_pending 与 ai_job_id 都为假（不谎报）",
      r_busy["ai_pending"] is False and r_busy["ai_job_id"] is None,
      f"pending={r_busy['ai_pending']} job_id={r_busy['ai_job_id']}")
check("信号量空闲时 ai_pending 与 ai_job_id 都为真（真的在生成）",
      r_free["ai_pending"] is True and bool(r_free["ai_job_id"]),
      f"pending={r_free['ai_pending']} job_id={r_free['ai_job_id']}")
check("异步模式标记 ai_skipped（本次没排上 AI 任务时为 True）",
      r_busy.get("ai_skipped") is True and r_free.get("ai_skipped") is False,
      f"忙时={r_busy.get('ai_skipped')} 闲时={r_free.get('ai_skipped')}")

# ---------- 8. 步骤图解（官方要求「文字+步骤图解」）----------
withsteps = [e for e in kb.entries if e.get("steps")]
check("带步骤图解的条目 ≥15 条",
      len(withsteps) >= 15, f"{len(withsteps)} 条有 steps")
r2 = kb.ask("急停后怎么复位", use_llm=False)
check("问答返回步骤图解", len(r2["steps"]) > 0,
      f"{len(r2['steps'])} 步：{r2['steps'][0][:24] if r2['steps'] else ''}")

# ---------- 9. 引用来源可追溯 ----------
check("返回引用条目", len(r2["references"]) > 0,
      f"{len(r2['references'])} 条")
check("引用含标题与分类",
      all("title" in x and "category" in x for x in r2["references"]))

# ---------- 10. 异常输入不崩 ----------
try:
    empty = kb.ask("", use_llm=False)
    junk = kb.ask("!!!???###", use_llm=False)
    longq = kb.ask("电" * 500, use_llm=False)
    ok = True
except Exception as e:
    ok = False
    print("异常:", type(e).__name__, e)
check("空问题/乱码/超长输入不崩溃", ok)
check("空问题返回错误提示",
      empty.get("ok") is False and "不能为空" in empty.get("error", ""))
check("乱码问题不抛异常", junk.get("ok") is True)
check("超长问题不抛异常", longq.get("ok") is True)

# ---------- 11. 统计接口 ----------
st = kb.get_stats()
need_keys = ["total_entries", "requirement", "meets_requirement",
             "by_category", "queries", "hit_rate"]
miss = [k for k in need_keys if k not in st]
check("统计字段完整", not miss, f"缺: {miss}" if miss else "")
check("meets_requirement 为真", st["meets_requirement"] is True)

# ---------- 12. get_all 结构 ----------
allk = kb.get_all()
check("get_all 返回分组统计",
      set(allk["by_category"].keys()) >= {"控制原理", "操作流程", "故障排查"},
      str(allk["by_category"]))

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
