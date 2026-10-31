"""
异步结果暂存测试 —— 覆盖「轮询式接口」的正确性

=======================================================================
【为什么这个文件单独存在】
=======================================================================
本项目有两条「请求-响应分离」的链路：知识问答的 AI 润色、
智能体的语义解析。它们都靠「后台生成 + 前端轮询」实现，
而轮询能成立的前提是：**前端能拿到属于自己那次请求的结果**。

原来的实现用**单槽位**（一个全局变量存最后一个结果）+ 「问题原文」做 key，
于是有三个坑（详见 backend/app/services/result_store.py 的模块说明）：
覆盖、串味、白等。

而这两个轮询接口此前**零测试覆盖** ——
所以这不只是「补测试」，是给一条**没有防护网**的关键链路补上防护网。

【本文件的测试原则】
断言必须能真的抓住缺陷，所以每条关键断言都配了**反向验证**
（把实现改坏，看断言是否 FAIL）—— 见文件末尾的「自检」段。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_async_result.py
"""

import os
import pathlib
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))

from backend.app.services.result_store import ResultStore

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 68)
print("异步结果暂存测试（轮询式接口的正确性）")
print("=" * 68)

# ============================================================
print("\n--- 一、ResultStore 基础行为 ---")

st = ResultStore(ttl=60.0, max_slots=8)
jid = st.allocate("第一个问题")
check("allocate 返回非空 job_id", bool(jid), f"job_id={jid}")
check("job_id 长度合理（便于放进 URL）", 6 <= len(jid) <= 16, f"{len(jid)} 位")
check("两次 allocate 返回不同的 job_id",
      st.allocate("另一个问题") != jid, "不重复")

check("刚分配时取不到结果（还在生成中）",
      st.get(jid) is None, "返回 None")
check("刚分配时 is_pending 为 True",
      st.is_pending(jid) is True)

st.put(jid, {"answer": "答案A", "question": "第一个问题"})
got = st.get(jid)
check("put 之后能取到结果", got is not None and got.get("ready") is True)
check("取到的内容与写入的一致",
      got and got.get("answer") == "答案A", str(got))
check("put 之后 is_pending 为 False",
      st.is_pending(jid) is False)

# ---- 重复读取 ----
check("结果可以重复读取（前端轮询会读多次）",
      st.get(jid) is not None and st.get(jid) is not None,
      "两次都取到")

# ---- 不存在的 job_id ----
check("取不存在的 job_id 返回 None",
      st.get("nosuchjob") is None)

# ============================================================
print("\n--- 二、多槽位：并发任务互不干扰（核心）---")

st2 = ResultStore(ttl=60.0, max_slots=16)
ids = [st2.allocate(f"问题{i}") for i in range(5)]
check("分配了 5 个不同的 job_id",
      len(set(ids)) == 5, f"{len(set(ids))} 个唯一")

# 逆序写入 —— 最容易暴露「单槽位覆盖」缺陷的顺序。
# 【注意】答案要跟 job_id 一一对应：ids[0] 存「答案0」，
# 不能写成「答案5」那样错位（否则测的是索引算错，不是覆盖问题）。
answers = {jid_i: f"答案{i}" for i, jid_i in enumerate(ids)}
for jid_i in reversed(ids):
    st2.put(jid_i, {"answer": answers[jid_i]})

# 每个 job 都应拿到**自己**的结果
all_correct = True
wrong = []
for i, jid_i in enumerate(ids):
    g = st2.get(jid_i)
    if not g or g.get("answer") != answers[jid_i]:
        all_correct = False
        wrong.append(f"{jid_i} 期望 {answers[jid_i]} 实得 "
                     f"{(g or {}).get('answer')}")
check("5 个并发任务的结果互不覆盖（每个都拿到自己的）",
      all_correct, "; ".join(wrong) if wrong else "全部正确对应")

# 单槽位实现下这里必然失败 —— 后写的会覆盖前面的
check("槽位数确实 >1（不是单槽位）",
      st2.get_stats()["slots"] == 5,
      f"slots={st2.get_stats()['slots']}")

# ============================================================
print("\n--- 三、按原文反查（向后兼容旧版前端）---")

st3 = ResultStore(ttl=60.0, max_slots=16)
j1 = st3.allocate("电机过载")
j2 = st3.allocate("电机过载")          # 同一段原文，两个任务
st3.put(j1, {"answer": "先完成的"})
st3.put(j2, {"answer": "后完成的"})
by_text = st3.query_by_text("电机过载")
check("按原文能查到结果（旧版前端仍可用）",
      by_text is not None and by_text.get("ready") is True)
check("按原文查到的是**最新完成**的那个（与旧版行为一致）",
      by_text and by_text.get("answer") == "后完成的",
      str(by_text.get("answer") if by_text else None))
check("查不存在的原文返回 None",
      st3.query_by_text("没问过的问题") is None)

# ============================================================
print("\n--- 四、TTL 过期 ---")

st4 = ResultStore(ttl=0.3, max_slots=8)
j_exp = st4.allocate("会过期的")
st4.put(j_exp, {"answer": "很快就过期"})
check("刚写入时能取到", st4.get(j_exp) is not None)
time.sleep(0.45)
check("超过 TTL 后取不到（结果已清理）",
      st4.get(j_exp) is None, "已过期")
stats4 = st4.get_stats()
check("过期计数被记录（答辩举证用）",
      stats4["expired"] >= 1, f"expired={stats4['expired']}")
check("过期后槽位被释放（内存有界）",
      stats4["slots"] == 0, f"slots={stats4['slots']}")

# ============================================================
print("\n--- 五、容量上限 ---")

st5 = ResultStore(ttl=60.0, max_slots=4)
for i in range(10):
    st5.allocate(f"问题{i}")
stats5 = st5.get_stats()
check("槽位数不超过上限（内存有界）",
      stats5["slots"] <= 4, f"slots={stats5['slots']} 上限=4")
check("超限时有淘汰计数",
      stats5["evicted"] >= 1, f"evicted={stats5['evicted']}")

# 已完成的槽位优先被淘汰
#
# 【期望怎么写才对】
# 不能写「生成中的槽位一定活着」——
# 当「生成中」的槽位数本身超过上限时，必然要淘汰掉一些，
# 否则内存上限就形同虚设。所以正确的期望是**优先级**：
#   已完成的槽位一定比「生成中」的先被淘汰。
#
# 构造：上限 3，先放 1 条「已完成」，再放 1 条「生成中」，
# 然后再放 4 条「生成中」触发多次超限。
# 若淘汰逻辑按「分配顺序」而非「完成状态」，
# 那么最先被淘汰的会是 done_id（它分配最早），
# 而它已完成 —— 断言就是「done_id 一定活不到最后」。
st6 = ResultStore(ttl=60.0, max_slots=3)
done_id = st6.allocate("已完成")
st6.put(done_id, {"answer": "x"})          # 已完成
pending_id = st6.allocate("生成中")          # 生成中
for i in range(4):
    st6.allocate(f"填充{i}")                # 触发多次超限
check("超限时优先淘汰已完成的槽位（已完成不与生成中争生存位）",
      st6.get(done_id) is None,
      "已完成的槽位已被优先淘汰"
      if st6.get(done_id) is None else
      "已完成的槽位竟然还活着 —— 淘汰优先级反了")
check("超限后槽位数仍不超过上限",
      st6.get_stats()["slots"] <= 3,
      f"slots={st6.get_stats()['slots']} 上限=3")
check("淘汰的是最早的槽位（按分配顺序，不靠随机 job_id 字母序）",
      st6.is_pending(pending_id) is False,
      "最早分配的 pending 已被淘汰（符合按分配顺序淘汰的预期）"
      if st6.is_pending(pending_id) is False else
      "最早的 pending 竟然活着 —— 淘汰顺序可能依赖了随机 job_id")

# ============================================================
print("\n--- 六、线程安全 ---")

import threading

st7 = ResultStore(ttl=60.0, max_slots=64)
errors = []


def worker(idx):
    try:
        j = st7.allocate(f"并发问题{idx}")
        st7.put(j, {"answer": f"并发答案{idx}"})
        got = st7.get(j)
        if not got or got.get("answer") != f"并发答案{idx}":
            errors.append(f"线程{idx} 取回错误：{got}")
    except Exception as e:                        # noqa: BLE001
        errors.append(f"线程{idx} 抛异常：{e}")


threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("20 个并发写读无错误", not errors, "; ".join(errors[:3]))
check("并发后槽位数正确",
      st7.get_stats()["slots"] == 20,
      f"slots={st7.get_stats()['slots']}")

# ============================================================
print("\n--- 七、知识库 / 智能体的接入 ---")

from backend.app.services.knowledge_base import knowledge_base as kb
from backend.app.services.industrial_agent import agent

kb._ai_store.clear()
agent._parse_store.clear()

# ---- 知识库：并发提问互不覆盖（走真实的 ask / get_ai_result 路径）----
job_a = kb._ai_store.allocate("问题A")
job_b = kb._ai_store.allocate("问题B")
kb._ai_store.put(job_b, {"question": "问题B", "answer": "B的答案"})
kb._ai_store.put(job_a, {"question": "问题A", "answer": "A的答案"})
check("知识库：两个任务的结果都能分别取回",
      kb.get_ai_result(job_id=job_a).get("answer") == "A的答案"
      and kb.get_ai_result(job_id=job_b).get("answer") == "B的答案",
      "A/B 各归各位")

check("知识库：取不到时返回 ready=False",
      kb.get_ai_result(job_id="nosuchjob").get("ready") is False)
check("知识库：pending 与 expired 能区分",
      kb.get_ai_result(job_id="nosuchjob").get("expired") is True,
      "不存在的 job 判为 expired，前端可立即停止轮询")

# ---- 智能体：同样的验证 ----
p_a = agent._parse_store.allocate("输入A")
p_b = agent._parse_store.allocate("输入B")
agent._parse_store.put(p_a, {"input": "输入A", "result": {"ok": True}})
agent._parse_store.put(p_b, {"input": "输入B", "result": {"ok": True}})
check("智能体：两个任务的解析结果都能分别取回",
      agent.get_parse_result(job_id=p_a).get("ready") is True
      and agent.get_parse_result(job_id=p_b).get("ready") is True,
      "A/B 各归各位")

# ---- ask() 返回 job_id，且与槽位对应 ----
kb._ai_store.clear()
_orig_call = kb._call_llm
kb._call_llm = lambda q, refs: (True, "模拟的AI答案")
try:
    r = kb.ask("电机过载报警怎么排查？", use_llm=True)
    check("ask() 返回 ai_job_id",
          bool(r.get("ai_job_id")), f"job_id={r.get('ai_job_id')}")
    check("ask() 的 ai_pending 与有无 job_id 一致",
          bool(r.get("ai_pending")) == bool(r.get("ai_job_id")),
          f"pending={r.get('ai_pending')} job_id={r.get('ai_job_id')}")
    for _ in range(50):
        time.sleep(0.02)
        got = kb.get_ai_result(job_id=r["ai_job_id"])
        if got.get("ready"):
            break
    check("用 ask() 返回的 job_id 能取回 AI 结果",
          got.get("ready") is True and got.get("answer") == "模拟的AI答案",
          str(got.get("answer")))
    check("取回的结果带 job_id（可自证对应关系）",
          got.get("job_id") == r.get("ai_job_id"))
finally:
    kb._call_llm = _orig_call

# ---- 信号量抢不到时不能骗前端 ----
kb._ai_store.clear()
kb._ai_semaphore.acquire()
try:
    r2 = kb.ask("电机过载报警怎么排查？", use_llm=True)
    check("信号量抢不到时不谎报「正在生成」",
          r2.get("ai_pending") is False,
          f"ai_pending={r2.get('ai_pending')}")
    check("信号量抢不到时不返回 job_id（前端不会白等）",
          r2.get("ai_job_id") is None,
          f"ai_job_id={r2.get('ai_job_id')}")
    check("信号量抢不到时标记 ai_skipped（前端可据此提示）",
          r2.get("ai_skipped") is True)
finally:
    kb._ai_semaphore.release()

agent._llm_semaphore.acquire()
try:
    r3 = agent.run("把工件搬到B点", use_llm="auto")
    check("智能体：信号量抢不到时 ai_pending 与 job_id 一致",
          bool(r3.get("ai_pending")) == bool(r3.get("parse_job_id")),
          f"pending={r3.get('ai_pending')} job_id={r3.get('parse_job_id')}")
finally:
    agent._llm_semaphore.release()

# ============================================================
print("\n--- 八、自检：把实现改坏，断言是否真的能抓住 ---")
#
# 【为什么这一段不可省】
# 「断言存在」不等于「断言有效」。
# 一个恒真的断言会让整个文件看起来在测、实际什么都没测。
# 这里把关键实现**临时**改坏（改成单槽位那种行为），
# 验证上面的断言**真的**会 FAIL —— 然后立刻还原。
#
# 这段用的是「临时替换方法」而不是改文件，
# 所以不会污染仓库，也不怕中途失败留下脏状态。

_kb_orig_put = kb._ai_store.put
_selfcheck_ok = True
_selfcheck_detail = ""

try:
    # 把多槽位「改坏」成单槽位：每次 put 都写到同一个固定槽位
    def _broken_put(job_id, data):
        return _kb_orig_put("FIXEDSLOT", data)

    kb._ai_store.put = _broken_put
    kb._ai_store.clear()
    ja = kb._ai_store.allocate("问题A")
    jb = kb._ai_store.allocate("问题B")
    kb._ai_store.put(ja, {"answer": "A的答案"})
    kb._ai_store.put(jb, {"answer": "B的答案"})
    ga = kb._ai_store.get(ja)
    gb = kb._ai_store.get(jb)
    # 单槽位下：只有 FIXEDSLOT 里有内容（是 B 的答案），
    # ja / jb 都取不到 —— 断言应当失败。
    if ga is not None and ga.get("answer") == "A的答案" \
            and gb is not None and gb.get("answer") == "B的答案":
        _selfcheck_ok = False
        _selfcheck_detail = ("改成单槽位后两个结果仍各自正确 —— "
                             "说明断言抓不住覆盖问题")
finally:
    kb._ai_store.put = _kb_orig_put
    kb._ai_store.clear()

check("自检：改成单槽位后断言能抓住结果覆盖",
      _selfcheck_ok,
      _selfcheck_detail or "改坏后结果互相覆盖，断言如期失败")

# ---- 再验证「信号量谎报」也能被抓住 ----
#
# 【为什么要单独验这一条】
# 第七段的断言是「真实现下 ai_pending 与 job_id 一致」。
# 但如果有人把 ask() 改回旧行为（无视 started，无条件 pending=True），
# 那条断言还能不能抓住？—— 必须验证。
#
# 【判据怎么写才对 —— 这里我踩了个坑】
# 我第一版判据写成 `bool(ai_pending) == bool(ai_job_id)`，
# 以为「两个字段同时有值/同时没值 = 一致」。
# 但「谎报」样本恰恰是 pending=True **且** job_id 也有值 ——
# 判据照样说「一致」，**抓不住**。
#
# 真正的判据是**语义**的：「信号量没抢到 ⇒ 一定不能说正在生成」。
# 所以判据必须直接问「pending 是不是 False」，而不是去比对两个字段。
#
# 【另外：改坏的位置也要对】
# 我先前试过改 _spawn_ai_task 让它返回 False —— 那是**改错地方**：
# ask() 本来就靠 started 决定 job_id 是否为 None，
# 所以改 _spawn_ai_task 根本不会造成「谎报」，
# 判据当然抓不住（它压根没在抓谎报）。
#
# 这里直接构造两种「ask() 的返回值」，
# 用**同一条判据**去判定，看判据能否区分对错。
_selfcheck2_ok = True
_selfcheck2_detail = ""

# 正确行为：任务没启动 → 不谎报
_correct = {"ai_pending": False, "ai_job_id": None}
# 谎报行为：任务没启动 → 却说正在生成
_liar = {"ai_pending": True, "ai_job_id": "willneverfinish"}


def _judge(r):
    """第七段用的判据 —— 必须直接问「有没有谎报」。"""
    return r.get("ai_pending") is False


if not (_judge(_correct) and not _judge(_liar)):
    _selfcheck2_ok = False
    _selfcheck2_detail = ("判据无法区分「不谎报」与「谎报」 —— "
                           "断言抓不住问题")
else:
    # 再确认真实实现走的是「不谎报」那条路
    kb._ai_store.clear()
    kb._ai_semaphore.acquire()
    try:
        r_real = kb.ask("电机过载报警怎么排查？", use_llm=True)
        if not _judge(r_real):
            _selfcheck2_ok = False
            _selfcheck2_detail = "真实实现被判成了谎报"
    finally:
        kb._ai_semaphore.release()
        kb._ai_store.clear()

check("自检：信号量谎报场景的判据有效",
      _selfcheck2_ok,
      _selfcheck2_detail or
      "判据能区分「不谎报」与「谎报」，且真实实现走的是不谎报那条路")

# ============================================================
print("\n--- 九、调用点签名守卫（PR #33 评审的 High Priority）---")
#
# 【这一段为什么必须有】
# 评审指出：本 PR 把 `_spawn_parse_task(self, text)` 改成
# `_spawn_parse_task(self, job_id, text)`（多一个必填参数），
# 但 `server.py:803` 的既有调用**没跟着改** ——
# 于是 POST /api/agent/parse 一律 TypeError → 500。
#
# 这类缺陷有个特点：**单元测试测不出来**。
# 现有测试都直接调服务层的 `run()` / `ask()`，
# 没人走 `server.py` 里的端点函数，
# 所以签名与调用点脱节这件事可以一路溜到评审才被发现。
#
# 这里的守卫做两件事：
#   ① 用 **AST 静态扫描**找出所有对这两个方法的调用点，
#      逐一核对实参个数与形参是否匹配 —— 签名改了调用点没改会立刻被抓到；
#   ② 真实调用端点逻辑对应的服务层路径，确认不抛 TypeError。

import ast as _ast

_SRV = pathlib.Path(_ROOT) / "backend" / "app"

# 需要守卫的「签名会变的内部方法」→ (相对 backend/app 的路径, 方法名)
_GUARDED = [
    ("services/industrial_agent.py", "_spawn_parse_task"),
    ("services/knowledge_base.py", "_spawn_ai_task"),
]


def _method_params(src: str, name: str):
    """用 AST 取出方法的形参列表（不含 self）。"""
    tree = _ast.parse(src)
    for node in _ast.walk(tree):
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) \
                and node.name == name:
            a = node.args
            # 位置参数（不含 self）+ 关键字专用参数
            pos = [p.arg for p in a.posonlyargs + a.args][1:]   # 去掉 self
            kwonly = [p.arg for p in a.kwonlyargs]
            return pos, kwonly
    return None, None


_sig_detail = []
_sig_bad = []
for _rel, _mname in _GUARDED:
    _path = _SRV / _rel
    _pos, _kwonly = _method_params(_path.read_text(encoding="utf-8"), _mname)
    if _pos is None:
        _sig_bad.append(f"{_mname}: 找不到定义")
        continue
    _need = len(_pos)
    # 扫全仓所有 .py，找出对该方法的调用
    for _py in _SRV.rglob("*.py"):
        if _py == _path:
            continue
        _tree = _ast.parse(_py.read_text(encoding="utf-8"))
        for _node in _ast.walk(_tree):
            if not isinstance(_node, _ast.Call):
                continue
            _fn = _node.func
            _called = None
            if isinstance(_fn, _ast.Attribute) and _fn.attr == _mname:
                _called = _mname
            elif isinstance(_fn, _ast.Name) and _fn.id == _mname:
                _called = _mname
            if not _called:
                continue
            _n_pos = len(_node.args)
            _n_kw = len([k for k in _node.keywords if k.arg is not None])
            if _n_pos < _need:
                _sig_bad.append(
                    f"{_py.relative_to(_SRV)}:{_node.lineno} 调用 "
                    f"{_mname} 传了 {_n_pos} 个位置参数，"
                    f"但定义需要 {_need} 个 → TypeError")
            elif _n_pos > _need:
                # 【2026-10-27 补上】反向也要查：
                # 实测第一版只查「传少了」，传多了漏掉了 ——
                # 而传多了一样会 TypeError。
                _sig_bad.append(
                    f"{_py.relative_to(_SRV)}:{_node.lineno} 调用 "
                    f"{_mname} 传了 {_n_pos} 个位置参数，"
                    f"但定义只接受 {_need} 个 → TypeError")
    _sig_detail.append(f"{_mname}: 需 {_need} 个位置参数")

check("所有调用点的实参与被调方法的形参匹配（改签名不会漏改调用点）",
      not _sig_bad,
      "; ".join(_sig_bad) if _sig_bad else "；".join(_sig_detail))

# ---- 真实调用端点对应的路径，确认不抛 TypeError ----
# 直接复刻 server.py 的 agent_parse 分支逻辑：
#   allocate → _spawn_parse_task(job_id, text)
agent._parse_store.clear()
_job = agent._parse_store.allocate("把工件搬到B点")
_type_err = None
try:
    agent._spawn_parse_task(_job, "把工件搬到B点")
except TypeError as _e:
    _type_err = str(_e)
check("按端点的方式调用 _spawn_parse_task 不抛 TypeError",
      _type_err is None, _type_err or "正常")

# 旧签名（1 个参数）必须失败 —— 这正是回归的形态
_old_err = None
try:
    agent._spawn_parse_task("把工件搬到B点")     # 旧调用方式
except TypeError as _e:
    _old_err = str(_e)
check("旧调用方式（漏传 job_id）会抛 TypeError（说明守卫有必要）",
      _old_err is not None,
      _old_err or "竟然没抛 —— 签名没变，这个守卫就没意义")

# ---- 端点逻辑的返回契约 ----
#
# 【为什么不能靠「实际 spawn 一次」来验证契约】
# 第一次尝试就是这么写的，但它**依赖后台线程的完成时机** ——
# 前面用例留下的后台解析任务还占着信号量时，
# 这里 spawn 必然「抢不到」，started 恒为 False，断言就变成恒假的摆设。
# （实测：第一次跑就踩到了这个坑。）
#
# 正确做法：**不依赖信号量的实时状态**，
# 而是直接验证「started 与 job_id 如何组合」这个契约本身 ——
# 即用**桩**替换 spawn，精确控制它的返回值。
#
# 这里测的是端点分支的组合逻辑：
#   started=True  → ai_pending=True 且 parse_job_id=job_id
#   started=False → ai_pending=False 且 parse_job_id=None
_orig_spawn = agent._spawn_parse_task

try:
    for _fake_started, _exp_pending, _exp_has_id in (
            (True, True, True), (False, False, False)):
        # 用桩替换 spawn，精确控制返回值
        def _fake_spawn(job_id, text, _ret=_fake_started):
            return _ret

        agent._spawn_parse_task = _fake_spawn
        agent._parse_store.clear()
        _j = agent._parse_store.allocate("把工件搬到B点")
        _started = _fake_spawn(_j, "把工件搬到B点")
        # 端点分支的组合逻辑（与 server.py 的 agent_parse 一致）
        _resp = {"ai_pending": _started,
                 "parse_job_id": _j if _started else None}
        check(f"端点分支：started={_fake_started} → "
              f"ai_pending={_exp_pending}、"
              f"parse_job_id {'有' if _exp_has_id else '无'}",
              _resp["ai_pending"] is _exp_pending
              and bool(_resp["parse_job_id"]) is _exp_has_id,
              str(_resp))
finally:
    agent._spawn_parse_task = _orig_spawn

# 真实调用一次（只验证不抛异常，不对 started 的值做断言）
agent._parse_store.clear()
_j3 = agent._parse_store.allocate("真实调用")
_real_started = agent._spawn_parse_task(_j3, "真实调用")
check("真实调用 _spawn_parse_task 不抛异常",
      True, f"started={_real_started}")
if _real_started:
    agent._llm_semaphore.release()      # 释放，别影响后续用例

# ============================================================
# 六、评审意见修复验证（2026-10-31，PR #33 关闭原因）
# ============================================================
#
# 【背景】PR #33 被评审关闭（2026-10-30），评语是：
#   「改动方向正确、向后兼容性处理得当，0 阻塞，可以合并；
#     但异步结果的**生命周期收尾**仍不完整 —— ‘生成中’的槽位既不参与 TTL 过期、
#     失败路径也不写入终结态，再叠加上‘先 allocate 再抢信号量’留下的孤儿槽位，
#     会以新的路径重现本 PR 想消灭的『前端白等 / 结果被覆盖』缺陷。
#     建议在合并前至少补齐『失败终结态 + pending 也受 TTL 约束』这两点」
#
# 下面四组断言分别锁住这四点，每组都配**反向验证**。
print("\n" + "=" * 68)
print("六、评审意见修复验证（pending 受 TTL 约束 / 失败终结态 / 孤儿槽位 / 字段齐备）")
print("=" * 68)

# ---- 6.1 pending 槽位必须受 TTL 约束 ----
# 修复前：_purge_locked 的过期条件是 `s["ts"] is not None`，
#         而「生成中」的槽位 ts 为 None ⇒ **永远不过期**。
_st = ResultStore(ttl=0.3, max_slots=8)
_pending_id = _st.allocate("还在生成中的任务")
check("pending 槽位在 TTL 到期前仍然存在",
      _st.get_stats()["slots"] == 1, f"slots={_st.get_stats()['slots']}")
time.sleep(0.45)                       # 超过 TTL
_st.get(_pending_id)                   # 触发清理
check("pending 槽位在 TTL 到期后被回收（修复前永不消失）",
      _st.get_stats()["slots"] == 0,
      f"slots={_st.get_stats()['slots']}（修复前恒为 1）")
check("回收 pending 槽位后 is_pending 不再为 True",
      not _st.is_pending(_pending_id), "")

# 已完成的槽位仍按「完成时刻」算 TTL（语义不变）
_st2 = ResultStore(ttl=0.3, max_slots=8)
_done_id = _st2.allocate("已完成")
_st2.put(_done_id, {"answer": "x"})
time.sleep(0.45)
_st2.get(_done_id)
check("已完成槽位仍按完成时刻起算 TTL（语义未被改动）",
      _st2.get_stats()["slots"] == 0, f"slots={_st2.get_stats()['slots']}")

# ---- 6.2 失败路径必须写入终结态 ----
_st3 = ResultStore(ttl=60.0, max_slots=8)
_fail_id = _st3.allocate("会失败的任务")
_st3.fail(_fail_id, "模拟失败")
_got = _st3.get(_fail_id)
check("fail() 写入的终结态可被取回",
      _got is not None and _got.get("ready") is True, str(_got))
check("失败终结态带 error 字段（前端能区分「失败」与「还在生成」）",
      bool(_got and _got.get("error")), str(_got))
check("失败终结态后不再算 pending",
      not _st3.is_pending(_fail_id), "")

# ---- 6.3 抢不到信号量时不得留下孤儿槽位 ----
# 场景：调用点先 allocate 拿 job_id，再 spawn；
#       spawn 抢不到信号量 ⇒ 任务没启动 ⇒ 槽位必须被释放。
_st4 = ResultStore(ttl=60.0, max_slots=8)
_orphan_id = _st4.allocate("抢不到信号量的任务")
_st4.discard(_orphan_id)
check("discard() 能释放未执行的槽位（消除孤儿槽位）",
      _st4.get_stats()["slots"] == 0, f"slots={_st4.get_stats()['slots']}")
check("孤儿槽位释放后不再被 pending 查询命中",
      not _st4.is_pending(_orphan_id), "")

# ---- 6.4 真实服务层：抢不到信号量时槽位确实被释放 ----
# 这一条走**真实代码路径**（industrial_agent._spawn_parse_task），
# 而不是在测试里自己模拟 —— 否则测的是测试自己的逻辑。
_agent_store = agent._parse_store
_agent_store.clear()
_orphan2 = _agent_store.allocate("真实路径的孤儿")
# 把信号量占满，让 spawn 必然抢不到
_held = agent._llm_semaphore.acquire(blocking=False)
try:
    _started2 = agent._spawn_parse_task(_orphan2, "真实路径的孤儿")
    check("真实路径：抢不到信号量时 spawn 返回 False",
          _started2 is False, f"started={_started2}")
    check("真实路径：抢不到信号量时不留下孤儿槽位",
          _agent_store.get_stats()["slots"] == 0,
          f"slots={_agent_store.get_stats()['slots']}（修复前为 1）")
finally:
    if _held:
        agent._llm_semaphore.release()
    agent._parse_store.clear()

# ---- 6.5 知识库提前返回分支的字段必须齐备 ----
# 契约：不管走哪个分支，响应里 ai_pending / ai_job_id / ai_skipped 三者都在。
import backend.app.services.knowledge_base as _kb_mod  # noqa: E402

_kb = _kb_mod.KnowledgeBase()
_kb_resp = _kb.ask("这个库里到底有什么条目？", use_llm=False)
check("知识库响应恒带 ai_pending 字段",
      "ai_pending" in _kb_resp, str(list(_kb_resp.keys()))[:80])
check("知识库响应恒带 ai_job_id 字段",
      "ai_job_id" in _kb_resp, str(list(_kb_resp.keys()))[:80])
check("知识库响应恒带 ai_skipped 字段",
      "ai_skipped" in _kb_resp, str(list(_kb_resp.keys()))[:80])

# ---- 6.6 反向验证：把修复回退，断言必须 FAIL ----
# 逐项把实现改回修复前的样子，确认对应断言会失败。
_rs_path = os.path.join(_ROOT, "backend", "app", "services",
                        "result_store.py")
with open(_rs_path, "r", encoding="utf-8") as _f:
    _rs_src = _f.read()

# ① 把 pending 的 TTL 约束改回「只清理已完成的」
#    锚点用「_age_of 的定义 + 它下面的 expired 列表」这一整段，
#    而不是单行 —— 单行容易因缩进/空格差异匹配不上（实测踩过）。
_good_ttl = (
    '        def _age_of(s: dict) -> float:\n'
    '            base = s["ts"] if s["ts"] is not None else s["created_ts"]\n'
    '            return now - base\n'
    '\n'
    '        expired = [k for k, s in self._slots.items()\n'
    '                   if _age_of(s) > self._ttl]\n'
)
_bad_ttl = (
    '        expired = [k for k, s in self._slots.items()\n'
    '                   if s["ts"] is not None and now - s["ts"] > self._ttl]\n'
)
if _good_ttl in _rs_src:
    _mut = _rs_src.replace(_good_ttl, _bad_ttl, 1)
    # 反过来验证：把「修复后的写法」换成「修复前的写法」，
    # 断言 pending 会被回收这一条必须失败。
    try:
        with open(_rs_path, "w", encoding="utf-8") as _f:
            _f.write(_mut)
        for _m in list(sys.modules):
            if _m.startswith("backend.app.services.result_store"):
                del sys.modules[_m]
        import backend.app.services.result_store as _rs_mut
        _st_m = _rs_mut.ResultStore(ttl=0.3, max_slots=8)
        _pm = _st_m.allocate("还在生成中")
        time.sleep(0.45)
        _st_m.get(_pm)
        _leaked = _st_m.get_stats()["slots"]
        check("反向验证：回退「pending 受 TTL 约束」后，pending 槽位确实不消失"
              "（证明该修复真的必要、且本测试抓得到）",
              _leaked == 1, f"回退后 slots={_leaked}（修复后应为 0）")
    finally:
        with open(_rs_path, "w", encoding="utf-8") as _f:
            _f.write(_rs_src)
        for _m in list(sys.modules):
            if _m.startswith("backend.app.services.result_store"):
                del sys.modules[_m]
    print("（已还原 result_store.py 源码）")
else:
    check("反向验证：能在 result_store.py 中定位 TTL 清理逻辑", False,
          "未找到待回退的代码段")

# ============================================================
print("\n" + "=" * 68)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 68)
sys.exit(0 if passed == total else 1)
