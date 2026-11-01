"""
端到端复现：多个 WS 客户端同时连接，触发订阅者上限（32）。

【要验证】
1. 能不能真的撞到 32 上限
2. 撞到之后，**已建立的连接**会不会自己恢复（服务端要不要等它们断开）
3. 被拒连接的 close code 是什么（前端据此决定要不要重连）

【2026-10-23 实测结论（修复前 vs 修复后）】
  修复前（subscribe 满员时裸抛 RuntimeError，ASGI 直接断开）：
      成功 32 / 40，被拒的 8 个收到 `closed: code=1006 reason=`
      —— 1006 = 异常关闭，**没有 close 帧**，客户端无法区分
         「服务端出错」和「稍后重试就行」。
  修复后（先发 close 帧 1013 再抛）：
      成功 32 / 40，被拒的 8 个收到
      `closed: code=1013 reason=订阅者已达上限，请稍后重试`
      —— 1013 = Try Again Later，前端据此退避重试。

【为什么用 asyncio】
Windows 上 Proactor 循环不支持对同一 socket 并发 send，
但 ws 客户端用 websockets 库，握手并发没问题。

【怎么跑】
后端必须先起来（脚本本身不起服务）：
    ./.venv/Scripts/python.exe -m uvicorn backend.app.api.server:app \
        --host 127.0.0.1 --port 8000
然后另开一个终端：
    .venv/Scripts/python.exe backend/tests/repro_ws_e2e.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    import websockets
except ImportError:
    print("需要 websockets 库：pip install websockets")
    sys.exit(2)

URL = "ws://127.0.0.1:8000/ws"

# 【2026-10-23 修订】本机设了 HTTP_PROXY/HTTPS_PROXY（127.0.0.1:51928），
# websockets 17 会**自动读环境变量走代理**，把本机回环请求也发给代理，
# 结果是 `InvalidProxyStatus: proxy rejected connection: HTTP 502` ——
# 看起来像后端挂了，其实根本没连到本机。
# proxy=None 显式关掉代理，强制直连。
_KW = {"proxy": None} if websockets.__version__ >= "14" else {}


async def one(i, results):
    try:
        async with websockets.connect(URL, open_timeout=5, **_KW) as ws:
            await ws.recv()          # 等第一帧
            results[i] = "ok"
            await asyncio.sleep(6)  # 保持连接
    except websockets.exceptions.ConnectionClosed as e:
        # 被服务端拒绝 —— 这里就是修复的验证点：
        # 应当收到 close code 1013 (Try Again Later)，而不是「无 close 帧」。
        results[i] = f"closed: code={e.code} reason={e.reason}"
    except Exception as e:
        results[i] = f"{type(e).__name__}: {e}"


async def main():
    n = 40
    results = {}
    print(f"并发发起 {n} 个 WebSocket 连接 → {URL}")
    await asyncio.gather(*[one(i, results) for i in range(n)])

    ok = sum(1 for v in results.values() if v == "ok")
    bad = {i: v for i, v in results.items() if v != "ok"}
    print(f"\n成功握手 {ok} / {n}")
    if bad:
        print("失败样例（最多 5 条）：")
        for i, v in list(bad.items())[:5]:
            print(f"  #{i}: {v}")
    else:
        print("全部成功")

    print("\n观察窗口：等后端日志确认是否触发上限…")
    await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
