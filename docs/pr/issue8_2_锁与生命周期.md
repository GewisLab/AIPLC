fix(设备): 统一设备客户端锁与生命周期管理（issue #8 · H1 + H5）

## H1：_lock 建了从未使用
`ModbusDeviceClient.__init__` 里建了 `self._lock = threading.Lock()`，
注释写着「同一设备的操作串行化」，但**整个类里一次都没用**。

PyModbus 的 TCP 客户端不是线程安全的，而并发来源真实存在：
  - 采集线程每 0.1s 调 read_joints() / sample_once()
  - FastAPI 写接口通过同一全局 client 调 write_coil()
  - 页面切档案调 switch_profile() → close 掉底层 socket

实测（修复前，3 采集 + 3 写线程并发 1 秒）：
    底层调用无并发重入（max_concurrent=1，实际 6）  violations=624
    → 6 个线程同时在碰同一个 socket，624 次并发重入

## H5：档案切换与采集线程竞争 Socket
switch_profile() → disconnect() → _rebuild_client() → connect()
这条链会 close 并替换底层客户端，而采集线程可能正拿着它读。

实测（修复前，采集期间反复切档案）：
    reader: [WinError 10038] 在一个非套接字上尝试了一个操作
    → 正是 issue 描述的 socket 竞争

## 修复
### 1. 锁换成 RLock（可重入）
`switch_profile()` 内部会 disconnect → _rebuild_client → connect，
多处都要持锁，普通 Lock 会自死锁。

### 2. 锁加在 _timed() —— 所有底层 I/O 的唯一出口
读、写、置位走的都是 _timed，一处覆盖全部报文收发，
不用逐个方法改（逐个改容易漏，也会造成锁粒度不一致）。

### 3. 生命周期操作也持同一把锁
- connect()：双检 + 持锁（重建会替换 socket）
- disconnect()：持锁（close 会让采集线程手里的 socket 失效）
- switch_profile()：整个切换过程持锁，采集线程要么在切换前
  完成这轮读，要么在切换后开始，不会拿到中间态
- _rebuild_client()：持锁（close 旧客户端 + 替换引用）

## 测试
新增 `backend/tests/test_concurrency.py`（8 项）：
- 采集线程与写接口并发 → 底层调用无并发重入
- 采集期间反复切档案 → 生命周期与读操作互斥
- 嵌套生命周期调用不死锁（RLock 可重入性）
- 锁类型断言

**已验证测试能抓到问题**：临时回退修复 → 3 项失败
（输出含「max_concurrent=6 / violations=624」与 WinError 10038）；
还原 → 8/8 通过。

回归：后端 17 套件零失败；前端验证 35 项全通过。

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
