"""
延迟统计口径测试（读写分桶）

【为什么要有这个文件】
2026-10-21 的代码审计发现：Modbus 操作的耗时统计把**读和写混在同一个缓冲**里，
导致两项独立的赛题指标互相污染：

  - 「状态回传 <=200ms」判据取 max_ms <= 200，而 max_ms 来自混合缓冲，
    可能是一次耗时 150ms 的**写线圈**造成的——
    于是状态回传被判不达标，可它本身很快。指标被冤枉了。
  - 反过来也成立：一次 190ms 的状态读取会污染写指标的口径。

赛题里这两项是**各自独立**的取证项，混在一起算等于拿一个指标证明另一个。
这个测试锁住「读写分桶」这个修正。

同时验证另一处相关的修正：
原来的截断写法 `self._latencies = self._latencies[-200:]` 是**列表重绑定**，
多线程下会丢采样；而 max_ms 正是指标判据，采样丢失会让指标"变好看"——
这是指标可信度问题，比超标准更危险。现改用 deque(maxlen=200)，截断是原子的。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_latency.py
"""

import os
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.app.device.modbus_client import (
    ModbusDeviceClient,
    device_manager as dm,
)
from backend.app.device.device_profile import profile_store

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
SKIP = "\033[93m SKIP \033[0m"

results = []
skipped = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


def skip(name: str, reason: str) -> None:
    """
    记录一项**被跳过**的检查。

    【2026-10-27 新增 —— 修 review 指出的「跳过 vs 失败」语义矛盾】
    原来设备缺失时写的是：
        check("真实设备验证", False, "没有可用设备档案，跳过")
    提示语说「跳过」，实际却记成了**失败** ——
    任何没启动从站模拟器的环境（干净 checkout / CI / 只跑离线单测的机器）
    执行本文件都会退出码 1，与「读写分桶真的坏了」在退出码上完全不可区分。

    现在引入第三态：skip 不进 results、不计入总数、不影响退出码，
    批量跑测试时能据���区分「环境缺失」与「真实回归」。
    """
    skipped.append((name, reason))
    print(f"[{SKIP}] {name}  {reason}")


print("=" * 62)
print("Modbus 延迟统计 · 读写分桶口径")
print("=" * 62)

# ============================================================
# 一、纯函数层面：不依赖设备，直接测 _timed 的分桶行为
# ============================================================

print("\n--- 一、_timed 的读写分桶（不依赖设备）---")

# 用一个假客户端测：构造 ModbusDeviceClient 但不连真实设备，
# 把 _client 换成假对象，只调 _timed 走完整个计时与分桶流程。
#
# 【为什么必须用「与 pymodbus 同签名的方法」而不是 lambda】
# H5 加固后 _timed 收的是**方法名字符串**，并在锁内
# `getattr(self._client, name)` 解析、在锁内自动填 device_id。
# 所以传 lambda 会直接报
#     TypeError: attribute name must be string, not 'function'
#
# 更重要的是：device_id 是 keyword-only 参数，
# 假方法的签名必须与 pymodbus 3.16 一致，否则测试会在桩上通过、
# 在真实客户端上失败——这类不一致最难排查。
class _FakeModbus:
    """签名与 pymodbus 3.16 的 ModbusTcpClient 关键方法一致。"""

    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.calls: list[tuple] = []

    def _result(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.delay:
            time.sleep(self.delay)

        class _R:
            def __init__(self, regs):
                self.registers = regs

            def isError(self):
                return False
        return _R([0, 0])

    def read_holding_registers(self, address=None, count=None, device_id=None,
                                **kw):
        return self._result(address=address, count=count, device_id=device_id)

    def read_coils(self, address=None, count=None, device_id=None, **kw):
        return self._result(address=address, count=count, device_id=device_id)

    def write_coil(self, address=None, value=None, device_id=None, **kw):
        return self._result(address=address, value=value, device_id=device_id)

    def write_register(self, address=None, value=None, device_id=None, **kw):
        return self._result(address=address, value=value, device_id=device_id)


cli = ModbusDeviceClient(profile=None)
cli._client = _FakeModbus()

# 清空缓冲，从干净状态开始
cli._latencies_read.clear()
cli._latencies_write.clear()

# 模拟一次「慢读」50ms  +  一次「慢写」80ms  +  一次快读
cli._client.delay = 0.05
cli._timed("read_holding_registers", address=0, count=2, kind="read")
cli._client.delay = 0.08
cli._timed("write_coil", address=1, value=True, kind="write")
cli._client.delay = 0.0
cli._timed("read_coils", address=1, count=1, kind="read")

st = cli.get_latency_stats()

check("读缓冲只收了 2 条", st["read_count"] == 2, f"read_count={st['read_count']}")
check("写缓冲只收了 1 条", st["write_count"] == 1, f"write_count={st['write_count']}")
check("总样本数 = 读+写", st["count"] == 3, f"count={st['count']}")

# ★ 核心断言：读写分桶后，read_max 只反映读操作
check("read_max_ms 只反映读操作（不含慢写）",
      st["read_max_ms"] < 80.0 and st["read_max_ms"] >= 45.0,
      f"read_max={st['read_max_ms']}ms（慢写是 80ms，不应出现）")
check("write_max_ms 只反映写操作",
      st["write_max_ms"] >= 75.0,
      f"write_max={st['write_max_ms']}ms")
check("read_max < write_max（两者确实被分开了）",
      st["read_max_ms"] < st["write_max_ms"],
      f"{st['read_max_ms']} < {st['write_max_ms']}")

# 旧字段仍是全部操作的汇总
check("max_ms 是全部操作的最大值（向后兼容）",
      st["max_ms"] >= st["write_max_ms"],
      f"max_ms={st['max_ms']}ms ≥ write_max={st['write_max_ms']}ms")
check("count 字段向后兼容（总数）",
      st["count"] == 3, f"count={st['count']}")

# kind="all" 应两边都记
cli._latencies_read.clear()
cli._latencies_write.clear()
cli._client.delay = 0.0
cli._timed("read_coils", address=1, count=1, kind="all")
st2 = cli.get_latency_stats()
check("kind='all' 两边都记录",
      st2["read_count"] == 1 and st2["write_count"] == 1,
      f"read={st2['read_count']} write={st2['write_count']}")

# 未指定 kind 时默认按读处理（保守：宁可算进状态回传，不要漏）
cli._latencies_read.clear()
cli._latencies_write.clear()
cli._timed("read_coils", address=1, count=1)
st3 = cli.get_latency_stats()
check("未指定 kind 时默认计入读桶",
      st3["read_count"] == 1 and st3["write_count"] == 0,
      f"read={st3['read_count']} write={st3['write_count']}")


# ============================================================
# 二、并发下不丢样本（deque 原子截断）
# ============================================================

print("\n--- 二、并发写入不丢样本（deque vs list 重绑定）---")

cli._latencies_read.clear()
cli._latencies_write.clear()
# 【2026-10-27 修正 —— 不再自建 deque 替换被测缓冲】
# 原来是：
#     cli._latencies_read = type(cli._latencies_read)(maxlen=200)
#     cli._latencies_write = type(cli._latencies_write)(maxlen=200)
# 这行**把生产代码创建的缓冲换成了测试自己造的对象** ——
# 断言的于是「测试自己造的 deque 有没有被截断」，
# 而不是「生产代码的缓冲在并发下有没有丢样本」。
# 换句话说：即使生产代码把 maxlen 写错成 1000，这个用例照样 PASS。
#
# 现在直接用生产代码 __init__ 里创建的那两个 deque
# （只 clear 掉已有内容，不替换对象本身）——
# 这样断言的才是真正的被测对象。
assert cli._latencies_read.maxlen == 200, \
    f"生产代码的读缓冲 maxlen 应为 200，实为 {cli._latencies_read.maxlen}"
assert cli._latencies_write.maxlen == 200, \
    f"生产代码的写缓冲 maxlen 应为 200，实为 {cli._latencies_write.maxlen}"

# 起 4 个线程各记 300 条，缓冲上限 200
# 用 list 重绑定截断时，重绑定那一刻正在 append 的线程会丢样本
N_THREADS = 4
N_EACH = 300


def hammer():
    for _ in range(N_EACH):
        cli._record_latency(1.0, "read")


ths = [threading.Thread(target=hammer) for _ in range(N_THREADS)]
for t in ths:
    t.start()
for t in ths:
    t.join()

# 缓冲上限 200，理论上应是 200；关键是「不小于 200」——
# list 重绑定实现下可能少几条（丢采样）
got = len(cli._latencies_read)
check("并发写入后缓冲未丢样本（deque 截断是原子的）",
      got == 200,
      f"缓冲 {got}/200 条")

# 缓冲长度必须恒定，不能随写入次数增长
check("缓冲长度受 maxlen 约束，不无限增长",
      got <= 200, f"{got} <= 200")


# ============================================================
# 三、真实设备上的读写分桶（需要从站在线）
# ============================================================

print("\n--- 三、真实设备验证（需从站在线）---")

profiles = list(profile_store.enabled_profiles())
if not profiles:
    skip("真实设备验证", "没有可用设备档案（环境缺失，非回归）")
else:
    p = profiles[0]
    dev = dm.client_for(p)
    if not dev.connected:
        dev.connect()

    if not dev.connected:
        skip("真实设备验证", "从站未在线（环境缺失，非回归）")
    else:
        dev._latencies_read.clear()
        dev._latencies_write.clear()

        # 读 5 次
        for _ in range(5):
            dev.read_sensors()
        # 写 3 次
        for i in range(3):
            dev.write_coil_named("robot_running", bool(i % 2))

        st4 = dev.get_latency_stats()
        check("真实设备：读操作进了读桶",
              st4["read_count"] >= 5, f"read_count={st4['read_count']}")
        check("真实设备：写操作进了写桶",
              st4["write_count"] >= 3, f"write_count={st4['write_count']}")
        check("真实设备：读写桶互不串扰",
              st4["read_count"] >= 5 and st4["write_count"] >= 3
              and st4["count"] >= 8,
              f"read={st4['read_count']} write={st4['write_count']} "
              f"total={st4['count']}")

        # 状态回传判据 —— 必须走**生产代码的 get_status()**
        #
        # 【2026-10-27 修正 —— 原来绕过了生产判据】
        # 原写法是手写比较：
        #     check("状态回传判据（read_max_ms <= 200ms）成立",
        #           st4["read_max_ms"] <= cfg.METRIC_STATUS_MAX_MS, ...)
        # 这只验证了「测试自己理解的判据」——
        # 生产代码 get_status() 里的 latency_ok 判据若写错了
        # （比如算成 max_ms 而不是 read_max_ms），
        # 这个用例照样 PASS —— 因为它根本没调 get_status()。
        #
        # 现在改为**驱动真实的 get_status()**，
        # 断言它的 latency_ok 与预期一致 ——
        # 生产判据被改坏时，这条必然失败。
        from backend.app.device import config as cfg
        from backend.app.services.data_service import data_service
        _st = data_service.get_status()
        check("状态回传判据由生产代码 get_status() 给出（不是手写比较）",
              _st.get("latency_ok") is True,
              f"get_status().latency_ok={_st.get('latency_ok')}")
        check("状态回传判据的依据是读操作最大耗时（read_max_ms）",
              _st.get("latency", {}).get("read_max_ms") is not None
              and _st.get("latency", {}).get("read_max_ms")
              <= cfg.METRIC_STATUS_MAX_MS,
              f"read_max={_st.get('latency', {}).get('read_max_ms')}ms / 限 "
              f"{cfg.METRIC_STATUS_MAX_MS}ms")


# ============================================================
# 四、并发快照一致性（2026-10-28 review）
#
# 【背景】_record_latency 的 append 发生在 _timed 的 finally 里
# ——此时 with self._lock 块**已经退出** ⇒ append 实际是**无锁**的；
# 而 get_latency_stats 在请求线程里遍历这两个 deque 取快照。
# 两边无同步 ⇒ 快照可能落在一次 append 的中间。
#
# 【修法】新增专用的 _lat_lock，append 与快照都用它。
# （不用 self._lock：它保护 socket I/O，持锁可能耗满 3 秒 TIMEOUT，
#   用它保护统计会让「读统计」阻塞「设备操作」。）
# ============================================================
print("\n--- 四、并发快照一致性 ---")

_lat_cli = ModbusDeviceClient(profile=None)

# --- 4.1 锁存在且是独立的（不是 self._lock）---
check("延迟统计有专用锁 _lat_lock",
      hasattr(_lat_cli, "_lat_lock"),
      "独立于设备操作锁")
check("_lat_lock 与 self._lock 是两把不同的锁",
      getattr(_lat_cli, "_lat_lock", None) is not _lat_cli._lock,
      "统计锁不会阻塞设备 I/O")

# --- 4.2 并发写入 + 并发读快照，统计口径必须自洽 ---
_stop_lat = threading.Event()


def _hammer_lat():
    """采集线程：不断 _record_latency（走真实路径）。"""
    while not _stop_lat.is_set():
        _lat_cli._record_latency(1.0, "read")
        _lat_cli._record_latency(2.0, "write")


_lat_threads = [threading.Thread(target=_hammer_lat, daemon=True)
                for _ in range(3)]
for _t in _lat_threads:
    _t.start()

_bad_count = 0        # read_count + write_count != count
_bad_group = 0        # 组间矛盾（max < min / 全部max < 读max）
_iterations = 30000
for _ in range(_iterations):
    _st = _lat_cli.get_latency_stats()
    if _st["read_count"] + _st["write_count"] != _st["count"]:
        _bad_count += 1
    if _st["read_max_ms"] < _st["read_min_ms"]:
        _bad_group += 1
    if _st["max_ms"] < _st["read_max_ms"]:
        _bad_group += 1

_stop_lat.set()
for _t in _lat_threads:
    _t.join(timeout=5)

check("并发读写时 count 口径自洽（read+write == count）",
      _bad_count == 0,
      f"{_iterations} 次调用中不一致 {_bad_count} 次")
check("并发读写时组间关系不矛盾（max >= min 等）",
      _bad_group == 0,
      f"{_iterations} 次调用中矛盾 {_bad_group} 次")

# --- 4.3 两个 deque 的快照必须来自**同一时刻** ---
#
# 【为什么这条能真正区分「有无锁」】
# get_latency_stats 要**分别** list() 两个 deque。
# 若这两次 list 之间夹进一次 append，两个数就来自不同时刻
# （例如 read_count + write_count 与 count 对不上）。
#
# 【构造方法 —— 把窗口撑到必然命中】
# 把读桶换成一个「迭代开始前先挂起」的探针：
#   · 快照线程进入 list(读桶) → 挂起
#   · 另一个线程在这期间完成一次 _record_latency（走真实路径，会拿锁）
#   · 放行快照
#
# 【有锁时】另一个线程的 _record_latency 要拿 _lat_lock，
# 而快照正持着锁 ⇒ 它**必须等** ⇒ 快照停在 append 之前 ⇒ 两个桶同刻。
# 【无锁时】append 立刻完成 ⇒ 读桶拿到新值、写桶还是旧值 ⇒ 不同刻。
class _GatedDeque:
    """迭代开始前挂起，等外部放行才继续 —— 用来撑开快照窗口。"""

    def __init__(self, inner):
        self._inner = inner
        self.entered = threading.Event()
        self.release = threading.Event()

    def append(self, v):
        return self._inner.append(v)

    def __iter__(self):
        self.entered.set()
        self.release.wait(timeout=5.0)
        return iter(self._inner)

    def __len__(self):
        return len(self._inner)


def _snapshot_append_race(lock_factory=None) -> dict:
    """跑一次「快照期间能否完成 append」的实验。

    【关键】必须调用**生产的** get_latency_stats()，
    不能在测试里复制它的快照逻辑 ——
    复制的话，测试自己持锁就等于替生产代码持了锁，
    于是「生产代码有没有加锁」根本观察不到差异
    （我第一版就踩了这个坑：去掉生产代码的锁，断言照样 PASS）。

    lock_factory：用来替换新建客户端的 _lat_lock
    （传 None = 用生产代码自己的锁；传 _NoOpLock = 模拟「没加锁」）。
    """
    cli = ModbusDeviceClient(profile=None)
    if lock_factory is not None:
        cli._lat_lock = lock_factory()
    cli._latencies_read.append(1.0)
    cli._latencies_write.append(2.0)

    gated = _GatedDeque(cli._latencies_read)
    cli._latencies_read = gated
    state = {"read_len": None, "write_len": None}

    def worker():
        gated.entered.wait(timeout=5.0)
        # 走**真实路径** —— _record_latency 会拿 _lat_lock
        cli._record_latency(99.0, "read")
        gated.release.set()

    th = threading.Thread(target=worker, daemon=True)
    th.start()

    st = cli.get_latency_stats()      # ← 生产的快照路径
    state["read_len"] = st["read_count"]
    state["write_len"] = st["write_count"]
    th.join(timeout=5)
    return state


_r_locked = _snapshot_append_race()

# 无锁对照：**临时把生产代码的快照锁换成空锁**再跑一次 ——
# 这样对照组走的是**真实的生产路径**（而不是测试里手写的快照逻辑）。
#
# 【为什么要这样绕】
# 我第一版在测试里手写快照逻辑（if locked: with cli._lat_lock: ...），
# 结果「去掉生产代码的锁」这个注入**抓不住** ——
# 因为测试自己持着锁，等于替生产代码持了锁，
# 于是「生产代码加没加锁」根本观察不到差异。
#
# 换成「临时把生产代码的锁换成空锁」后，
# 对照组与生产代码走**完全相同**的代码路径，差异只来自锁本身。
class _NoOpLock:
    """什么都不做的锁 —— 模拟「生产代码没加锁」。"""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_r_unlocked = _snapshot_append_race(lock_factory=_NoOpLock)

check("有锁时：快照期间 append 被挡住（两个桶严格同刻）",
      _r_locked["read_len"] == _r_locked["write_len"],
      f"read={_r_locked['read_len']} write={_r_locked['write_len']}")
check("对照：无锁时两个桶会不同刻（证明判据能区分有无锁）",
      _r_unlocked["read_len"] != _r_unlocked["write_len"],
      f"read={_r_unlocked['read_len']} write={_r_unlocked['write_len']}"
      f"（这正是加锁要消除的情况）")

# --- 4.4 互斥只需一方持锁即可成立 ---
#
# 【上一条反向验证的发现】
# 去掉**快照端**的锁后，断言没被抓住 ——
# 因为 append 端还有锁，append 依然会等，两桶仍然同刻。
# **这是逻辑正确的**（互斥只需一方），但说明测试只覆盖了一个方向。
#
# 【四种组合的正确期望】
#   快照有锁 + append 有锁 ⇒ 两桶同刻（生产代码的现状）
#   快照有锁 + append 无锁 ⇒ 两桶**不同刻**（append 不受任何锁约束）
#   快照无锁 + append 有锁 ⇒ 两桶同刻（append 自己排队）
#   快照无锁 + append 无锁 ⇒ 两桶不同刻
#
# 下面这条验证「快照有锁 + append 无锁」——
# 它说明：**光给快照加锁是不够的**，append 端也必须加锁。
# 这正是生产代码两端都加了锁的原因。
def _race_snapshot_locked_append_unlocked() -> dict:
    """快照端持锁、append 端不持锁时的快照结果。"""
    cli = ModbusDeviceClient(profile=None)
    cli._latencies_read.append(1.0)
    cli._latencies_write.append(2.0)
    gated = _GatedDeque(cli._latencies_read)
    cli._latencies_read = gated

    def worker():
        gated.entered.wait(timeout=5.0)
        # 绕过 append 端的锁（模拟「append 端没加锁」的缺陷）
        cli._latencies_read._inner.append(99.0)
        gated.release.set()

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    with cli._lat_lock:            # 快照端持锁
        rs = list(gated)
        ws = list(cli._latencies_write)
    th.join(timeout=5)
    return {"read_len": len(rs), "write_len": len(ws)}


_r_append_unlocked = _race_snapshot_locked_append_unlocked()
check("只给快照端加锁挡不住无锁 append（故两端都必须加锁）",
      _r_append_unlocked["read_len"] != _r_append_unlocked["write_len"],
      f"read={_r_append_unlocked['read_len']} "
      f"write={_r_append_unlocked['write_len']}"
      f"（无锁 append 穿过了快照的锁）")

# --- 4.5 快照端也必须有锁（覆盖另一个方向）---
#
# 【为什么上一条反向验证没抓住「去掉快照端锁」】
# 因为 append 端还有锁 ⇒ append 自己会排队 ⇒ 两桶仍然同刻。
# **这是逻辑正确的**（互斥只需一方），但它说明：
# 「只去掉快照端的锁」在 append 端有锁时**观察不到差异**。
#
# 那怎么验证「快照端必须有锁」？
# 构造：**append 端有锁、快照端无锁** ——
# 此时 append 会等锁（它自己排上队），但快照在等锁期间
# 已经读完了两个桶 ⇒ 两个桶来自不同时刻？
#
# 严格地说：append 端有锁时，append 完成后才会释放锁，
# 而快照端无锁 ⇒ 快照的两次 list 之间的 append **可以插进来**
# （append 端自己的锁与快照无关）。
# 所以「快照无锁 + append 有锁」也应当不同刻。
def _race_snapshot_unlocked_append_locked() -> dict:
    """快照端不持锁、append 端持锁时的快照结果。"""
    cli = ModbusDeviceClient(profile=None)
    cli._latencies_read.append(1.0)
    cli._latencies_write.append(2.0)
    gated = _GatedDeque(cli._latencies_read)
    cli._latencies_read = gated

    def worker():
        gated.entered.wait(timeout=5.0)
        # append 端**有锁**（走真实路径），但快照端没锁 ⇒ 插得进来
        with cli._lat_lock:
            cli._latencies_read._inner.append(99.0)
        gated.release.set()

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    # 快照端**不持锁**
    rs = list(gated)
    ws = list(cli._latencies_write)
    th.join(timeout=5)
    return {"read_len": len(rs), "write_len": len(ws)}


_r_snapshot_unlocked = _race_snapshot_unlocked_append_locked()
check("只给 append 端加锁也挡不住快照期间的写入（故两端都必须加锁）",
      _r_snapshot_unlocked["read_len"] != _r_snapshot_unlocked["write_len"],
      f"read={_r_snapshot_unlocked['read_len']} "
      f"write={_r_snapshot_unlocked['write_len']}"
      f"（无锁快照在 append 期间读到了两个桶）")


# ============================================================
# 汇总
# ============================================================
print()
print("=" * 62)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
if skipped:
    # 【2026-10-27】跳过的项单独列出，不计入 total、不影响退出码
    print(f"跳过 {len(skipped)} 项（环境缺失，非回归）：")
    for _n, _r in skipped:
        print(f"  - {_n}：{_r}")
print("全部通过" if passed == total else "存在失败项")
print("=" * 62)

sys.exit(0 if passed == total else 1)
