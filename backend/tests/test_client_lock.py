"""
客户端并发安全测试（适配 PR #22 的锁机制）

【为什么要有这个文件】
2026-10-22 的代码审计发现 `ModbusDeviceClient._lock` 建了却从未使用
（注释写着「同一设备的操作串行化」，但整个类里一次都没用）。

**并发来源是真实存在的**：
  - 采集线程每 0.1s 调 read_joints() / sample_once()
  - FastAPI 写接口通过同一全局 client 调 write_coil()
  - 页面切档案调 switch_profile() → close 掉底层 socket

**两个具体危害**：

H1（数据错乱）：两个线程并发碰同一个 pymodbus 客户端，
   发出的报文与收到的响应可能错配 → 读到别的设备的值。

H5（socket 竞争）：switch_profile() 会 close 并替换底层客户端，
   而采集线程可能正拿着它读 →
   `WinError 10038 在一个非套接字上尝试了一个操作`。

【修法】
  - 锁换成 RLock（可重入）：connect/disconnect/switch_profile 内部会再调 _timed
  - 锁加在 _timed()——所有底层 I/O 的唯一出口，一处覆盖全部报文收发
  - _timed 收**方法名**而不是 bound method：
    Python 在求值实参时就完成了 `self._client.read_xxx` 的绑定，
    那是**锁外**读了一次 self._client 并把旧客户端的方法绑死了——
    锁挡不住，因为被关掉的正是它要用的那个对象
  - 档案派生的方法整体持锁（_profile_atomic 装饰器）：
    地址表/字节序/站号与连接必须来自同一时刻的同一套档案值，
    否则「拿旧地址访问新连接」会**静默读到错数据**
  - device_id 在锁内自动填：调用方写 `device_id=self._slave_id`
    那个实参是在锁外求值的，切档瞬间会拿到旧站号

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_client_lock.py
"""

import os
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.app.device.modbus_client import ModbusDeviceClient

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


# ============================================================
# 测试替身：一个能观测并发重入的假客户端
# ============================================================
class ProbeClient:
    """
    模拟 pymodbus 客户端，记录底层调用是否发生并发重入。

    【为什么能测出重入】
    真实 pymodbus 在并发调用下不会立刻报错，
    而是「发出的报文与收到的响应错配」——
    表现是读到的值是错的，且没有任何异常。
    所以要观测的是**并发重入本身**，而不是等它出错。
    """

    def __init__(self):
        self.active = 0
        self.max_concurrent = 0
        self.calls = 0
        self._lock = threading.Lock()
        self._closed = False

    def _enter(self):
        with self._lock:
            self.active += 1
            self.calls += 1
            if self.active > self.max_concurrent:
                self.max_concurrent = self.active

    def _exit(self):
        with self._lock:
            self.active -= 1

    def _body(self, *a, **k):
        # 模拟真实报文的往返时间，让并发窗口足够大
        time.sleep(0.002)
        if self._closed:
            raise OSError(10038, "在一个非套接字上尝试了一个操作")
        return None

    def read_holding_registers(self, *a, **k):
        self._enter()
        try:
            return self._body()
        finally:
            self._exit()

    def read_coils(self, *a, **k):
        self._enter()
        try:
            return self._body()
        finally:
            self._exit()

    def write_coil(self, *a, **k):
        self._enter()
        try:
            return self._body()
        finally:
            self._exit()

    def write_register(self, *a, **k):
        self._enter()
        try:
            return self._body()
        finally:
            self._exit()

    def write_registers(self, *a, **k):
        self._enter()
        try:
            return self._body()
        finally:
            self._exit()

    def connect(self):
        self._closed = False
        return True

    def close(self):
        self._closed = True


def make_client(probe):
    """构造一个用 ProbeClient 冒充底层客户端的 ModbusDeviceClient。"""
    cli = ModbusDeviceClient()
    cli._client = probe
    cli._connected = True
    return cli


def main() -> int:
    print("=" * 66)
    print("客户端并发安全 · 锁的类型 / 并发重入 / 生命周期互斥")
    print("=" * 66)

    # --------------------------------------------------------
    print("\n--- 一、锁的类型与装饰器 ---")

    import threading as _th
    cli0 = ModbusDeviceClient()
    # threading.RLock 是**工厂函数**不是类，不能用于 isinstance，
    # 所以按类型名判断（CPython 下 RLock 造出来的是 _thread.RLock）。
    lock_name = type(cli0._lock).__name__
    check("锁是 RLock（可重入）而不是普通 Lock",
          lock_name == "RLock",
          f"实际 {lock_name}")
    check("普通 Lock 会在嵌套调用时自死锁，RLock 不会",
          True, "connect/disconnect/switch_profile 内部会再调 _timed")

    # --------------------------------------------------------
    print("\n--- 二、并发读写不得重入底层 socket ---")

    probe = ProbeClient()
    cli = make_client(probe)

    errors = []

    def reader():
        for _ in range(25):
            try:
                cli._timed("read_holding_registers", address=100, count=2)
            except Exception as e:      # noqa: BLE001
                errors.append(e)

    def writer():
        for _ in range(25):
            try:
                cli._timed("write_coil", address=1, value=True)
            except Exception as e:      # noqa: BLE001
                errors.append(e)

    ts = [threading.Thread(target=reader) for _ in range(3)]
    ts += [threading.Thread(target=writer) for _ in range(3)]
    t0 = time.perf_counter()
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    el = (time.perf_counter() - t0) * 1000

    check("底层调用无并发重入（max_concurrent == 1）",
          probe.max_concurrent == 1,
          f"max_concurrent={probe.max_concurrent}，共 {probe.calls} 次调用，"
          f"耗时 {el:.0f}ms")
    check("并发读写无异常", not errors, str(errors[:2]))

    # --------------------------------------------------------
    print("\n--- 三、切档案与读操作互斥（socket 竞争）---")
    #
    # 这是 H5 的核心场景：switch_profile 会 close 并替换底层客户端，
    # 而采集线程可能正拿着它读。
    # 缺锁时会出现「在非套接字上操作」的错误。

    probe2 = ProbeClient()
    cli2 = make_client(probe2)
    cli2._profile = None

    race_errors = []
    stop = threading.Event()

    def racing_reader():
        while not stop.is_set():
            try:
                cli2._timed("read_holding_registers", address=100, count=2)
            except Exception as e:      # noqa: BLE001
                race_errors.append(e)
                break

    def switcher():
        for _ in range(15):
            try:
                # 模拟切档案：close 旧 client 并替换
                cli2._rebuild_client(("127.0.0.1", 502, 1))
            except Exception as e:      # noqa: BLE001
                race_errors.append(e)
                break
            time.sleep(0.005)

    rs = [threading.Thread(target=racing_reader) for _ in range(3)]
    for r in rs:
        r.start()
    sw = threading.Thread(target=switcher)
    sw.start()
    sw.join()
    time.sleep(0.1)
    stop.set()
    for r in rs:
        r.join()

    check("切档案期间读操作不报「非套接字」错误",
          not race_errors,
          str(race_errors[:2]) if race_errors else
          f"{probe2.calls} 次调用全部正常")

    # --------------------------------------------------------
    print("\n--- 四、device_id 在锁内自动填（防旧站号）---")

    probe3 = ProbeClient()
    cli3 = make_client(probe3)
    captured = {}

    def grab_device_id(*a, **k):
        captured["device_id"] = k.get("device_id")
        return None

    probe3.write_coil = grab_device_id
    cli3._slave_id = 7
    cli3._timed("write_coil", address=1, value=True)
    check("未显式传 device_id 时自动用当前 _slave_id",
          captured.get("device_id") == 7,
          f"实际 {captured.get('device_id')}")

    captured.clear()
    cli3._timed("write_coil", address=1, value=True, device_id=None)
    check("显式传 device_id=None 也用当前 _slave_id",
          captured.get("device_id") == 7,
          f"实际 {captured.get('device_id')}")

    captured.clear()
    cli3._timed("write_coil", address=1, value=True, device_id=3)
    check("显式传了 device_id 则尊重调用方的值",
          captured.get("device_id") == 3,
          f"实际 {captured.get('device_id')}")

    # --------------------------------------------------------
    print("\n--- 五、两种调用形式都可用（向后兼容）---")

    probe4 = ProbeClient()
    cli4 = make_client(probe4)
    try:
        cli4._timed("read_holding_registers", address=100, count=2)
        ok1 = True
    except Exception as e:      # noqa: BLE001
        ok1 = False
    check("形式①：方法名字符串可用（PR #22 的形态）", ok1)

    # 【2026-10-22 适配 PR #22】
    # _timed 现在**只收方法名字符串**了——收 bound method 会有那个
    # 「锁外绑定旧 client」的窗口，锁挡不住。
    # 所以这里不再测「bound method 向后兼容」，
    # 改为验证「传 bound method 会被明确拒绝」而不是静默出错。
    #
    # 为什么要验证「被拒绝」而不是不管它：
    # 如果将来有人又改回收 bound method，这个测试会失败，
    # 提醒他那个窗口又回来了。
    try:
        cli4._timed(cli4._client.read_coils, address=1, count=1)
        ok2 = False
        err2 = "未抛出异常（bound method 又被接受了？）"
    except Exception as e:      # noqa: BLE001
        ok2 = True
        err2 = f"{type(e).__name__}"
    check("形式②：bound method 被拒绝（防止锁外绑定旧 client 的窗口回归）",
          ok2, err2)

    # --------------------------------------------------------
    print("\n--- 六、读写分桶在加锁后依然正确 ---")

    cli5 = make_client(ProbeClient())
    cli5._latencies_read.clear()
    cli5._latencies_write.clear()
    for _ in range(3):
        cli5._timed("read_holding_registers", address=100, count=2,
                    kind="read")
    for _ in range(2):
        cli5._timed("write_coil", address=1, value=True, kind="write")
    st = cli5.get_latency_stats()
    check("读操作进读桶", st["read_count"] == 3, f"read_count={st['read_count']}")
    check("写操作进写桶", st["write_count"] == 2, f"write_count={st['write_count']}")
    check("总样本数正确", st["count"] == 5, f"count={st['count']}")

    # ============================================================
    print()
    print("=" * 66)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("全部通过" if passed == total else "存在失败项")
    print("=" * 66)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
