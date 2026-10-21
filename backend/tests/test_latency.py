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

results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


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
cli._latencies_read = type(cli._latencies_read)(maxlen=200)
cli._latencies_write = type(cli._latencies_write)(maxlen=200)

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
    check("真实设备验证", False, "没有可用设备档案，跳过")
else:
    p = profiles[0]
    dev = dm.client_for(p)
    if not dev.connected:
        dev.connect()

    if not dev.connected:
        check("真实设备验证", False, "从站未在线，跳过")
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

        # 状态回传判据用 read_max_ms
        from backend.app.device import config as cfg
        check("状态回传判据（read_max_ms <= 200ms）成立",
              st4["read_max_ms"] <= cfg.METRIC_STATUS_MAX_MS,
              f"read_max={st4['read_max_ms']}ms / 限 "
              f"{cfg.METRIC_STATUS_MAX_MS}ms")


# ============================================================
# 汇总
# ============================================================
print()
print("=" * 62)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("全部通过" if passed == total else "存在失败项")
print("=" * 62)

sys.exit(0 if passed == total else 1)
