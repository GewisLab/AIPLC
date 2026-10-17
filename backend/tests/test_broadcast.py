"""
实时推送（WebSocket）链路测试 —— Step47

【为什么需要这个测试】
修复前 `_broadcast()` 里调 `asyncio.get_running_loop()`，
而采集线程是普通线程，必定抛 RuntimeError，
异常被静默吞掉→ **实时推送从来没发生过**。

这个 bug 藏得深，是因为：
  - 页面上的温压流曲线**是动的**（走了另一条轮询路径）
  - 关节位置却**不动**（只靠 WebSocket 推）
  - 现场表现是「部分数字要手动点更新」，很容易误判成前端问题

所以必须有测试锁住「订阅者能持续收到帧」这个行为，
否则改回去也没人发现。

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_broadcast.py
"""

import asyncio
import sys
import os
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
# 桩对象：让采集循环跑起来但不依赖真实设备
# ============================================================
class StubDiagnostics:
    """假诊断器。"""

    @staticmethod
    def set_stop_hook(fn) -> None:
        pass

    @staticmethod
    def on_sample(frame: dict, connected: bool) -> dict:
        return {"worst": "NORMAL", "alarms": [], "diagnosis_ms": 0.01}


class StubStorage:
    """假存储。"""

    @staticmethod
    def start() -> None:
        pass

    @staticmethod
    def stop() -> None:
        pass

    @staticmethod
    def save(frame: dict) -> None:
        pass


class StubClient:
    """假设备客户端。"""

    _t0 = time.perf_counter()

    @staticmethod
    def sample_once() -> dict:
        t = time.perf_counter() - StubClient._t0
        return {
            "sensors": {"temp_1": 25.0, "voltage_1": 220.0,
                        "current_1": 3.0, "raw_registers": []},
            "material_arrived": False,
            "elapsed_ms": 0.3,
            "timestamp": time.time(),
        }

    @staticmethod
    def read_joints() -> dict:
        """模拟机械臂缓慢转动，让速度解算有数据。"""
        t = time.perf_counter() - StubClient._t0
        k = int(t / ds.JOINT_SAMPLE_INTERVAL)
        angles = [10.0 * k] * 6
        return {f"joint_a{i+1}": angles[i] for i in range(6)} | {"joints": angles}


class FakeWS:
    """假 WebSocket 客户端，记录收到的帧。"""

    def __init__(self) -> None:
        self.received: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.received.append(data)


def install_stubs() -> None:
    ds.diagnostics = StubDiagnostics()
    ds.storage = StubStorage()
    ds.device_client = StubClient()


async def run_tests() -> None:
    install_stubs()
    svc = ds.DataService()

    print("【一】主事件循环捕获")
    print("-" * 60)
    svc.start()
    await asyncio.sleep(0.3)
    check("start() 捕获到主事件循环",
          svc._loop is not None,
          f"loop={type(svc._loop).__name__}")
    check("事件循环未关闭", not svc._loop.is_closed())
    await asyncio.sleep(0.2)

    print()
    print("【二】订阅后能持续收到帧（核心回归点）")
    print("-" * 60)
    ws = FakeWS()
    await svc.subscribe(ws)
    # subscribe() 会立刻推一帧最新数据
    check("subscribe() 立即推一帧最新数据", len(ws.received) >= 1,
          f"收到 {len(ws.received)} 帧")
    await asyncio.sleep(1.5)      # 1.5s 应收到 ~15 帧（10Hz）
    check("订阅后 1.5 秒收到多帧（推送生效）",
          len(ws.received) >= 5,
          f"收到 {len(ws.received)} 帧")
    check("推送频率接近 10Hz",
          len(ws.received) / 1.5 >= 8,
          f"实测 {len(ws.received) / 1.5:.1f} Hz")

    print()
    print("【三】多订阅者同时接收")
    print("-" * 60)
    ws2 = FakeWS()
    await svc.subscribe(ws2)
    n1, n2 = len(ws.received), len(ws2.received)
    await asyncio.sleep(1.0)
    check("第二个订阅者也能收到帧",
          len(ws2.received) >= 5,
          f"收到 {len(ws2.received)} 帧")
    check("两个订阅者帧数接近（无偏袒）",
          abs((len(ws.received) - n1) - (len(ws2.received) - n2)) <= 3,
          f"订阅者1 +{len(ws.received) - n1} 帧，"
          f"订阅者2 +{len(ws2.received) - n2} 帧")

    print()
    print("【四】取消订阅后停止接收")
    print("-" * 60)
    svc.unsubscribe(ws2)
    before = len(ws2.received)
    await asyncio.sleep(0.6)
    check("取消订阅后不再收到帧",
          len(ws2.received) == before,
          f"取消前 {before} 帧，取消后 {len(ws2.received)} 帧")
    check("另一个订阅者不受影响",
          len(ws.received) > before,
          f"订阅者1 仍有 {len(ws.received)} 帧")

    print()
    print("【五】帧内容含关节与运动字段")
    print("-" * 60)
    if ws.received:
        last = ws.received[-1]
        check("帧含 joints 字段（关节位置）",
              last.get("joints") is not None,
              f"joints={'有' if last.get('joints') else 'None'}")
        check("帧含 motion 字段（速度加速度）",
              last.get("motion") is not None,
              f"motion={'有' if last.get('motion') else 'None'}")
        if last.get("motion"):
            m = last["motion"]
            check("motion 含分关节速度数组",
                  m.get("speeds") is not None,
                  f"speeds={m.get('speeds')}")
        check("帧含 sample_hz（实测频率）",
              "sample_hz" in last,
              f"sample_hz={last.get('sample_hz')}")

    print()
    print("【六】停止采集后线程退出")
    print("-" * 60)
    svc.stop()
    await asyncio.sleep(0.4)
    check("采集线程已退出", not svc._thread_alive)


def main() -> int:
    print("=" * 66)
    print("  实时推送（WebSocket）链路测试 —— Step47")
    print("=" * 66)
    print()
    asyncio.run(run_tests())

    print()
    print("=" * 66)
    passed = sum(1 for _, c in results if c)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 66)
    if passed < total:
        print("未通过项：")
        for n, c in results:
            if not c:
                print(f"  - {n}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())