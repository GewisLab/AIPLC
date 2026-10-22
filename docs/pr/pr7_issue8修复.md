## 概述

修 issue #8 列出的 5 个 High + 2 个 Low 缺陷。

**另发现一个 issue 未列出的 P0 缺陷** —— 多设备协同下发会**错发指令**，
这是决赛要求（官方 2.2.3）的功能性错误，比 H4 的测量方法问题更严重。

**43 个文件，+7170 / -196。** 新增 4 个测试文件共 74 项断言。

---

## 🔴 P0：多设备协同下发错发指令（issue 未列出）

### 问题

`coordinated_send()` 有个变量捕获 bug，导致**所有设备都收到最后一个 action 的指令**：

```python
# 第 1 步
for a in actions:
    ...
    targets.append((p, cli))
# ← 循环结束后 a 指向【最后一个】action

# 第 2 步
for p, cli in targets:
    addr = cli._map("coils", a["coil"])     # ← 用的还是那个 a
    ... value=bool(a["value"])              # ← 用的还是那个 a
```

实测复现（修复前）：

```
actions = [A: robot_running, B: gripper_close]
→ 设备 A 收到 gripper_close（期望 robot_running）
→ 错发率 1/2
```

三台设备时错发率 2/3，**且返回 `ok=True`** ——
表面完全正常，实际下发的线圈是错的，现场根本看不出来。

多设备协同是决赛要求，错发指令会让这个演示直接失效。

### 修复

第 1 步构造 targets 时把 action 一起存进去，第 2 步用 `act` 而不是残留的 `a`。

### 测试

新增 `tests/test_coordinated.py`（12 项）。**已验证测试能抓到这个 bug**：
临时回退修复 → 5 项失败（输出清楚显示「所有设备都收到 gripper_close」）。

---

## H1 + H5：统一设备客户端锁与生命周期管理

### H1：`_lock` 建了从未使用

`ModbusDeviceClient.__init__` 里建了 `self._lock = threading.Lock()`，
注释写着「同一设备的操作串行化」，但**整个类里一次都没用**。

PyModbus 的 TCP 客户端不是线程安全的，而并发来源真实存在：
采集线程（10Hz）、FastAPI 写接口、页面切档案。

实测（修复前，3 采集 + 3 写线程并发 1 秒）：

```
底层调用无并发重入（max_concurrent=1，实际 6）  violations=624
→ 6 个线程同时在碰同一个 socket，624 次并发重入
```

### H5：档案切换与采集线程竞争 Socket

`switch_profile()` → `disconnect()` → `_rebuild_client()` → `connect()`
会 close 并替换底层客户端，而采集线程可能正拿着它读。

实测（修复前，采集期间反复切档案）：

```
reader: [WinError 10038] 在一个非套接字上尝试了一个操作
```

### 修复

1. **锁换成 RLock**（可重入）——
   `switch_profile()` 内部会 disconnect → rebuild → connect，
   多处都要持锁，普通 Lock 会自死锁
2. **锁加在 `_timed()`** —— 所有底层 I/O 的唯一出口，
   一处覆盖全部报文收发，不用逐个方法改
3. **生命周期操作也持同一把锁**：
   `connect()`（双检）/ `disconnect()` / `switch_profile()` / `_rebuild_client()`

### 测试

新增 `tests/test_concurrency.py`（8 项）。**已验证能抓到**：
回退修复 → 3 项失败（含 `max_concurrent=6` 与 WinError 10038）。

---

## H2 + H3：WebSocket 死连接与离线帧

### H2：死连接不清理

原 `_broadcast()` 把 `run_coroutine_threadsafe` 的返回值**直接丢掉**。
`send_json` 是在事件循环里执行的，异常发生在**异步任务内部**，
外层线程的 try/except 根本捕获不到 → `dead` 列表永远是空的。

修复：
- 保存 Future + `add_done_callback` 清理失效订阅者
- 新增 `_send_with_timeout()`（单订阅者 5s 超时）
- 新增 `_MAX_PENDING_SENDS = 64`（在途任务超限就摘掉慢客户端）
- `subscribe()` 改为**先发成功再注册**（原来首帧发送失败会留下无效订阅）

### H3：断线不广播离线状态

`except ModbusError` 分支只更新 `_latest`，**没有调用 `_broadcast()`**。
前端会一直显示最后一次成功采集的数据，连接状态仍是 `connected=true`。

修复：`copy.deepcopy` 做快照（避免嵌套对象被污染）+ 广播离线帧。

### 测试

新增 `tests/test_ws_lifecycle.py`（16 项）。**已验证能抓到**：
回退 → 4 项失败（死连接残留 10 个、离线帧不广播）。

> 测试本身踩了两个坑，都记在注释里：
> `asyncio.run()` 一结束 loop 就关闭 → 测到的成了「loop 已关闭」，
> 改用 `LoopRunner` 让事件循环在后台线程常驻。

---

## H4：纠正多设备时序测量口径

### 问题

原实现**串行**下发，只记录完成时刻。
前一台设备的网络延迟会**累积**到后续设备的时间戳里。

### ⚠️ 关键教训：只改记法不够

第一版改法是「分别记录发出时刻与完成时刻」，**实测发现这样不行**：
串行执行时第 2 台的 write 返回之前第 3 台根本没开始，
所以第 2 台的「发出时刻」天然晚了一个 RTT。

实测：设备B 慢 120ms → send 离散度也是 121ms，与 done 几乎一样。
**换个记法没解决问题 —— 真正的问题在「串行」本身。**

### 修复：改并行下发

用 `ThreadPoolExecutor` 并行提交，各设备独立客户端、独立锁，互不阻塞。

现在分别给两个口径：

| 字段 | 含义 |
|---|---|
| `timing_spread_ms` | 实际发出时刻的最大差 → **指标口径** |
| `done_spread_ms` | 完成时刻的最大差 → 仅参考（含各自响应耗时） |

实测效果（设备B 故意慢 500ms）：

| 口径 | 数值 |
|---|---|
| `timing_spread_ms`（指标） | **0.307ms** — 不受单台设备慢的影响 ✅ |
| `done_spread_ms`（参考） | 498.888ms — 被慢设备拖大，证明原口径会被污染 |

### 诚实边界

本项测的是**命令下发时序离散度**，**不是物理动作同步误差**。
后者需设备侧时间戳、硬件触发或外部测量设备才能验证。

返回值加了 `metric_scope` / `metric_limit_note` 明确标注；
前端提示语与 4 份文档同步改口径。

### 测试

新增 `tests/test_timing_metric.py`（18 项）。

---

## L1 + L2：转义与统计并发保护

### L1：innerHTML 注入

最危险的是报警历史那处 —— `h.color` 插进的是**属性值**：

```javascript
tr.innerHTML = `... style="background:${h.color}">${h.level_name} ...`
```

内容里只要有一个双引号就能闭合属性、塞进事件处理器。

⚠️ **现状说明**：这些字段目前都来自自家后端的固定文案，**当前不可利用**。
但这是「当前安全」而非「结构上安全」——
一旦接入 LLM 输出或外部接口数据，就会立刻变成可利用的 XSS。

修复：报警历史 / AI 状态 / 外设控制共 10 个字段走既有的 `esc()`。

### L2：`_stats` 缺并发保护

加**独立的** `_stats_lock`，不用 `self._lock` ——
后者是保护 `_clients` 字典的，统计更新抢它会把「设备列表操作」与「计数」耦合。

`get_stats()` 读取也持锁取快照，避免读到「append 了但还没截断」的中间态。

### 测试

新增 `tests/test_lint_hardening.py`（20 项），含 8 线程 × 500 次并发计数不丢。

---

## 验证

- **后端 20 个测试套件零失败**（新增 4 个，共 74 项断言）
- **前端验证 35 项全通过**
- 每个测试都**实测验证过能抓到对应的 bug**（临时回退修复 → 失败 → 还原 → 通过）

## 建议的 review 顺序

1. **P0 错发指令**（f50becd）—— 独立、影响决赛演示，建议先看
2. **H1+H5 锁**（8e566a0）—— 涉及并发，需重点看死锁风险（已用 RLock 解决嵌套）
3. **H2+H3 推送**（7eee780）
4. **H4 口径**（41e4316）—— 重点确认口径表述是否可接受
5. **L1+L2 加固**（2493e7f）