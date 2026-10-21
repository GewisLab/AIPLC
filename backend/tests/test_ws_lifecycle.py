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
    """造一个只含 _broadcast / subscribe 所需状态的 service 实例。"""
    svc = ds.DataService.__new__(ds.DataService)
    svc._subscribers = set()
    svc._loop = None
    svc._lock = threading.Lock()
    svc._latest = {"connected": True, "value": 1}
    svc._sample_count = 0
    svc._sample_hz = 0.0
    svc._errors = 0
    svc._last_error = ""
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
    print("\n--- 场景 6：H3 离线帧必须广播出去 ---")
    # 直接检查代码路径：ModbusError 分支是否调用了 _broadcast
    import inspect
    src = inspect.getsource(ds.DataService._collect_loop)
    err_branch = src[src.find("except ModbusError"):]
    # 截到下一个 except / 块结束
    err_branch = err_branch[:err_branch.find("logger.warning")]
    check("ModbusError 分支里有 _broadcast 调用",
          "_broadcast(" in err_branch)
    check("离线帧设置了 connected=False",
          '"connected"] = False' in err_branch or "'connected'] = False" in err_branch)

    # --------------------------------------------------------
    print("\n--- 场景 7：H3 离线帧用 deepcopy，不污染共享对象 ---")
    check("离线帧用了 copy.deepcopy", "copy.deepcopy" in err_branch)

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
