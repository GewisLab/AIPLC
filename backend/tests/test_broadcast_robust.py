"""
WebSocket 广播健壮性测试

【为什么要有这个文件】
2026-10-22 的代码审计发现 _broadcast 有两个隐蔽问题：

**问题 1：死订阅者永不回收（内存泄漏）**

    asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)

这一句的**同步**部分只负责把协程排进 loop 的队列，
立刻返回 concurrent.futures.Future 就结束了。
真正的网络错误（客户端已断开、TCP 写失败）发生在**协程内部**，
异常被封装在返回的 Future 里——
而那个 Future 被直接丢弃、从未 .result()，
所以 except 分支几乎永远抓不到，dead 列表恒为空。

后果：客户端异常断开（关标签页、网络抖动、笔记本休眠）时，
该 WebSocket 对象永久滞留在 _subscribers 里；
采集线程每帧（10Hz）仍向它 send_json，
每次都创建一个注定失败的协程 + Future
→ 永久性的内存泄漏 + 无效 CPU 开销。

**问题 2：事件循环被阻塞时帧无界堆积**

采集线程以固定 10Hz 投递，从不检查队列深度。
只要 loop 被阻塞超过 1 秒，队列就以 10Hz × 订阅者数 堆积；
阻塞结束后这些帧会**连续全部发送**，
前端看到的是「曲线突然疯狂刷新 8 秒的数据」而不是平滑的 10Hz。

**修法**
1. 保存 Future + done_callback 检查异常 → 标记到 _dead_subscribers，
   由采集线程在下一轮统一清理（回调在 loop 线程，不能直接改集合）
2. 单槽邮箱：每个订阅者最多「一帧在途 + 一帧待发」，
   新帧覆盖待发帧而不是排队。
   对实时监控这是语义正确的——中间帧本来就没有价值。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_broadcast_robust.py
"""

import asyncio
import os
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.app.services.data_service import DataService

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


# ============================================================
# 测试替身
# ============================================================
class DeadWS:
    """模拟已断开的客户端：send_json 一定抛异常。"""

    def __init__(self):
        self.attempts = 0

    async def send_json(self, data):
        self.attempts += 1
        raise ConnectionError("client gone")


class AliveWS:
    """正常客户端。"""

    def __init__(self, delay=0.0):
        self.received = []
        self.delay = delay

    async def send_json(self, data):
        if self.delay:
            await asyncio.sleep(self.delay)
        self.received.append(data)


class FlakyWS:
    """前 N 次成功，之后失败——模拟「连上后又掉线」。"""

    def __init__(self, fail_after=2):
        self.count = 0
        self.fail_after = fail_after
        self.received = []

    async def send_json(self, data):
        self.count += 1
        if self.count > self.fail_after:
            raise ConnectionError("dropped mid-stream")
        self.received.append(data)


def make_service(loop):
    """构造一个只保留 _broadcast 所需部分的 DataService。"""
    svc = DataService.__new__(DataService)
    svc._subscribers = set()
    svc._dead_subscribers = set()
    svc._pending_push = {}
    svc._lock = threading.Lock()
    svc._latest = {}
    svc._warned_no_loop = False
    svc._loop = loop
    return svc


def start_loop():
    """在后台线程里跑一个真实的事件循环。"""
    loop = asyncio.new_event_loop()

    def run():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    th = threading.Thread(target=run, daemon=True)
    th.start()
    time.sleep(0.3)
    return loop


def main() -> int:
    print("=" * 66)
    print("WebSocket 广播健壮性 · 死订阅者回收 + 单槽邮箱")
    print("=" * 66)

    loop = start_loop()
    try:
        # --------------------------------------------------------
        print("\n--- 一、死订阅者必须被回收（内存泄漏回归锁）---")

        svc = make_service(loop)
        dead1, dead2 = DeadWS(), DeadWS()
        alive = AliveWS()
        svc._subscribers.update({dead1, dead2, alive})

        check("初始订阅数为 3", len(svc._subscribers) == 3)

        for i in range(3):
            svc._broadcast({"i": i})
            time.sleep(0.15)
        time.sleep(0.3)

        # 死对象应已被标记待清理并移除
        check("死订阅者已被移除，订阅数降到 1",
              len(svc._subscribers) == 1,
              f"实际 {len(svc._subscribers)}")
        check("存活订阅者仍在", alive in svc._subscribers)
        check("存活 ws 收到了全部 3 帧",
              len(alive.received) == 3,
              f"实际 {len(alive.received)} 帧")
        check("死 ws 只被尝试了极少次数（不再每帧都试）",
              dead1.attempts <= 2,
              f"尝试 {dead1.attempts} 次（修复前是每帧一次，无限增长）")
        check("单槽邮箱无残留",
              len(svc._pending_push) == 0,
              f"残留 {len(svc._pending_push)}")

        # --------------------------------------------------------
        print("\n--- 二、正常断开（unsubscribe）也要清干净 ---")

        svc2 = make_service(loop)
        ws = AliveWS()
        svc2._subscribers.add(ws)
        svc2._pending_push[ws] = {"stale": True}
        svc2.unsubscribe(ws)
        check("unsubscribe 后订阅者被移除", ws not in svc2._subscribers)
        check("unsubscribe 清掉单槽邮箱的待发帧",
              ws not in svc2._pending_push,
              "否则 ws 对象会被 _pending_push 继续持有，内存一样漏")

        # --------------------------------------------------------
        print("\n--- 三、连上后又掉线（中途失败）也要被回收 ---")

        svc3 = make_service(loop)
        flaky = FlakyWS(fail_after=2)
        svc3._subscribers.add(flaky)

        for i in range(6):
            svc3._broadcast({"i": i})
            time.sleep(0.12)
        time.sleep(0.3)

        check("中途掉线的订阅者最终被回收",
              len(svc3._subscribers) == 0,
              f"实际 {len(svc3._subscribers)}")
        check("掉线前成功收到了 2 帧",
              len(flaky.received) == 2,
              f"实际 {len(flaky.received)} 帧")

        # --------------------------------------------------------
        print("\n--- 四、单槽邮箱：loop 阻塞时帧不堆积 ---")
        #
        # 模拟事件循环被阻塞：让 send_json 睡 0.5 秒，
        # 采集线程继续以 10Hz 投递 20 帧。
        # 修复前：20 帧全部排进 loop 队列，阻塞结束后集中爆发。
        # 修复后：最多「1 帧在途 + 1 帧待发」，其余被覆盖丢弃。

        svc4 = make_service(loop)
        slow = AliveWS(delay=0.5)
        svc4._subscribers.add(slow)

        t0 = time.perf_counter()
        for i in range(20):
            svc4._broadcast({"i": i})
            time.sleep(0.02)      # 20 帧 × 50Hz 投递
        dispatch_ms = (time.perf_counter() - t0) * 1000
        time.sleep(1.2)           # 等 loop 把在途的帧发完

        check("阻塞期间未堆积（在途+待发最多 2 帧）",
              len(svc4._pending_push) <= 1,
              f"待发槽 {len(svc4._pending_push)} 个")
        check("慢客户端收到的帧数远少于投递数（中间帧被覆盖）",
              len(slow.received) < 10,
              f"投递 20 帧，实收 {len(slow.received)} 帧")
        check("慢客户端至少收到了首帧（不是全丢）",
              len(slow.received) >= 1,
              f"实收 {len(slow.received)} 帧")
        print(f"    投递耗时 {dispatch_ms:.0f}ms，实收 {len(slow.received)} 帧")

        # --------------------------------------------------------
        print("\n--- 五、单槽邮箱不卡死正常订阅者 ---")
        # 关键：_send_one 的 finally 必须清掉在途标志，
        # 否则订阅者会永远处于「有帧在途」状态，新帧只覆盖待发槽而发不出去。

        svc5 = make_service(loop)
        normal = AliveWS()
        svc5._subscribers.add(normal)
        for i in range(5):
            svc5._broadcast({"i": i})
            time.sleep(0.1)
        time.sleep(0.3)
        check("正常订阅者能持续收到每一帧",
              len(normal.received) == 5,
              f"实收 {len(normal.received)}/5 帧")

    finally:
        loop.call_soon_threadsafe(loop.stop)
        time.sleep(0.2)

    # ============================================================
    print()
    print("=" * 66)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("全部通过" if passed == total else "存在失败项")
    print("=" * 66)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
