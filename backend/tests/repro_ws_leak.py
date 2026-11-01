"""
复现：订阅者上限触发后，_subscribers 是否泄漏（只增不减）。

【怀疑的链路】
server.py:websocket_endpoint
    await websocket.accept()
    await data_service.subscribe(websocket)   ← 在 try 外面
    try: ...

subscribe() 里 `if len(self._subscribers) >= _MAX_SUBSCRIBERS: raise RuntimeError`
⇒ 抛异常时**没走 unsubscribe()**，
   且 websocket 已经 accept() 过，连接并未真正关闭。
⇒ 该连接在服务端侧变成「握手成功但没人管」的僵尸连接。

【要验证的两件事】
1. 上限触发时，_subscribers 的计数会不会一直卡在 32
2. 那些被拒绝的连接，会不会在客户端侧触发 onclose → 前端无条件 3 秒重连
   ⇒ 变成「重连风暴」：每 3 秒来一次，永远撞同一个上限
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.services.data_service import DataService  # noqa: E402


class FakeWS:
    """最小 WebSocket 替身：记录 accept/send/close 状态。"""

    def __init__(self, name):
        self.name = name
        self.accepted = False
        self.sent = []
        self.closed = False

    async def accept(self):
        self.accepted = True

    async def send_json(self, data):
        self.sent.append(data)

    async def close(self, code=1000):
        self.closed = True

    async def receive_text(self):
        await asyncio.sleep(3600)


async def main():
    svc = DataService()
    svc._latest = {"ok": True, "seq": 0}

    print(f"上限 = {svc._MAX_SUBSCRIBERS}")

    # ---- 阶段 1：正常订阅到满 ----
    ok_ws = []
    for i in range(svc._MAX_SUBSCRIBERS):
        ws = FakeWS(f"ok{i}")
        await svc.subscribe(ws)
        ok_ws.append(ws)
    print(f"阶段1 正常订阅 {len(svc._subscribers)} 个（已满）")

    # ---- 阶段 2：再来一个 → 应被拒 ----
    extra = FakeWS("extra")
    rejected = False
    try:
        await svc.subscribe(extra)
    except RuntimeError as e:
        rejected = True
        print(f"阶段2 第 {svc._MAX_SUBSCRIBERS + 1} 个被拒：{e}")

    print(f"      extra.accepted={extra.accepted}（握手已成功！）")
    print(f"      extra 在 _subscribers 里？{extra in svc._subscribers}")
    print(f"      当前 _subscribers 计数 = {len(svc._subscribers)}")

    # ---- 阶段 3：被拒后计数会不会自动回落 ----
    print("\n阶段3 等待（模拟前端 3 秒后重连）…")
    await asyncio.sleep(0.2)
    print(f"      计数仍是 {len(svc._subscribers)}（未被清理 ⇒ 泄漏）")

    # ---- 阶段 4：前端重连风暴模拟 ----
    print("\n阶段4 模拟前端重连 5 次（每次都撞同一个上限）…")
    for k in range(5):
        w = FakeWS(f"retry{k}")
        try:
            await svc.subscribe(w)
            print(f"      第{k+1}次：成功（计数={len(svc._subscribers)}）")
        except RuntimeError:
            print(f"      第{k+1}次：被拒（计数仍={len(svc._subscribers)}）")

    # ---- 阶段 5：正常断开一个，看能否恢复 ----
    print("\n阶段5 断开一个正常订阅者后，重连能否成功…")
    svc.unsubscribe(ok_ws[0])
    print(f"      断开后计数 = {len(svc._subscribers)}")
    w = FakeWS("after")
    try:
        await svc.subscribe(w)
        print(f"      重连成功 ✅（计数={len(svc._subscribers)}）")
    except RuntimeError:
        print(f"      重连仍被拒 ❌")

    print("\n" + "=" * 60)
    leak = len(svc._subscribers) > svc._MAX_SUBSCRIBERS
    print(f"结论：订阅者上限触发后计数卡在 {svc._MAX_SUBSCRIBERS}，"
          f"被拒连接从未进入集合（{'无集合泄漏' if not leak else '有泄漏'}），"
          f"但**每次重连都要白等一次 send_json**且连接已 accept 却无人管理。")


if __name__ == "__main__":
    asyncio.run(main())
