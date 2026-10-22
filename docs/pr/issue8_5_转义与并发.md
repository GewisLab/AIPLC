fix(加固): 前端转义与统计并发保护（issue #8 · L1 + L2）

## L1：innerHTML 注入
`app.js` 多处把后端返回的字符串直接拼进 innerHTML。
最危险的是报警历史那处 —— h.color 插进的是**属性值**：
    tr.innerHTML = `... style="background:${h.color}">${h.level_name} ...`
内容里只要有一个双引号就能闭合属性、塞进 onmouseover 之类的事件处理器。

⚠️ 现状说明：这些字段目前都来自自家后端的固定文案，**当前不可利用**。
但这是「当前安全」而非「结构上安全」——
一旦接入 LLM 输出或外部接口数据，就会立刻变成可利用的 XSS。
issue 里「如果后续引入 LLM 输出…风险会明显增加」的判断是对的。

修复（全部走既有的 esc()）：
- 报警历史：h.color（属性注入点）、h.detail、h.name、h.level_name、h.started_at_text
- AI 状态：s.provider、s.model、s.call_count
- 外设控制：r.device_name、r.state、r.cost_ms

## L2：_stats 缺并发保护
`DeviceManager._stats` 的复合读改写（+= / append / 截断）没有锁。
CPython 里不该依赖 GIL 保证复合操作原子性。

修复：加**独立的** `_stats_lock`，不用 `self._lock` ——
后者是保护 `_clients` 字典的，统计更新抢它会把
「设备列表操作」与「计数」耦合，粒度不一致还会拉长持锁时间。

- connect_all()：connect_ok / connect_fail 计数持锁
- coordinated_send()：计数 + append + 截断持锁
- get_stats()：读取也持锁取快照，避免读到「append 了但还没截断」的中间态

## 测试
新增 `backend/tests/test_lint_hardening.py`（20 项）：
- 各 innerHTML 拼接点的转义断言（防止被改回去）
- 用 node 跑真实 esc() 验证属性注入 payload 被完全转义
- 8 线程 × 500 次并发计数不丢（4000 == 4000）
- timing_errors 长度受上限约束
- get_stats 快照正确

回归：后端 20 套件零失败；前端验证 35 项全通过。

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
