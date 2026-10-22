#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
从各层的提交信息生成 PR 描述文件

每个描述 = 提交信息（已经是完整的技术说明）+ 补充段
"""
import io
import os
import subprocess

ROOT = r'D:\new-ai-robot-competition'
os.chdir(ROOT)

OUT_DIR = r'D:\new-ai-robot-competition\docs\pr'

# (分支, 输出文件名, 补充段)
PLAN = [
    ("fix/coordinated-send", "issue8_1_错发指令.md", """
---

## 为什么单独成一个 PR

这是 issue #8 之外**新发现**的缺陷，也是五组里唯一一个
**功能性错误**（其余四组是稳定性/测量方法/加固问题）。

多设备协同是决赛要求（官方 2.2.3「确保 PLC 与工业机器人的动作时序精准匹配」），
错发指令会让这个演示**表面正常、实际失效** ——
返回值是 `ok=True`，页面显示「已下发 N 台设备，已达标」，
但线圈是错的。

**建议优先 review 这一组。**

---

## 复现方式

不依赖真实设备，用假客户端即可复现：

```python
actions = [
    {"profile_id": "A", "coil": "robot_running",  "value": True},
    {"profile_id": "B", "coil": "gripper_close", "value": True},
]
# 修复前：设备 A 收到 gripper_close
```

跑 `backend/tests/test_coordinated.py` 即可看到（修复后 12/12 通过）。
"""),
    ("fix/device-client-lock", "issue8_2_锁与生命周期.md", """
---

## 为什么 H1 和 H5 放在同一个 PR

issue 自己也强调：「H1 与 H5 应统一设计，避免各接口分别加锁导致锁粒度不一致」。

两者的根因是同一个：**客户端生命周期操作与实际 I/O 操作缺少统一的并发保护**。
分开修会出现「读操作加了锁、但切换档案没加」的半吊子状态 ——
那正好是 H5 描述的场景。

## 关键设计决策（review 时请重点看）

### 1. 锁加在 `_timed()`，而不是逐个方法

`ModbusDeviceClient` 的所有底层 I/O（读寄存器、读线圈、写线圈、写寄存器）
走的都是 `_timed()`。锁加在这一处：

- ✅ 一处覆盖全部报文收发
- ✅ 不会漏（新增 I/O 方法时自动受保护）
- ✅ 锁粒度一致，不会出现「有的方法加锁有的不加」

逐个方法改的问题：容易漏、且不同方法锁粒度不一致，
很容易出现「A 方法持锁调 B 方法，B 方法又加锁」的自死锁。

### 2. 用 RLock 而不是 Lock

`switch_profile()` 内部的调用链：
```
switch_profile() → disconnect() → _rebuild_client() → connect()
```
这四处都要持锁。用普通 `threading.Lock` 会**自死锁**
（同一线程重复获取同一把锁）。

RLock 允许同一线程重复获取，所以嵌套调用安全。

### 3. 锁只在这一层，`DeviceManager._lock` 不动

`DeviceManager._lock` 保护的是 `_clients` 字典（按档案 id 缓存客户端）。
每个设备有**独立的客户端实例**，各自的 `_lock` 互不阻塞 ——
这正是下一组（H4）并行下发能成立的前提。

## 验收对照

issue 的验收标准：

| 要求 | 实测 |
|---|---|
| 10Hz 采集 + 并发读写不出现响应错配 | ✅ 3 采集 + 3 写并发 1 秒，max_concurrent=1 |
| 采集频率与写延迟满足要求 | ✅ 锁只包住底层调用，不影响上层节拍 |
| 切换档案不出现旧客户端被并发关闭 | ✅ 修复前 WinError 10038，修复后 0 |
| 切换后客户端与档案一致 | ✅ 整个切换过程持锁，无中间态 |
| 切换失败能恢复到可诊断状态 | ✅ connect() 双检 + 异常日志保留 |

## 一个诚实的说明

issue 提到「如果同步 Modbus I/O 直接运行在 FastAPI 事件循环中，
锁只能保证互斥，不能解决阻塞事件循环的问题」。

**这一点本次没有处理** —— 同步 I/O 跑在事件循环里确实会阻塞，
但改成线程池涉及接口层的异步化，改动面比这个 PR 大得多。
建议单开一个 issue 跟踪，不要混在这里。
"""),
    ("fix/ws-offline", "issue8_3_死连接与离线帧.md", """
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
"""),
    ("fix/timing-metric", "issue8_4_时序口径.md", """
---

## ⚠️ 这个 PR 里我犯过一个错，值得单独说

issue 的方案 B 是「明确测量指标」。我第一版按字面理解，
只改了**记法** —— 分别记录「实际发出时刻」和「完成时刻」。

**实测发现这样不行。**

原实现是**串行**下发，所以：
```
第 1 台 write_coil 返回  →  第 2 台才开始
```
第 2 台的「发出时刻」天然晚了一个 RTT。

实测（设备 B 故意慢 120ms）：
```
send_spread = 121.589ms
done_spread = 121.780ms
```
两个口径几乎一样 —— **换个记法根本没解决问题**。

真正的问题在**「串行」本身**。
最终改成 `ThreadPoolExecutor` 并行下发才真正解决：

| 口径 | 设备慢 120ms | 设备慢 500ms |
|---|---|---|
| `timing_spread_ms`（指标） | 0.517ms | **0.307ms** |
| `done_spread_ms`（参考） | 121.780ms | 498.888ms |

**指标口径不再受单台设备快慢影响** —— 这才是「命令下发时序」该有的性质。

> 教训：验证测量方法是否有效，要**故意制造干扰**（让一台设备慢 500ms），
> 看结论变不变。只看正常情况下的数字，很可能验证了一个错的东西。

## 为什么并行是安全的

各设备有**独立的客户端实例**（`client_for` 按档案 id 缓存），
各自的 `_lock` 互不阻塞 —— 这是上一组（H1+H5）打下的基础。

## 口径声明（答辩必须照说）

本项测的是**命令下发时序离散度**，**不是物理动作同步误差**。

| 字段 | 含义 | 能否作指标 |
|---|---|---|
| `timing_spread_ms` | 各设备实际发出时刻的最大差 | ✅ 指标口径 |
| `done_spread_ms` | 各设备完成时刻的最大差 | ❌ 仅参考 |

物理动作同步误差需要设备侧时间戳、硬件触发或外部测量设备才能验证 ——
那是 Sim IPT 实机验证的范畴，不是这个函数能测的。

**答辩口径**：
> 「命令下发时序离散度 ≤Xms（要求≤50ms）；
> **物理动作同步靠 Sim IPT 实机验证**。」

不说「已验证物理动作同步」。

## 同步改动

返回值新增 `metric_scope` / `metric_limit_note` 明确标注测量范围；
`get_stats()` 同样加标注；前端提示语与 4 份文档同步改口径。

文档里重写了「时序误差的测法有讲究」整节，含新旧对比与实测数据。
"""),
    ("fix/lint-hardening", "issue8_5_转义与并发.md", """
---

## L1 的现状说明（重要，请勿误读）

issue 里写「目前输入主要来自操作员自身，风险相对有限」——
**这个判断是准确的**，我核实后确认：

被修的那几个字段（`h.color` / `h.detail` / `h.name` / `h.level_name` /
`s.provider` / `s.model` / `r.device_name` / `r.state`）
全部来自**自家后端的固定文案**，**当前不可利用**。

所以这个 PR 的价值是**结构上的安全**，不是堵一个正在被利用的洞：

> 「当前安全」≠「结构上安全」。
> 一旦接入 LLM 输出、外部接口数据或用户可编辑的档案名，
> 这些拼接点会立刻变成可利用的 XSS。

**review 时不必按「紧急漏洞」对待，按「提前加固」看待即可。**

## 最危险的一处：属性注入

报警历史那处插的是**属性值**，不是文本节点：

```javascript
// 修复前
tr.innerHTML = `... style="background:${h.color}">${h.level_name} ...`
```

内容里只要有一个双引号就能闭合属性、塞进 `onmouseover` 之类的事件处理器：

```
payload = '"><img src=x onerror=alert(1)>'
```

修复后全部走文件里既有的 `esc()`，属性值也被转义。

测试里用 node 跑了真实的 `esc()` 实现验证 payload 被完全转义。

## L2 为什么用独立的锁

`DeviceManager._lock` 保护的是 `_clients` 字典。
统计更新抢它会把「设备列表操作」与「计数」耦合在一起 ——
粒度不一致，还可能拉长持锁时间。

所以加了独立的 `_stats_lock`，只保护 `_stats`。

`get_stats()` 读取时也持锁取快照，避免读到
「append 了但还没截断」的中间状态。

## 实测

8 线程 × 500 次并发计数 → **4000 == 4000**，零丢失。
`timing_errors` 长度始终 ≤ 100（上限约束生效）。
"""),
]


def main():
    for br, fname, extra in PLAN:
        r = subprocess.run(f"git show {br} --format=%B -s",
                           shell=True, capture_output=True, text=True,
                           cwd=ROOT)
        body = r.stdout.strip()
        out = os.path.join(OUT_DIR, fname)
        io.open(out, 'w', encoding='utf-8').write(body + "\n" + extra)
        print(f"✅ {fname}  ({len(body) + len(extra)} 字符)")


if __name__ == "__main__":
    main()
