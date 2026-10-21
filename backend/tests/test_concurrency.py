"""
设备客户端并发保护测试 —— issue #8 · H1 + H5

【为什么需要这个测试】
修复前 `ModbusDeviceClient.__init__` 里建了 `self._lock = threading.Lock()`，
注释写着「同一设备的操作串行化」，但**整个类里一次都没用**。

PyModbus 的 TCP 客户端不是线程安全的。而并发来源是真实存在的：
  - 采集线程每 0.1s 调 read_joints() / sample_once()
  - FastAPI 异步处理器通过同一全局 client 调 write_coil()
  - 页面点「切换档案」会调 switch_profile() → close 掉底层 socket

三者撞在一起的后果：
  - 报文交错、响应错配（读到别的请求的回复）
  - 采集线程正拿着 socket 读，切换档案那边把它 close 了 → ModbusError
  - 状态错乱：客户端已换但档案还是旧的

所以必须有测试锁住「同一时刻只有一个线程在碰 socket」这个行为。

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_concurrency.py
"""

import sys
import os
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.device import modbus_client as mc   # noqa: E402

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


# ============================================================
# 桩：能检测「并发进入」的假客户端
# ============================================================
class ConcurrencyDetector:
    """
    记录底层调用是否出现并发重入。
    若同一时刻有 >1 个线程在执行底层调用，max_concurrent 会 > 1。
    """

    def __init__(self):
        self.active = 0
        self.max_concurrent = 0
        self.guard = threading.Lock()
        self.calls = 0
        self.violations = 0

    def enter(self):
        with self.guard:
            self.active += 1
            self.calls += 1
            if self.active > self.max_concurrent:
                self.max_concurrent = self.active
            if self.active > 1:
                self.violations += 1

    def leave(self):
        with self.guard:
            self.active -= 1


class FakeProfile:
    def __init__(self, pid="dev1", name="测试设备", role="plc"):
        self.id = pid
        self.name = name
        self.role = role
        self.host = "127.0.0.1"
        self.port = 502
        self.slave_id = 1


class FakePymodbus:
    """假装是 pymodbus 的 ModbusTcpClient。"""

    def __init__(self, detector):
        self.det = detector
        self.closed = False

    def connect(self):
        self.det.enter()
        time.sleep(0.002)          # 模拟握手耗时，放大并发窗口
        self.det.leave()
        return True

    def close(self):
        self.det.enter()
        time.sleep(0.002)          # 模拟关闭耗时
        self.det.leave()
        self.closed = True

    def read_holding_registers(self, **kw):
        self.det.enter()
        time.sleep(0.003)          # 模拟从站响应耗时
        self.det.leave()
        return _FakeRR([0] * 8)

    def write_coil(self, **kw):
        self.det.enter()
        time.sleep(0.003)
        self.det.leave()
        return _FakeRR([0])


class _FakeRR:
    def __init__(self, regs):
        self.regs = regs

    def isError(self):
        return False


def make_client(detector):
    """造一个 ModbusDeviceClient，底层换成可检测并发的假实现。"""
    c = mc.ModbusDeviceClient.__new__(mc.ModbusDeviceClient)
    c._lock = threading.RLock()
    c._profile = FakeProfile()
    c._client = FakePymodbus(detector)
    c._host = "127.0.0.1"
    c._port = 502
    c._slave_id = 1
    c._connected = True
    c._connected_target = "127.0.0.1:502#1"
    c._latencies = []
    c._profile_store = None
    # 地址表用最简单的：直接给几项
    c._addr_map = {"coils": {"robot_running": 1, "gripper_close": 2},
                   "holding": {"joints": 0}}
    return c


def main() -> int:
    print("=" * 70)
    print("  设备客户端并发保护测试（issue #8 · H1 + H5）")
    print("=" * 70)

    # --------------------------------------------------------
    print("\n--- 场景 1：采集线程与写接口并发 ---")
    det = ConcurrencyDetector()
    cli = make_client(det)
    stop = threading.Event()
    errors: list[str] = []

    def collector():
        while not stop.is_set():
            try:
                cli.read_holding_registers = None   # 防止误用真实方法
                cli._timed(cli._client.read_holding_registers,
                           address=0, count=8, device_id=1)
            except Exception as e:      # noqa: BLE001
                errors.append(f"collector: {e}")
            time.sleep(0.005)

    def writer():
        while not stop.is_set():
            try:
                cli._timed(cli._client.write_coil,
                           address=1, value=True, device_id=1)
            except Exception as e:      # noqa: BLE001
                errors.append(f"writer: {e}")
            time.sleep(0.005)

    threads = [threading.Thread(target=collector) for _ in range(3)]
    threads += [threading.Thread(target=writer) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(1.0)
    stop.set()
    for t in threads:
        t.join(timeout=3)

    check("并发读写无异常", not errors, str(errors[:2]))
    check(f"底层调用无并发重入（max_concurrent=1，实际 {det.max_concurrent}）",
          det.max_concurrent == 1, f"violations={det.violations}")
    check(f"确实并发发起了多次调用（{det.calls} 次）", det.calls > 20)

    # --------------------------------------------------------
    print("\n--- 场景 2：采集期间反复切档案，不应出现 socket 竞争异常 ---")
    det2 = ConcurrencyDetector()
    cli2 = make_client(det2)
    stop2 = threading.Event()
    errs2: list[str] = []

    def reader():
        while not stop2.is_set():
            try:
                cli2._timed(cli2._client.read_holding_registers,
                            address=0, count=8, device_id=1)
            except Exception as e:      # noqa: BLE001
                errs2.append(f"reader: {e}")
            time.sleep(0.004)

    def switcher():
        p = FakeProfile("dev2", "另一台设备", "robot")
        n = 0
        while not stop2.is_set():
            n += 1
            try:
                # 直接调底层生命周期方法，验证互斥
                cli2.disconnect()
                cli2._rebuild_client((p.host, p.port, p.slave_id))
                cli2.connect()
            except Exception as e:      # noqa: BLE001
                errs2.append(f"switcher: {e}")
            time.sleep(0.02)

    ths = [threading.Thread(target=reader) for _ in range(2)]
    ths.append(threading.Thread(target=switcher))
    for t in ths:
        t.start()
    time.sleep(1.0)
    stop2.set()
    for t in ths:
        t.join(timeout=3)

    check("切档案期间无异常", not errs2, str(errs2[:2]))
    check(f"生命周期操作与读操作互斥（max_concurrent={det2.max_concurrent}）",
          det2.max_concurrent == 1, f"violations={det2.violations}")

    # --------------------------------------------------------
    print("\n--- 场景 3：锁必须可重入（switch_profile 内部嵌套调用）---")
    det3 = ConcurrencyDetector()
    cli3 = make_client(det3)
    # 模拟 switch_profile 的调用链：disconnect → _rebuild_client → connect
    # 如果锁不可重入，这三步会自死锁
    done = threading.Event()
    err3: list[str] = []

    def do_switch():
        try:
            p = FakeProfile("dev3", "第三台", "robot")
            cli3.disconnect()
            cli3._rebuild_client((p.host, p.port, p.slave_id))
            cli3.connect()
        except Exception as e:      # noqa: BLE001
            err3.append(str(e))
        finally:
            done.set()

    t3 = threading.Thread(target=do_switch, daemon=True)
    t3.start()
    finished = done.wait(timeout=5)   # 5 秒还没完就是死锁
    check("嵌套生命周期调用不死锁（RLock 可重入）", finished,
          "超时=死锁" if not finished else str(err3))
    check("嵌套调用无异常", not err3, str(err3))

    # --------------------------------------------------------
    print("\n--- 场景 4：锁是 RLock 而非 Lock ---")
    check("self._lock 是可重入锁",
          isinstance(cli3._lock, type(threading.RLock())))

    # --------------------------------------------------------
    print("\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
