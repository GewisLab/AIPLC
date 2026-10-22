"""
WebSocket 死连接清理与离线帧广播测试 —— issue #8 · H2 + H3

【为什么需要这个测试】
### H2：死连接不清理
原 `_broadcast()` 里：
    asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)
**返回的 Future 被直接丢掉。**

send_json 是在事件循环里执行的，异常发生在**异步任务内部**，
外层线程的 try/except 根本捕获不到 → dead 列表永远是空的。

后果：页面刷新或网络断开后，旧 WebSocket 仍留在订阅集合里，
订阅者泄漏 + 发送任务持续积压。

### H3：断线不广播离线状态
`except ModbusError` 分支只更新 `self._latest`，**没有调用 `_broadcast()`**。
依赖 WebSocket 实时推送的前端会一直显示最后一次成功采集的数据，
连接状态也仍是 connected=true —— 明明已经掉线了却看不出来。

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_ws_lifecycle.py
"""

import asyncio
import sys
import os
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.services import data_service as ds   # noqa: E402

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


# ============================================================
# 桩
# ============================================================
class DeadWS:
    """模拟已断开的 WebSocket：send_json 抛异常。"""

    def __init__(self):
        self.sent = 0

    async def send_json(self, data):
        self.sent += 1
        raise ConnectionResetError("连接已断开")


class AliveWS:
    """模拟正常 WebSocket。"""

    def __init__(self):
        self.sent = 0
        self.frames = []

    async def send_json(self, data):
        self.sent += 1
        self.frames.append(data)


def make_service():
    """造一个只含 _broadcast / subscribe 所需状态的 service 实例。

    【2026-10-22】用 object.__new__ 绕过 DataService 的**单例** __new__ ——
    DataService.__new__ 返回的是全局 cls._instance，
    所以 `ds.DataService.__new__(ds.DataService)` 每次拿到的都是**同一个对象**，
    场景之间会互相污染：
      - 场景 6 把 `_broadcast` 换成 lambda（记下广播帧），
        之后所有 make_service() 拿到的都是那个 lambda ——
        场景 8 的真实 _broadcast 根本没被调用，测不到背压；
      - 场景 8 清空订阅者集合会清掉前面场景的。

    单元测试本来就该用**互相独立**的实例，所以直接绕开单例。
    """
    svc = object.__new__(ds.DataService)
    svc._subscribers = set()
    svc._loop = None
    svc._lock = threading.Lock()
    svc._latest = {"connected": True, "value": 1}
    svc._sample_count = 0
    svc._sample_hz = 0.0
    svc._errors = 0
    svc._last_error = ""
    # 【2026-10-22】H2 修正引入的实例级在途任务计数
    svc._pending_sends = 0
    svc._pending_lock = threading.Lock()
    # 【2026-10-22 review 修正】在途额度改为**按订阅者隔离**，
    # 少了这个字典 _broadcast 会直接 AttributeError。
    svc._pending_by_sub = {}
    # 【2026-10-22 review 修正】广播轮转游标 ——
    # 不初始化的话 _broadcast 里 getattr 取默认值 0，
    # 场景 8e 的「游标在推进」断言就会误判。
    svc._rr_cursor = 0
    return svc


class LoopRunner:
    """在后台线程里持续跑一个事件循环。

    【为什么必须这样】
    run_coroutine_threadsafe 要求目标 loop **正在运行**。
    若用 loop.run_until_complete(...) 跑完就停，
    之后的广播投递会直接抛「loop 已关闭」——
    测到的就成了「loop 关闭」而不是「死连接清理」了。

    所以这里让 loop 在一个独立线程里 while True 跑着，
    模拟真实服务里 FastAPI 的事件循环一直活着。
    """

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.call_soon(self._ready.set)
        self.loop.run_forever()

    def run(self, coro):
        """在这个 loop 上跑一个协程并等它完成。"""
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout=5)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=2)
        try:
            self.loop.close()
        except Exception:
            pass


def run_broadcast(svc, frame):
    """在独立线程里跑 _broadcast（它假定自己不在事件循环里）。"""
    t = threading.Thread(target=svc._broadcast, args=(frame,), daemon=True)
    t.start()
    t.join(timeout=5)


def main() -> int:
    print("=" * 70)
    print("  WebSocket 生命周期测试（issue #8 · H2 + H3）")
    print("=" * 70)

    # --------------------------------------------------------
    print("\n--- 场景 1：死连接的订阅者必须被清理（H2）---")
    svc = make_service()

    # 【关键】事件循环必须**持续运行** ——
    # asyncio.run() 一结束 loop 就关闭了，之后的广播投递全部失败，
    # 测的就不是「死连接清理」而是「loop 已关闭」了。
    runner = LoopRunner()
    holder = {}

    async def setup():
        svc._loop = asyncio.get_running_loop()
        dead = DeadWS()
        alive = AliveWS()
        svc._subscribers.add(dead)
        svc._subscribers.add(alive)
        holder['dead'] = dead
        holder['alive'] = alive

    runner.run(setup())
    dead, alive = holder['dead'], holder['alive']
    check("初始有两个订阅者", len(svc._subscribers) == 2)

    # 广播一帧：dead 的 send_json 会抛异常
    run_broadcast(svc, {"value": 42})
    time.sleep(0.3)   # 给 add_done_callback 一点时间跑

    check("死连接订阅者已被移除", dead not in svc._subscribers,
          f"当前订阅数 {len(svc._subscribers)}")
    check("正常订阅者仍在", alive in svc._subscribers)
    check("正常订阅者确实收到帧", alive.sent >= 1, f"sent={alive.sent}")
    check("订阅者数量回到 1", len(svc._subscribers) == 1,
          f"实际 {len(svc._subscribers)}")

    # --------------------------------------------------------
    print("\n--- 场景 2：反复广播，订阅者数量必须稳定（不泄漏）---")
    svc2 = make_service()

    async def setup2():
        svc2._loop = asyncio.get_running_loop()
        for _ in range(10):
            svc2._subscribers.add(DeadWS())

    runner.run(setup2())
    check("初始 10 个死订阅者", len(svc2._subscribers) == 10)
    for i in range(5):
        run_broadcast(svc2, {"round": i})
        time.sleep(0.2)
    check("反复广播后死订阅者全部被清理", len(svc2._subscribers) == 0,
          f"实际残留 {len(svc2._subscribers)}")

    # --------------------------------------------------------
    print("\n--- 场景 3：subscribe 发送失败时不得留下无效订阅（H2）---")
    svc3 = make_service()

    async def setup3():
        svc3._loop = asyncio.get_running_loop()
        bad = DeadWS()
        try:
            await svc3.subscribe(bad)
            return bad, False
        except Exception:      # noqa: BLE001
            return bad, True

    bad, raised = runner.run(setup3())
    check("首次发送失败时 subscribe 抛错", raised)
    check("失败的连接没有被注册为订阅者", bad not in svc3._subscribers,
          f"订阅数 {len(svc3._subscribers)}")

    # --------------------------------------------------------
    print("\n--- 场景 4：subscribe 成功才注册（H2）---")
    svc4 = make_service()

    async def setup4():
        svc4._loop = asyncio.get_running_loop()
        good = AliveWS()
        await svc4.subscribe(good)
        return good

    runner.run(setup4())
    good = next(iter(svc4._subscribers))
    check("成功的订阅者已注册", good in svc4._subscribers)
    check("并且收到了首帧", good.sent == 1, f"sent={good.sent}")

    # --------------------------------------------------------
    print("\n--- 场景 5：发送超时（慢客户端）---")
    check("_SEND_TIMEOUT_S 已设置且合理",
          0 < ds.DataService._SEND_TIMEOUT_S <= 30,
          str(ds.DataService._SEND_TIMEOUT_S))
    check("_MAX_PENDING_SENDS 已设置且合理",
          0 < ds.DataService._MAX_PENDING_SENDS <= 1024,
          str(ds.DataService._MAX_PENDING_SENDS))

    # --------------------------------------------------------
    print("\n--- 场景 6：H3 离线帧必须广播出去（行为断言）---")
    # 【2026-10-22 修正】原来是**源码字符串切片**检查：
    #     err_branch = src[src.find("except ModbusError"):]
    #     err_branch = err_branch[:err_branch.find("logger.warning")]
    #     check("ModbusError 分支里有 _broadcast 调用", "_broadcast(" in err_branch)
    #
    # 这个写法有两个真实缺陷（review 指出，已实测复现）：
    #
    # ① **以 logger.warning 为截断点** —— 只要实现把日志写在这段之前
    #    （「日志在前、广播在后」是极常见写法），截断会把 _broadcast
    #    和 copy.deepcopy 整段裁掉 → 对**正确实现**误报 FAIL。
    #    实测：把 logger.warning 挪到 except 块开头，
    #    截断后只剩 41 字符，场景 6/7 双双误报。
    #
    # ② **find 返回 -1 时切片失控** —— `err_branch[:-1]` 只丢最后一个字符，
    #    切片一路延伸到函数末尾，把**后续其它 except 分支**一并纳入。
    #    于是别的分支里的 _broadcast 会让本断言**假通过** ——
    #    恰恰是 H3 想覆盖的缺陷被漏检。
    #
    # 现在改为**行为断言**：真的让 _collect_loop 跑一次，
    # 注入 ModbusError，观测 _broadcast 是否被调用、帧里 connected 是否为 False。
    # 这样无论代码怎么重排、log 放哪，判据都成立。
    svc6 = make_service()
    svc6._stop_flag = threading.Event()
    svc6._sample_count = 0
    svc6._sample_hz = 0.0
    svc6._errors = 0
    svc6._last_error = ""
    svc6._latest = {"connected": True, "value": 1, "alarms": []}
    svc6._hires_timer = False

    # 记录 _broadcast 收到的帧
    broadcasted: list[dict] = []
    svc6._broadcast = lambda frame: broadcasted.append(frame)

    # 注入 ModbusError：让 sample_once 抛错
    from backend.app.device.modbus_client import ModbusError

    def _boom():
        raise ModbusError("模拟通信失败")

    orig_sample = ds.device_client.sample_once
    ds.device_client.sample_once = _boom
    # 让循环跑一轮就停
    svc6._stop_flag.set()
    svc6._stop_flag.clear()

    def _stop_after_one():
        svc6._stop_flag.set()

    try:
        # 直接调一次采集循环体：让它进入 try 并抛 ModbusError
        # 用线程跑，避免 sleep 太久
        t = threading.Thread(target=svc6._collect_loop, daemon=True)
        # 让循环跑约 0.3 秒（够跑几轮），然后停
        timer = threading.Timer(0.3, svc6._stop_flag.set)
        timer.start()
        t.start()
        t.join(timeout=5)
        timer.cancel()
    finally:
        ds.device_client.sample_once = orig_sample

    check("ModbusError 触发了 _broadcast 调用（离线帧推给前端）",
          len(broadcasted) > 0, f"广播 {len(broadcasted)} 次")
    if broadcasted:
        off = broadcasted[-1]
        check("离线帧的 connected=False",
              off.get("connected") is False, str(off.get("connected")))
        check("离线帧带上了错误信息",
              bool(off.get("error")), str(off.get("error"))[:40])
        check("离线帧带上了诊断结果",
              "alarm_worst" in off, str(list(off.keys())[:8]))
    else:
        check("离线帧的 connected=False", False, "没收到广播帧")
        check("离线帧带上了错误信息", False, "没收到广播帧")
        check("离线帧带上了诊断结果", False, "没收到广播帧")

    # --------------------------------------------------------
    print("\n--- 场景 7：H3 离线帧用 deepcopy，不污染共享对象 ---")
    # 【2026-10-22 修正】原来是源码里查 "copy.deepcopy" 字符串 ——
    # 同样受切片截断影响，且查不到「到底有没有真的拷贝」。
    # 改成行为断言：_latest 里的嵌套对象在广播后**不能被改**。
    # 离线帧会写 frame["alarms"] 等字段，如果没 deepcopy，
    # 就会直接改到 _latest 的同一个对象上。
    svc7 = make_service()
    svc7._stop_flag = threading.Event()
    svc7._errors = 0
    svc7._last_error = ""
    svc7._hires_timer = False
    shared_alarms = [{"level": "WARN"}]
    # 探针放在 **sensors** 上，而不是 alarms ——
    # 离线帧会**有意**用 diag["alarms"] 覆盖 alarms（带诊断结果），那是设计意图；
    # 而 sensors 是原样搬运的，正好用来检验「拷贝是不是真的拷贝了」。
    shared_sensors = {"temp_1": 36.5, "nested": {"deep": 1}}
    svc7._latest = {"connected": True, "value": 1, "alarms": shared_alarms,
                    "sensors": shared_sensors}
    original_latest = svc7._latest          # 保留引用，用来比对
    broadcasted7: list[dict] = []
    svc7._broadcast = lambda frame: broadcasted7.append(frame)

    def _boom7():
        raise ModbusError("模拟通信失败")

    orig_sample7 = ds.device_client.sample_once
    ds.device_client.sample_once = _boom7
    try:
        t7 = threading.Thread(target=svc7._collect_loop, daemon=True)
        timer7 = threading.Timer(0.3, svc7._stop_flag.set)
        timer7.start()
        t7.start()
        t7.join(timeout=5)
        timer7.cancel()
    finally:
        ds.device_client.sample_once = orig_sample7

    # 判据：广播帧的 sensors 必须是**独立副本**，不是原对象。
    #   有 deepcopy → frame 是新 dict，sensors 也是新 dict → 不同对象 ✅
    #   无 deepcopy → frame 就是 _latest 本身 → 同一对象 ❌
    _b7 = bool(broadcasted7)
    check("广播的离线帧与 _latest 不共享嵌套对象（用了 deepcopy）",
          _b7 and broadcasted7[-1].get("sensors") is not shared_sensors,
          "" if _b7 else "没收到广播帧")
    # 更深一层：两层嵌套也要独立
    check("嵌套两层的对象也是独立副本",
          _b7 and broadcasted7[-1].get("sensors", {}).get("nested")
          is not shared_sensors["nested"],
          "" if _b7 else "没收到广播帧")

    # --------------------------------------------------------
    print("\n--- 场景 8：H2 背压按真实在途任务数（H2 修正）---")
    # 【2026-10-22】review 指出：原实现的 `pending` 是
    # **每次广播从 0 重新计数**的循环下标，
    # 统计的是「本次广播里第几个订阅者」，
    # 而不是注释宣称的「在途未完成发送任务数」：
    #
    #   - 订阅者 > 64 时，第 65 个及以后**每次广播**都被无条件下线，
    #     与它们是否健康无关；
    #   - 单个慢客户端堆积几百个 future，只要订阅者总数 ≤64 就永不触发限流。
    #
    # 现在改成实例级 `_pending_sends`（投递 +1、任务完成 -1），
    # 超限时**跳过本帧**而不是下线订阅者。

    # ---- 8a：订阅者超过上限时，不应无条件下线健康的订阅者 ----
    svc8 = make_service()
    limit = ds.DataService._MAX_PENDING_SENDS
    n_subs = limit + 10          # 故意超过上限
    subs8 = [AliveWS() for _ in range(n_subs)]
    for w in subs8:
        svc8._subscribers.add(w)
    # 用现成的 runner.loop —— 它是真正在跑的 loop。
    # 【踩坑】自己 asyncio.new_event_loop() 另建一个不行：
    # LoopRunner._run 里有 asyncio.set_event_loop(self.loop)，
    # 另建的 loop 在当前线程上下文里是「外来」的，
    # 投递出去的协程跑不起来 → 在途数恒为 0，测不到背压。
    loop8 = runner.loop
    svc8._loop = loop8
    # 让每个订阅者的 send_json 都不返回 → 任务全部堵着
    class StuckWS(AliveWS):
        async def send_json(self, data):
            self.sent += 1
            await asyncio.sleep(30)      # 永远不完成
    subs8 = [StuckWS() for _ in range(n_subs)]
    svc8._subscribers.clear()
    for w in subs8:
        svc8._subscribers.add(w)

    run_broadcast(svc8, {"connected": True, "n": 1})
    time.sleep(0.3)
    alive8 = sum(1 for w in subs8 if w in svc8._subscribers)
    check(f"订阅者超过上限时，不无条件下线健康订阅者（{alive8}/{n_subs} 仍在）",
          alive8 == n_subs, f"只剩 {alive8} 个")
    # 【2026-10-22 review 修正 —— 队头阻塞】
    # 原来这里断言的是「总在途 ≤ _MAX_PENDING_SENDS」，
    # 也就是**共享桶**语义。共享桶已移除（它就是队头阻塞的根因），
    # 内存护栏改由「订阅者总数 × per_sub」承担。
    worst8 = max(svc8._pending_by_sub.values(), default=0)
    check(f"每个订阅者的在途数不超过自己的额度（最坏 {worst8} ≤ "
          f"{svc8._MAX_PENDING_PER_SUB}）",
          worst8 <= svc8._MAX_PENDING_PER_SUB, str(worst8))
    check(f"总在途数有界（{svc8._pending_sends} ≤ {n_subs} × "
          f"{svc8._MAX_PENDING_PER_SUB}）",
          svc8._pending_sends <= n_subs * svc8._MAX_PENDING_PER_SUB,
          str(svc8._pending_sends))

    # ---- 8b：任务完成后在途计数要降下来 ----
    # 用一个**很快就完成**的订阅者来验证递减：
    # 投递 3 个立即返回的发送，等它们跑完后在途数应回到 0。
    svc8b = make_service()
    svc8b._loop = runner.loop
    quick = [AliveWS() for _ in range(3)]
    for w in quick:
        svc8b._subscribers.add(w)
    run_broadcast(svc8b, {"connected": True, "n": 2})
    time.sleep(0.5)
    check("发送任务完成后在途计数归零（不会永久虚高）",
          svc8b._pending_sends == 0, str(svc8b._pending_sends))
    check("快速订阅者都收到了帧",
          all(w.sent == 1 for w in quick), str([w.sent for w in quick]))

    # ---- 8c：单个慢客户端堆积时，背压要真的触发 ----
    # 订阅者只有 1 个（远小于上限），但它的发送一直堵着 →
    # 反复广播后，它自己的在途数应该累积到额度并开始限流。
    # 【2026-10-22 review 修正 —— 队头阻塞】
    # 原来这里调的是共享桶 _MAX_PENDING_SENDS，断言也全是桶语义。
    # 桶已移除，改为该订阅者自己的额度 _MAX_PENDING_PER_SUB。
    svc8c = make_service()
    svc8c._MAX_PENDING_PER_SUB = 3      # 把该订阅者自己的额度调小，便于观察
    class VerySlowWS(AliveWS):
        async def send_json(self, data):
            self.sent += 1
            await asyncio.sleep(30)
    slow8 = VerySlowWS()
    svc8c._subscribers.add(slow8)
    svc8c._loop = runner.loop     # 同上：必须用真正在跑的 loop
    for i in range(10):
        run_broadcast(svc8c, {"connected": True, "n": i})
        time.sleep(0.02)
    time.sleep(0.2)
    check(f"单个慢客户端堆积时背压会触发（在途 {slow8.sent}）",
          slow8.sent >= svc8c._MAX_PENDING_PER_SUB,
          f"在途 {slow8.sent}，额度 {svc8c._MAX_PENDING_PER_SUB}")
    check("背压不误伤订阅者（慢客户端仍保留）",
          slow8 in svc8c._subscribers)
    check("背压生效后不再无限增长（在途数有上限）",
          slow8.sent <= svc8c._MAX_PENDING_PER_SUB,
          str(slow8.sent))
    time.sleep(0.2)

    # ---- 8d：背压跳过时，skipped 计数必须反映**真实**跳过数 ----
    # 【2026-10-22 review 修正】
    # 原来超限时用的是 `break`：
    #     skipped += 1
    #     break
    # 于是 skipped **恒为 1** —— 哪怕实际有 60 个订阅者没收到帧，
    # 日志也只说「跳过 1 个订阅者」。运营看日志会以为只有 1 个客户端受影响。
    #
    # 这里让在途数直接顶到上限，然后广播一次，
    # 检查 skipped 是否等于「订阅者总数」。
    svc8d = make_service()
    svc8d._loop = runner.loop
    n8d = 10
    subs8d = [StuckWS() for _ in range(n8d)]
    for w in subs8d:
        svc8d._subscribers.add(w)
    # 人为把每个订阅者自己的在途额度顶满 → 本帧一个都发不出去
    # 【2026-10-22 review 修正 —— 队头阻塞】
    # 原来这里顶的是共享桶 self._pending_sends。共享桶已移除，
    # 现在只有按订阅者隔离的额度能触发限流。
    for w in subs8d:
        svc8d._pending_by_sub[id(w)] = svc8d._MAX_PENDING_PER_SUB
        svc8d._pending_sends += svc8d._MAX_PENDING_PER_SUB
    svc8d._rr_cursor = 0
    # 直接调 _broadcast 拿返回值不方便（它不返回 skipped），
    # 所以用日志捕获：把 logger.warning 挂个钩子。
    import logging as _logging
    captured = []
    orig_warn = ds.logger.warning

    def _spy(msg, *a, **kw):
        captured.append(msg % a if a else msg)
        return orig_warn(msg, *a, **kw)
    ds.logger.warning = _spy
    try:
        run_broadcast(svc8d, {"connected": True, "n": 9})
    finally:
        ds.logger.warning = orig_warn
    log_text = " ".join(captured)
    check(f"skipped 计数反映真实跳过数（应为 {n8d}，不是恒 1）",
          f"跳过 {n8d} 个订阅者" in log_text,
          log_text[-90:] or "（没有捕获到限流日志）")
    check("限流日志如实报告跳过数（不再是恒定的 1）",
          "跳过 1 个订阅者" not in log_text,
          log_text[-90:] or "（没有捕获到限流日志）")

    # ---- 8e：尾部队列不能被长期饿死（轮转生效）----
    # 【2026-10-22 review 修正】
    # `_subscribers` 是 set，`list(set)` 顺序稳定 →
    # 每次广播都是靠前的那批先发、靠后的永远发不到。
    # 前 64 个畅通无阻，第 65 个之后**永远收不到帧**。
    #
    # 关键设计：订阅者要**慢但会完成**（sleep 后正常返回）。
    #   - 慢：在途额度不会立刻归零，每帧只发得下一部分 → 制造「发不完」；
    #   - 会完成：不然额度永久顶死，所有人永远发不到，测不出轮转。
    # 真实场景里慢客户端会被 _SEND_TIMEOUT_S 超时摘掉，
    # 所以「永远堵死」不是生产行为，用它测轮转会误判。
    #
    # 【2026-10-22 review 修正 —— 队头阻塞】
    # 原来用共享桶 _MAX_PENDING_SENDS=3 制造「每帧最多发 3 个」。
    # 共享桶已移除，改用 per_sub=1 —— 同样能让额度「发不完」，
    # 但不再牵连其他订阅者。
    svc8e = make_service()
    svc8e._loop = runner.loop
    svc8e._MAX_PENDING_PER_SUB = 1      # 每个订阅者同时只允许 1 帧在途
    n8e = 6

    class SlowFinishingWS(AliveWS):
        """慢但会完成：发一帧要 0.1 秒。"""

        async def send_json(self, data):
            self.sent += 1
            await asyncio.sleep(0.1)

    subs8e = [SlowFinishingWS() for _ in range(n8e)]
    for w in subs8e:
        svc8e._subscribers.add(w)
    # 广播足够多帧，让轮转转完一整圈
    for i in range(4):
        run_broadcast(svc8e, {"connected": True, "n": i})
        time.sleep(0.25)
    time.sleep(0.3)
    never = [w for w in subs8e if w.sent == 0]
    check(f"背压下尾部队列没有被饿死（{n8e - len(never)}/{n8e} 收到过帧）",
          not never,
          f"{len(never)} 个从未收到帧")
    check("轮转后靠后的订阅者也收到了帧（不是只有靠前的）",
          all(w.sent >= 1 for w in subs8e),
          str([w.sent for w in subs8e]))
    check("轮转不会让同一个订阅者独占帧（发送次数分布均衡）",
          max(w.sent for w in subs8e) - min(w.sent for w in subs8e) <= 1,
          str([w.sent for w in subs8e]))

    # ---- 8f：轮转不能牺牲「在途额度有上限」这个硬约束 ----
    # 轮转只是换了个发帧顺序，不能导致任何订阅者的在途数失控。
    svc8f = make_service()
    svc8f._loop = runner.loop
    svc8f._MAX_PENDING_PER_SUB = 1
    subs8f = [StuckWS() for _ in range(10)]
    for w in subs8f:
        svc8f._subscribers.add(w)
    for i in range(5):
        run_broadcast(svc8f, {"connected": True, "n": i})
        time.sleep(0.05)
    time.sleep(0.2)
    worst8f = max(svc8f._pending_by_sub.values(), default=0)
    check(f"轮转后每个订阅者的在途数仍受额度约束（最坏 {worst8f} ≤ "
          f"{svc8f._MAX_PENDING_PER_SUB}）",
          worst8f <= svc8f._MAX_PENDING_PER_SUB,
          str(worst8f))
    check("轮转不误伤订阅者（全部保留）",
          all(w in svc8f._subscribers for w in subs8f),
          f"剩余 {len(svc8f._subscribers)}/{len(subs8f)}")
    time.sleep(0.2)

    # ---- 8g：慢客户端不得连累健康客户端（队头阻塞守护）----
    # 【2026-10-22 review 修正 —— 跨订阅者队头阻塞】
    #
    # 原实现用的是**全局共享桶** self._pending_sends：
    #   投递前 +1，_send_with_timeout 结束（成功/异常/5s 超时）才 -1。
    # _collect_loop 是 10Hz ⇒ 一个卡住的客户端在 5 秒超时前
    # 可以独自累计约 50 个在途名额。
    # 于是「2 个慢客户端」就能把 64 个名额占满约 5 秒，
    # 期间**包括完全健康、毫秒级返回的前端在内**的所有订阅者
    # 都被 `continue` 跳过 —— 前端整页实时数据冻结数秒。
    #
    # 故障注入实测（60 帧 ≈ 6 秒稳态）：
    #   健康客户端只收到 12/60 帧，丢失 80%。
    #
    # 现在额度按订阅者隔离（_MAX_PENDING_PER_SUB），
    # 单个订阅者超限只跳过它自己；
    # 并且**不再有共享桶闸门**（否则只是把队头阻塞推迟，不是消除）。
    #
    # 【重要】这里必须用**稳态持续广播**而不是一次性几帧：
    # 轮转机制会让健康订阅者偶尔排到前面，帧数少时可能侥幸全收到，
    # 造成假绿（第一轮注入就是这么漏掉的）。
    svc8g = make_service()
    svc8g._loop = runner.loop
    svc8g._MAX_PENDING_PER_SUB = 2      # 每个订阅者自己的额度
    n_slow = 2
    slow8g = [StuckWS() for _ in range(n_slow)]
    fast8g = AliveWS()
    for w in slow8g:
        svc8g._subscribers.add(w)
    svc8g._subscribers.add(fast8g)

    frames8g = 60                      # 6 秒 @10Hz，贴近真实稳态
    for i in range(frames8g):
        run_broadcast(svc8g, {"connected": True, "n": i})
        time.sleep(0.02)
    time.sleep(0.3)

    rate8g = fast8g.sent / frames8g
    check(f"慢客户端不得连累健康客户端（健康端收到 {fast8g.sent}/{frames8g} 帧，"
          f"{rate8g:.0%}）",
          rate8g >= 0.95,
          f"健康客户端只收到 {fast8g.sent}/{frames8g} 帧，丢失 "
          f"{frames8g - fast8g.sent} 帧 —— 跨订阅者队头阻塞")
    check("慢客户端各自被自己的额度拦住（未挤占他人）",
          all(w.sent <= svc8g._MAX_PENDING_PER_SUB + 1 for w in slow8g),
          str([w.sent for w in slow8g]))
    check("健康客户端没有被误下线",
          fast8g in svc8g._subscribers)
    check("健康客户端在途额度已归零（未虚高）",
          svc8g._pending_by_sub.get(id(fast8g), 0) == 0,
          str(svc8g._pending_by_sub))
    check("_pending_by_sub 无泄漏（健康订阅者条目已清理）",
          id(fast8g) not in svc8g._pending_by_sub,
          str(list(svc8g._pending_by_sub.keys())))
    time.sleep(0.2)

    # ---- 8h：订阅者上限是内存护栏的真正落点 ----
    # 广播闸门不再有共享桶，总在途的上界只能靠
    # 「订阅者数 × per_sub」来保证 ⇒ 必须真的拒绝超额订阅，
    # 否则护栏就空转了。
    svc8h = make_service()
    svc8h._loop = runner.loop
    svc8h._MAX_SUBSCRIBERS = 4
    for i in range(svc8h._MAX_SUBSCRIBERS):
        svc8h._subscribers.add(AliveWS())
    rejected = False
    try:
        runner.run(svc8h.subscribe(AliveWS()))
    except RuntimeError as e:
        rejected = "上限" in str(e)
    check("订阅者满员时拒绝新订阅（内存护栏）",
          rejected and len(svc8h._subscribers) == svc8h._MAX_SUBSCRIBERS,
          f"订阅数 {len(svc8h._subscribers)}，上限 {svc8h._MAX_SUBSCRIBERS}")

    # 满员拒绝不能误伤已有订阅者
    check("拒绝对已有订阅者无影响",
          len(svc8h._subscribers) == svc8h._MAX_SUBSCRIBERS,
          str(len(svc8h._subscribers)))

    # 下线一个之后应能重新订阅（护栏不是永久封死）
    victim = next(iter(svc8h._subscribers))
    svc8h.unsubscribe(victim)
    ok_again = False
    try:
        runner.run(svc8h.subscribe(AliveWS()))
        ok_again = len(svc8h._subscribers) == svc8h._MAX_SUBSCRIBERS
    except RuntimeError:
        ok_again = False
    check("下线一个后可重新订阅（护栏可回收）", ok_again,
          str(len(svc8h._subscribers)))

    # --------------------------------------------------------
    runner.close()

    print("\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
