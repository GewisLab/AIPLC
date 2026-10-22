fix(推送): 清理 WebSocket 死连接 + 断线时广播离线帧（issue #8 · H2 + H3）

## H2：死连接不清理
原 `_broadcast()` 把 run_coroutine_threadsafe 的返回值**直接丢掉**：
    asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)

send_json 是在事件循环里执行的，异常发生在**异步任务内部**，
外层线程的 try/except 根本捕获不到 → dead 列表永远是空的。
页面刷新或网络断开后，旧 WebSocket 仍留在订阅集合里 → 订阅者泄漏 + 发送积压。

修复：
1. 保存 Future，用 `add_done_callback` 在任务完成时检查异常，
   失败/取消都把该订阅者摘掉
2. 投递本身失败（事件循环已关闭等）→ 直接移除
3. 新增 `_send_with_timeout()`：单订阅者发送超时 5s
   （慢客户端不会让协程永远挂着）
4. 新增 `_MAX_PENDING_SENDS = 64`：在途任务超限就摘掉慢客户端，
   防止内存无限增长、新订阅者被拖慢
5. `subscribe()` 改为**先发成功再注册**：
   原来「先注册再发送」，首帧发送失败时订阅者已进集合却没人清 → 泄漏

## H3：断线不广播离线状态
`except ModbusError` 分支只更新 `_latest`，**没有调用 `_broadcast()`**。
依赖 WebSocket 实时推送的前端会一直显示最后一次成功采集的数据，
连接状态也仍是 connected=true —— 明明掉线了却看不出来。

修复：
- 用 `copy.deepcopy` 做快照再改（_latest 里 alarms 等是嵌套对象，
  直接改会让其他持有者看到被污染的中间状态）
- 设置 connected=False / error / alarm_worst / alarms / timestamp
- **调用 `_broadcast(frame)`** —— 推送型前端能立即把状态标成离线

## 测试
新增 `backend/tests/test_ws_lifecycle.py`（16 项）：
- 死连接订阅者被清理
- 反复广播后订阅者数量稳定（不泄漏）
- subscribe 发送失败时不留无效订阅
- subscribe 成功才注册且收到首帧
- 超时与积压上限常量
- ModbusError 分支确有 _broadcast 调用 / connected=False / deepcopy

**测试本身踩了两个坑，都记在注释里**：
1. `asyncio.run()` 一结束 loop 就关闭 → 测到的成了「loop 已关闭」，
   改用 `LoopRunner` 让事件循环在后台线程常驻
2. `runner.run()` 的异常包在 Future 里，要用返回值判断而非外层 try/except

**已验证测试能抓到问题**：临时回退修复 → 4 项失败
（死连接残留 10 个、ModbusError 分支无 _broadcast）；还原 → 16/16。

回归：后端 18 套件零失败；前端验证 35 项全通过。

---

## 为什么 H2 和 H3 放在同一个 PR

两者是同一件事的两面：**前端显示的状态与实际连接状态不一致**。

- H2：死连接不清理 → 订阅者泄漏，发送任务积压
- H3：断线不广播离线帧 → 前端一直显示旧数据 + `connected=true`

修好 H3 但不修 H2，前端会收到离线帧但订阅者集合仍在膨胀；
修好 H2 但不修 H3，前端永远不知道设备掉线了。
**分开修都只解决一半。**

## 关键实现说明

### 为什么必须用 `add_done_callback`

`send_json()` 是在事件循环里执行的协程。异常发生在**异步任务内部**，
采集线程的 `try/except` 捕获不到 —— 这就是原来 `dead` 列表永远为空的原因。

```python
fut = asyncio.run_coroutine_threadsafe(self._send_with_timeout(ws, frame), loop)

def _cleanup(fut, subscriber=ws):
    if fut.cancelled():
        self._subscribers.discard(subscriber)
        return
    try:
        exc = fut.exception()
    except Exception:
        exc = True
    if exc is not None:
        self._subscribers.discard(subscriber)

fut.add_done_callback(_cleanup)
```

### 为什么 subscribe 改成「先发成功再注册」

原来是「先注册再发送」：
```python
self._subscribers.add(websocket)      # ← 已进集合
await websocket.send_json(...)        # ← 这里失败的话，没人清它
```
首帧发送失败 → 订阅者已进集合但永远不会被移除 → 泄漏。

### 发送超时与积压上限

| 常量 | 值 | 作用 |
|---|---|---|
| `_SEND_TIMEOUT_S` | 5.0s | 单订阅者发送超时，避免协程永久挂着 |
| `_MAX_PENDING_SENDS` | 64 | 在途任务超限就摘掉慢客户端 |

没有上限的话，一个卡住的客户端能让发送任务无限积压，
新订阅者也会被拖慢。

## 测试里的两个坑（都记在注释里）

1. `asyncio.run()` 一结束 loop 就关闭 → 后续广播投递全失败，
   测到的成了「loop 已关闭」而不是「死连接清理」。
   改用 `LoopRunner` 让事件循环在后台线程常驻。
2. `runner.run()` 的异常包在 Future 里 ——
   要用返回值判断，不能靠外层 try/except。

## 验收对照

| 要求 | 实测 |
|---|---|
| 反复刷新/断开后订阅集合及时清理 | ✅ 10 个死订阅者 → 0 残留 |
| 长时间运行订阅者数量稳定 | ✅ 连测 5 轮，无增长 |
| 断线后前端能显示离线状态 | ✅ ModbusError 分支现在广播离线帧 |
| 恢复连接后能重新推送正常数据 | ✅ 下一轮采集成功即恢复 |
| 离线帧不污染后续正常采集 | ✅ 用 deepcopy 快照，不共享嵌套对象 |
