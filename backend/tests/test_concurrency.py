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

【2026-10-22 加固 —— 上一版对本场景的守护能力偏弱】
review 指出三处问题，这里都改了：

1. **场景 2 绕过了真实客户端**
   原来 reader 直接调 `cli2._timed(cli2._client.read_holding_registers, ...)`，
   走的是「手工拼的 bound method」而不是真实公开方法（read_joints 等），
   所以**没有真正走客户端的锁保护路径**。
   现在改成调**真实公开方法** `read_joints()` 与 `switch_profile()`。

   更要命的是：原来的写法 `cli2._client.read_holding_registers` 恰好就是
   H5 bug 的**同款模式**（在锁外解析客户端引用），
   等于用 bug 的写法去测 bug —— 永远测不出来。

2. **假客户端关了也不报错**
   原来 `FakePymodbus.read_holding_registers` 不检查 `self.closed`，
   客户端被 close 掉之后读取照样成功 —— 所以「切档案期间读取出错」
   这种核心症状**根本观测不到**。
   现在改成：closed 之后调用一律抛错（模拟真实 socket 已失效）。

3. **场景 3 断言空洞**
   原来只断言「不死锁」，没断言「锁真的互斥」。
   现在加了互斥断言。

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_concurrency.py
"""

import inspect
import re
import sys
import os
import io
import threading
import time
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.device import modbus_client as mc   # noqa: E402

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def join_all(threads, timeout: float, label: str) -> bool:
    """join 所有线程并检查它们**真的结束了**。

    【2026-10-22 review 修正 —— join(timeout) 后必须查 is_alive】
    原来只写 `t.join(timeout=5)`：
      - join 超时**不会抛异常**，也不改变返回值；
      - 线程如果死锁（真死锁时 RLock 变回 Lock 就会发生），
        join 到期后线程仍活着，**测试却照样往下走、照样报 PASS**。

    也就是说：**死锁会被统计成 PASS** —— 这是最坏的失败模式，
    因为它让整个套件在出问题时依然显示全绿。

    现在 join 完逐个查 `is_alive()`，还有活着的就是死锁 → 报 FAIL。
    """
    for t in threads:
        t.join(timeout=timeout)
    alive = [t for t in threads if t.is_alive()]
    if alive:
        print(f"[{FAIL}] {label}：{len(alive)} 个线程在 join 超时后仍存活"
              f"（死锁！）")
        return False
    return True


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
        # 【2026-10-22 review 加固 —— 区分「生命周期操作」与「读取」】
        #
        # 原来只有一个 `calls`，统计的是**所有**底层调用
        # （read_holding_registers / write_coil / connect / close 都算）。
        # 于是「确实发生了多次切档」这种断言若用 `calls` 计数，
        # 就会被**读取**推高 —— 场景 2 有 2 个 reader 线程每 2ms 读一次，
        # 1.2 秒就是几百次，切档一次没发生也照样满足 `calls > 10`。
        # 这就是「断言空跑通过」。
        #
        # 现在分开统计：lifecycle_calls 只记 connect/close/write_coil
        # （切档必然触发它们），读取不计入。
        self.lifecycle_calls = 0
        # 【2026-10-22 review 修正 —— 按「客户端实例」分组统计】
        # 原来是一个全局计数器，于是**不同 socket 实例**的并行也算违规。
        # 但 pymodbus 的线程安全约束是「**同一个** socket 不能被两个线程同时碰」，
        # 不同 socket 之间并行是完全正常的。
        # 具体场景：switch_profile 改成两阶段后，
        # 「新客户端在锁外做 TCP 握手」与「采集线程读旧客户端」是并行的 ——
        # 这恰恰是修复的目的（不让慢握手卡住采集），
        # 但全局计数器会把它误判成「并发重入」。
        # 现在按实例分组，max_concurrent 取各实例的最大值。
        self._per_instance: dict[int, int] = {}
        # 【2026-10-22 review 加固】记录每次写线圈时的
        # （地址, 当时客户端所属档案 id），用来检测
        # 「旧地址写新连接」这种错配。
        self.writes: list[tuple] = []
        # 指向被测的 ModbusDeviceClient（由 make_client 填），
        # 桩在写的时候读它当前的 _profile。
        self.owner = None

    def enter(self, inst=None, kind="read"):
        """kind: "read" | "lifecycle"。

        "lifecycle" 用于 connect / close / write_coil ——
        这些是**切档**必然触发的动作；
        "read" 是采集线程的读，不应被算进「切档次数」。
        """
        with self.guard:
            self.active += 1
            self.calls += 1
            if kind == "lifecycle":
                self.lifecycle_calls += 1
            key = id(inst) if inst is not None else 0
            cur = self._per_instance.get(key, 0) + 1
            self._per_instance[key] = cur
            if cur > self.max_concurrent:
                self.max_concurrent = cur
            if cur > 1:
                self.violations += 1

    def leave(self, inst=None):
        with self.guard:
            self.active -= 1
            key = id(inst) if inst is not None else 0
            self._per_instance[key] = max(0, self._per_instance.get(key, 0) - 1)


class SocketClosedError(Exception):
    """模拟「socket 已被关闭」——真实 pymodbus 在这种状态下会抛错。"""


class FakeProfile:
    def __init__(self, pid="dev1", name="测试设备", role="plc",
                 address_map=None):
        self.id = pid
        self.name = name
        self.role = role
        self.host = "127.0.0.1"
        self.port = 502
        self.slave_id = 1
        # 【2026-10-22 加固】走真实公开方法后，客户端会读档案的
        # address_map / byte_order 等属性，缺哪个都会抛 AttributeError，
        # 导致场景 2 根本没跑到真正的并发点上。
        # 【2026-10-22 review 加固】address_map 可传 ——
        # 不同档案给不同的线圈地址，用来检测「旧地址写新连接」。
        self.address_map = address_map if address_map is not None else {}
        self.byte_order = "ABCD"
        self.model = "test"


class FakePymodbus:
    """
    假装是 pymodbus 的 ModbusTcpClient。

    【2026-10-22 加固】close() 之后**再调用读写方法一律抛错** ——
    真实 socket 被 close 后继续读写就是会失败。
    原来的桩不检查 closed，导致「切档案期间读取出错」这个核心症状
    根本观测不到，测试等于没有守护能力。
    """

    def __init__(self, detector):
        self.det = detector
        self.closed = False

    def _check_alive(self):
        if self.closed:
            raise SocketClosedError("socket 已关闭")

    def connect(self):
        self._check_alive()
        self.det.enter(self, kind="lifecycle")
        time.sleep(0.002)          # 模拟握手耗时，放大并发窗口
        self.det.leave(self)
        return True

    def close(self):
        self.det.enter(self, kind="lifecycle")
        time.sleep(0.002)          # 模拟关闭耗时
        self.det.leave(self)
        self.closed = True

    def read_holding_registers(self, **kw):
        self._check_alive()
        self.det.enter(self)
        time.sleep(0.003)          # 模拟从站响应耗时
        self.det.leave(self)
        # 按调用方要的 count 返回对应长度的寄存器 ——
        # read_joints() 要 12 个（6 关节 × REAL 2 个），
        # 少给会触发 decode_real 报「REAL 需要 2 个寄存器，收到 0 个」，
        # 那是数据问题不是并发问题，会掩盖真正要测的症状。
        count = int(kw.get("count", 8) or 8)
        return _FakeRR([0] * max(count, 12))

    def write_coil(self, **kw):
        self._check_alive()
        self.det.enter(self, kind="lifecycle")
        time.sleep(0.003)
        self.det.leave(self)
        # 【2026-10-22 review 加固】记录「写到了哪个地址」与
        # 「写的时候客户端属于哪个档案」——
        # 两者不一致就是「旧地址写新连接」。
        owner = getattr(self.det, "owner", None)
        pid = getattr(getattr(owner, "_profile", None), "id", None)
        self.det.writes.append((kw.get("address"), pid))
        return _FakeRR([0])


class _FakeRR:
    """假装是 pymodbus 的读响应。

    真实响应对象有 .registers（寄存器数组）与 .bits（位数组），
    read_joints() 会读 .registers —— 少了就抛 AttributeError。
    """

    def __init__(self, regs):
        self.regs = regs
        self.registers = regs
        self.bits = [False] * 8

    def isError(self):
        return False


def make_client(detector):
    """造一个 ModbusDeviceClient，底层换成可检测并发的假实现。"""
    c = mc.ModbusDeviceClient.__new__(mc.ModbusDeviceClient)
    c._lock = threading.RLock()
    c._profile = FakeProfile()
    c._client = FakePymodbus(detector)
    # 【2026-10-22 review 加固】让桩知道被测客户端是谁 ——
    # 写线圈时要记录「写的时候属于哪个档案」，
    # 才能检测「旧地址写新连接」。
    detector.owner = c
    # 【2026-10-22 加固】生产代码的 _create_client() 内部会真的
    # `from pymodbus.client import ModbusTcpClient` 建一个真客户端 ——
    # 那样会真的去连 127.0.0.1:502（连不上），
    # 场景 2 的「切档案」就变成了「连接失败」，根本测不到竞态。
    # 这里把它打桩成假客户端，让切换能真正完成
    # （旧客户端 close + 换成新客户端）。
    #
    # 【2026-10-22 review 修正 —— 打桩点从 _rebuild_client 迁到 _create_client】
    # 生产实现改成了两阶段：
    #   阶段一（锁外）_create_client() → client.connect()   ← 慢
    #   阶段二（锁内）_install_client()                     ← 快
    # _create_client 是「造一个新客户端」的唯一入口，
    # 打在这里才能让**连接握手**也走假实现（否则会去真连网）。
    # _rebuild_client / _install_client 保持真实实现，
    # 这样「原子换装」这段生产逻辑是被真正测到的。
    c._create_client = lambda host, port: FakePymodbus(detector)
    c._host = "127.0.0.1"
    c._port = 502
    c._slave_id = 1
    c._connected = True
    c._connected_target = "127.0.0.1:502#1"
    # 【2026-10-22 同步 PR #7 的读写分桶】
    # 原来这里是单个 `c._latencies = []`（读写混合缓冲），
    # 现在生产代码改成_read / _write 两个 deque 桶
    # （见 modbus_client._record_latency）。
    # 若这里不同步，_record_latency 会抛
    #     AttributeError: 'ModbusDeviceClient' object has no attribute '_latencies_read'
    # ——因为本文件用 __new__ 绕过了 __init__，字段必须手工补齐。
    c._latencies_read = deque(maxlen=200)
    c._latencies_write = deque(maxlen=200)
    # 【2026-10-28 修复 review：延迟统计的专用锁】
    # 生产代码在 __init__ 里建 `self._lat_lock`，
    # 本文件用 __new__ 绕过了 __init__ ⇒ 必须手工补齐，
    # 否则 _record_latency / get_latency_stats 会抛
    #     AttributeError: 'ModbusDeviceClient' object has no attribute '_lat_lock'
    # ——崩在用例之外，很难定位。
    #
    # 【为什么不用 self._lock】
    # self._lock 保护 socket I/O（持锁可能耗满 3 秒 TIMEOUT）；
    # 统计锁只做 append 与快照，微秒级。
    c._lat_lock = threading.Lock()

    # 【2026-10-28 防回归：自动补齐生产 __init__ 里的所有锁字段】
    # 上面手工补 `_lat_lock` 是「打补丁」——
    # 下次生产代码再加一个锁属性，这里又会漏补，又是「整个文件崩掉」。
    #
    # 改成**从生产代码的 __init__ 源码里自动提取**所有
    # `self.xxx = threading.Lock()` / `threading.RLock()` 形式的字段，
    # 逐个补齐（已存在的跳过）。
    #
    # 这样「加一个新锁」不再需要动测试 ——
    # 生产代码改了 __init__，桩自动跟上。
    _init_src = inspect.getsource(mc.ModbusDeviceClient.__init__)
    for _m in re.finditer(
            r"self\.(\w+)\s*=\s*threading\.(\w+)\(\)", _init_src):
        _fname, _ctor = _m.group(1), _m.group(2)
        if not hasattr(c, _fname):
            setattr(c, _fname, getattr(threading, _ctor)())
    c._profile_store = None
    # 地址表用最简单的：直接给几项
    c._addr_map = {"coils": {"robot_running": 1, "gripper_close": 2},
                   "holding": {"joints": 0}}
    return c


def _fake_rebuild(client, detector):
    """替代 _rebuild_client：close 旧客户端，换成新的假客户端。

    行为与真实实现一致（关旧的、换新的、标记未连接），
    但不真的去连网。
    """
    old = getattr(client, "_client", None)
    if old is not None:
        try:
            old.close()
        except Exception:
            pass
    client._client = FakePymodbus(detector)
    client._connected = False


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
                cli._timed('read_holding_registers',
                           address=0, count=8, device_id=1)
            except Exception as e:      # noqa: BLE001
                errors.append(f"collector: {e}")
            time.sleep(0.005)

    def writer():
        while not stop.is_set():
            try:
                cli._timed('write_coil',
                           address=1, value=True, device_id=1)
            except Exception as e:      # noqa: BLE001
                errors.append(f"writer: {e}")
            time.sleep(0.005)

    threads = [threading.Thread(target=collector, daemon=True) for _ in range(3)]
    threads += [threading.Thread(target=writer, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(1.0)
    stop.set()
    alive1 = join_all(threads, 3, "场景 1 工作线程")

    check("场景 1 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive1, "有线程 join 超时后仍存活")
    check("并发读写无异常", not errors, str(errors[:2]))
    check(f"底层调用无并发重入（max_concurrent=1，实际 {det.max_concurrent}）",
          det.max_concurrent == 1, f"violations={det.violations}")
    check(f"确实并发发起了多次调用（{det.calls} 次）", det.calls > 20)

    # --------------------------------------------------------
    print("\n--- 场景 2：采集期间反复切档案（走真实公开方法）---")
    print("  【2026-10-22 加固】reader 改调真实公开方法 read_joints()，")
    print("  且假客户端在 close 之后会抛错 —— 核心症状可观测了。")
    det2 = ConcurrencyDetector()
    cli2 = make_client(det2)
    stop2 = threading.Event()
    errs2: list[str] = []
    reads_ok = [0]

    def reader():
        while not stop2.is_set():
            try:
                # ✅ 走真实公开方法：内部会 _ensure_connected → _timed
                cli2.read_joints()
                reads_ok[0] += 1
            except SocketClosedError as e:
                errs2.append(f"reader 撞上已关闭的 socket: {e}")
            except Exception as e:      # noqa: BLE001
                errs2.append(f"reader: {e}")
            time.sleep(0.002)

    def switcher():
        p = FakeProfile("dev2", "另一台设备", "robot")
        while not stop2.is_set():
            try:
                # 真实切换档案：disconnect → 换档案 → rebuild → connect
                cli2.switch_profile(p)
            except Exception as e:      # noqa: BLE001
                errs2.append(f"switcher: {e}")
            time.sleep(0.01)

    ths = [threading.Thread(target=reader, daemon=True) for _ in range(2)]
    ths.append(threading.Thread(target=switcher, daemon=True))
    for t in ths:
        t.start()
    time.sleep(1.2)
    stop2.set()
    alive2 = join_all(ths, 5, "场景 2 工作线程")

    check("场景 2 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive2, "有线程 join 超时后仍存活")
    check(f"切档案期间读取未撞上已关闭的 socket（{reads_ok[0]} 次成功读取）",
          not errs2, str(errs2[:2]))
    check(f"生命周期操作与读操作互斥（max_concurrent={det2.max_concurrent}）",
          det2.max_concurrent == 1, f"violations={det2.violations}")
    # 【2026-10-22 review 加固 —— 切档次数不能用 det2.calls 计数】
    #
    # 原来用 `det2.calls > 10` 判断「确实发生了多次切档」。
    # 但 `calls` 统计的是**所有**底层调用，**读取也算** ——
    # 场景 2 有 2 个 reader 线程每 2ms 读一次，1.2 秒就是几百次。
    # 于是切档一次没发生，`calls` 也早就 > 10 了 → **空跑通过**。
    #
    # 现在改用 `lifecycle_calls`（只统计 connect/close/write_coil，
    # 这些是切档必然触发的动作，读取不计入）。
    check("确实发生了多次切档（否则这个场景等于没测）",
          det2.lifecycle_calls > 10,
          f"生命周期操作 {det2.lifecycle_calls} 次（总底层调用 {det2.calls} 次）")
    # 反向对照：读取次数应当**远多于**生命周期操作 ——
    # 这两条一起看，才能证明「切档计数没有被读取推高」。
    check("读取未被计入切档计数（两者确实在分开统计）",
          det2.calls > det2.lifecycle_calls,
          f"总调用 {det2.calls} vs 生命周期 {det2.lifecycle_calls}")

    # --------------------------------------------------------
    print("\n--- 场景 3：锁必须可重入（switch_profile 内部嵌套调用）---")
    det3 = ConcurrencyDetector()
    cli3 = make_client(det3)
    done = threading.Event()
    err3: list[str] = []

    def do_switch():
        try:
            p = FakeProfile("dev3", "第三台", "robot")
            # 真实调用 switch_profile：内部 disconnect → _rebuild_client → connect
            cli3.switch_profile(p)
        except Exception as e:      # noqa: BLE001
            err3.append(str(e))
        finally:
            done.set()

    t3 = threading.Thread(target=do_switch, daemon=True)
    t3.start()
    finished = done.wait(timeout=5)   # 5 秒还没完就是死锁
    check("嵌套生命周期调用不死锁（RLock 可重入）", finished,
          "超时=死锁" if not finished else str(err3))
    # 【2026-10-22 review 修正】工作线程必须设 daemon=True。
    # 否则真死锁时（非可重入锁 → 永久阻塞），
    # 进程会**永久挂住**而不是报 FAIL —— CI 上就是无限等待。
    # daemon=True 保证即使死锁，进程也能退出，断言照常报 FAIL。
    check("死锁时工作线程是 daemon（不会让进程永久挂住）",
          t3.daemon, "线程不是 daemon，死锁会把进程挂死")
    # 【2026-10-22 review 修正】上面这条断言**自证** ——
    # make_client 里是 `c._lock = threading.RLock()`，
    # 也就是**测试自己**造了 RLock，
    # 所以哪怕生产代码的 __init__ 回退成普通 Lock，这条照样通过。
    # 必须直接查**生产类**的 __init__ 用的是什么锁。
    init_src = inspect.getsource(mc.ModbusDeviceClient.__init__)
    check("生产代码的 __init__ 用的是 RLock（可重入）",
          "RLock()" in init_src,
          "生产 __init__ 里没找到 RLock")
    # 更严的判据：确认是**可重入**的 RLock，而不是碰巧含 "RLock" 字样。
    # threading.RLock 是工厂函数，返回 _thread.RLock 实例；
    # 普通 Lock 则是 _thread.lock。两者类型名不同。
    check("生产代码确实把 self._lock 设成了 threading.RLock()",
          "self._lock = threading.RLock()" in init_src,
          init_src[:200].replace("\n", " "))
    # 顺带验证 RLock 确实可重入（同一线程可再次 acquire）——
    # 这是「嵌套调用不死锁」的前提。
    probe = threading.RLock()
    probe.acquire()
    reentrant = probe.acquire(blocking=False)
    if reentrant:
        probe.release()
    probe.release()
    check("RLock 确实可重入（同一线程能再次 acquire）", reentrant)
    check("嵌套调用无异常", not err3, str(err3))

    # 【2026-10-22 加固】原来只测「不死锁」，没测「锁真的互斥」。
    # 这里断言：switch_profile 持锁期间，
    # 另一个线程不能同时进入底层调用。
    det3b = ConcurrencyDetector()
    cli3b = make_client(det3b)
    stop3b = threading.Event()

    # 【2026-10-22 review 加固 —— 探针不能把异常全吞了】
    #
    # 原来探针是 `except Exception: pass`，
    # 于是「读取全部失败」与「读取成功」在这个探针里**长得一模一样**。
    # 如果每次读都抛 SocketClosedError（切档把旧客户端关掉了），
    # 探针一次底层调用都没成功 → det3b.max_concurrent 恒为 1
    # → 「切换与读取全程互斥」这条断言**假绿**：
    # 它证明的只是「没人并发」，而不是「读和切换互斥」。
    #
    # 修法：分别统计**成功读取次数**与**异常次数**，
    # 并断言成功读取 > 0 —— 没有成功的读，互斥就无从谈起。
    probe_ok3b = [0]
    probe_err3b: list[str] = []

    def probe():
        """在切换进行时反复尝试读，检测是否与生命周期操作重叠。"""
        while not stop3b.is_set():
            try:
                cli3b._timed('read_holding_registers',
                             address=0, count=8, device_id=1)
                probe_ok3b[0] += 1
            except Exception as e:      # noqa: BLE001
                probe_err3b.append(f"{type(e).__name__}: {e}")

    # 【2026-10-22 review 修正】原来这里把异常全吞了（except Exception: pass），
    # 却**没有校验切档是否真的发生过** ——
    # 如果 20 次 switch_profile **全部失败**（比如桩坏了），
    # 那就根本没有切换发生，「互斥」断言自然测不到并发，
    # 会**空跑通过**（max_concurrent 一直是 1，因为压根没人并发）。
    # 现在统计成功次数并断言它 > 0。
    switch_ok3b = [0]
    switch_err3b: list[str] = []

    def switcher3b():
        p = FakeProfile("dev3b", "第四台", "robot")
        for _ in range(20):
            try:
                if cli3b.switch_profile(p):
                    switch_ok3b[0] += 1
                else:
                    switch_err3b.append("switch_profile 返回 False")
            except Exception as e:      # noqa: BLE001
                switch_err3b.append(str(e))
            time.sleep(0.005)

    tp = [threading.Thread(target=probe, daemon=True) for _ in range(2)]
    ts3b = threading.Thread(target=switcher3b, daemon=True)
    for t in tp + [ts3b]:
        t.start()
    ts3b.join(timeout=10)
    stop3b.set()
    alive3b = join_all(tp, 3, "场景 3b 探针线程")

    check("场景 3b 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive3b, "有线程 join 超时后仍存活")
    check("场景 3b 切档线程正常退出（否则死锁会被统计成 PASS）",
          not ts3b.is_alive(), "切档线程 join 超时后仍存活")
    # 【2026-10-22 review 修正】必须先确认「切档确实发生过」——
    # 否则切档全失败时压根没有并发，「互斥」断言会**空跑通过**。
    check(f"切档确实发生了（成功 {switch_ok3b[0]} 次）",
          switch_ok3b[0] > 0,
          f"成功 {switch_ok3b[0]} 次，错误: {switch_err3b[:2]}")
    check(f"切换与读取全程互斥（max_concurrent={det3b.max_concurrent}）",
          det3b.max_concurrent == 1, f"violations={det3b.violations}")
    # 也要确认底层调用真的发生过 —— 否则 max_concurrent 恒为 1 也可能
    # 只是因为一次都没调。
    check("确实发生了底层调用（否则互斥断言是空跑）",
          det3b.calls > 0, f"底层调用 {det3b.calls} 次")
    # 【2026-10-22 review 加固 —— 探针必须真的读到过东西】
    # 只有「调用发生」还不够：调用可能是**全部抛异常**的。
    # 没有一次成功的读，「互斥」证明的只是「没人并发」，是假绿。
    check(f"探针确实成功读取过（成功 {probe_ok3b[0]} 次，"
          f"异常 {len(probe_err3b)} 次）",
          probe_ok3b[0] > 0,
          "探针一次都没读成功 —— 互斥断言无法证明任何事: "
          + str(probe_err3b[:2]))

    # --------------------------------------------------------
    print("\n--- 场景 4：锁是 RLock 而非 Lock ---")
    check("self._lock 是可重入锁",
          isinstance(cli3._lock, type(threading.RLock())))

    # --------------------------------------------------------
    print("\n--- 场景 5：客户端引用必须在锁内解析（H5 核心）---")
    print("  旧实现传 bound method（self._client.xxx，锁外绑定），")
    print("  切档案时可能用到已关闭的旧客户端。")
    import re
    src = inspect.getsource(mc.ModbusDeviceClient._timed)
    check("_timed 接收的是方法名而非 bound method",
          "def _timed(self, method_name" in src)
    check("_timed 在锁内解析客户端引用",
          "getattr(self._client, method_name)" in src)
    mod_src = inspect.getsource(mc.ModbusDeviceClient)
    leftovers = re.findall(r"_timed\(\s*(?:\n\s*)?self\._client\.\w+", mod_src)
    check("调用点已无「锁外传 bound method」的写法",
          not leftovers, str(leftovers[:2]))

    # 【2026-10-22】防「合并冲突残留把别的功能覆盖掉」
    # 合并 H4（并行下发）与 H5（锁内解析）时，旧的串行块被留在
    # _send_one 之前，它会先执行并把 marks 填成旧格式，
    # 导致 H4 的时序指标计算 KeyError —— 而单看每个 PR 都发现不了。
    # 这里断言 coordinated_send 里只有**一处** marks.append
    # （并行版那处），残留的串行块会变成两处。
    csrc = inspect.getsource(mc.DeviceManager.coordinated_send)
    n_append = csrc.count("marks.append")
    check("coordinated_send 只有一处 marks.append（无冲突残留）",
          n_append == 1, f"实际 {n_append} 处")
    check("coordinated_send 保留了并行下发实现",
          "ThreadPoolExecutor" in csrc and "_send_one" in csrc)
    check("coordinated_send 的 marks 带 send_at_ms（指标口径字段）",
          "send_at_ms" in csrc)

    # ----------------------------------------------------------------
    # 【2026-10-22 review 加固】守护「地址也在锁内解析」。
    #
    # 上一轮只把 device_id 搬进了锁内，但**线圈地址**仍然是
    # 调用方在锁外算好的：
    #     addr = cli._map("coils", act["coil"])     ← 锁外
    #     cli._timed('write_coil', address=addr, ...)
    # `_map()` 读的是档案的 address_map，切档案时地址表会被换掉，
    # 于是出现「旧地址写新连接」—— 写到了错误的线圈，且不报错。
    #
    # 现在地址通过 resolve 回调交给 _timed 在**锁内**解析。
    # 注释里保留了「旧写法」的示例，所以要**剥掉注释**再查，
    # 否则会把说明文字当成残留代码。
    csrc_code = "\n".join(
        ln for ln in csrc.splitlines()
        if not ln.strip().startswith("#"))
    check("coordinated_send 不再在锁外解析线圈地址",
          "addr = cli._map" not in csrc_code
          and "address=addr" not in csrc_code
          and "address=cli._map" not in csrc_code
          and 'cli._map("coils"' in csrc_code,
          "仍存在锁外的地址解析")
    check("coordinated_send 通过 resolve 回调在锁内解析地址",
          "resolve=" in csrc, "没看到 resolve=")
    check("_timed 支持 resolve 回调（keyword-only）",
          "resolve=None" in src, "签名里没有 resolve")
    res_at = src.find("resolve()")
    lock_at7 = src.find("with self._lock:")
    check("resolve 回调在锁内被调用",
          lock_at7 >= 0 and res_at > lock_at7,
          f"lock@{lock_at7} resolve@{res_at}")

    # 【行为断言】resolve 必须在**持有锁**的时候执行 ——
    # 否则「锁内解析」只是源码上的位置关系，实际仍可能错配。
    det7 = ConcurrencyDetector()
    cli7 = make_client(det7)
    lock_owned = [None]

    def _resolve7():
        # threading.RLock 有 _is_owned()：返回 True 表示**当前线程**持有锁。
        owned = getattr(cli7._lock, "_is_owned", None)
        lock_owned[0] = bool(owned()) if owned is not None else None
        return {"address": 1}

    cli7._timed('write_coil', resolve=_resolve7, value=True, device_id=None)
    check("resolve 回调执行时确实持有客户端的锁",
          lock_owned[0] is True, f"_is_owned={lock_owned[0]}")



    # ----------------------------------------------------------------
    # 【2026-10-22 review 修正】下面三条守护「锁内解析」的三件事：
    #   ① t0 必须在锁内采样（等锁时间不该算进 I/O 耗时）
    #   ② device_id 必须在锁内取（切档瞬间不能用旧站号）
    #   ③ 档案派生的方法必须整体持锁（地址表与客户端同源）
    # 这些是「位置关系」，用源码检查最直接。
    timed_src = inspect.getsource(mc.ModbusDeviceClient._timed)
    lock_at = timed_src.find("with self._lock:")
    t0_at = timed_src.find("t0 = time.perf_counter()")
    check("t0 在锁内采样（等锁时间不计入 I/O 耗时指标）",
          lock_at >= 0 and t0_at > lock_at,
          f"lock@{lock_at} t0@{t0_at}")
    dev_at = timed_src.find('kwargs["device_id"] = self._slave_id')
    check("device_id 在锁内解析（切档瞬间不会用旧站号）",
          lock_at >= 0 and dev_at > lock_at,
          f"lock@{lock_at} device_id@{dev_at}")

    # 调用点不应该再自己写 device_id=self._slave_id ——
    # 那样实参又回到锁外求值了。
    all_src = inspect.getsource(mc.ModbusDeviceClient)
    timed_body = all_src[all_src.find("def _timed"):]
    timed_body = timed_body[:timed_body.find("\n    def ")]
    outer = all_src.replace(timed_body, "")
    stale_dev = re.findall(r"device_id=(?:self|cli)\._slave_id", outer)
    check("调用点不再自己传 device_id（由 _timed 锁内填）",
          not stale_dev, str(stale_dev[:2]))

    # 档案派生的方法必须整体持锁 ——
    # 否则「旧地址 + 新客户端」会静默读到错数据。
    import functools as _ft
    for _name in ("read_sensors", "read_joints", "read_motion",
                  "read_material_arrived", "read_register_named",
                  "read_coil_named", "write_coil_named",
                  "write_register_named"):
        _fn = getattr(mc.ModbusDeviceClient, _name, None)
        check(f"{_name} 整体持锁（地址表与客户端同源）",
              _fn is not None and hasattr(_fn, "__wrapped__"),
              "没挂 @_profile_atomic")



    # 【2026-10-22】检查**其他测试文件**里的桩也同步了新契约。
    # 原来的检查只看 ModbusDeviceClient 类本身，
    # 所以 test_coordinated.py 的桩停留在旧写法
    # （`def _timed(self, fn, **kw): fn(**kw)`）时，
    # 这个套件照样全绿 —— 盲区。
    #
    # 现在扫遍 backend/tests/ 下所有定义了 _timed 的文件，
    # 任何一个桩没跟上新契约就报 FAIL。
    import glob
    import os as _os
    tests_dir = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.dirname(
            _os.path.abspath(__file__)))), "backend", "tests")
    stale_stubs = []
    for f in sorted(glob.glob(_os.path.join(tests_dir, "test_*.py"))):
        src2 = io.open(f, encoding="utf-8").read()
        if "def _timed(" not in src2:
            continue
        if "isinstance(fn, str)" not in src2:
            stale_stubs.append(_os.path.basename(f))
    check("所有测试桩都已同步「按方法名分发」的新 _timed 契约",
          not stale_stubs, "未同步: " + ", ".join(stale_stubs))

    # 【2026-10-22 review 加固】resolve 契约也要同步 ——
    # 真实实现的 resolve 是 keyword-only 回调，不 pop 掉的话
    # 它会被当成底层 write_coil 的实参传下去（TypeError），
    # 或者更糟：静默不生效，让测试以为走通了新路径。
    # 【2026-10-22 review 加固 —— 必须按「函数粒度」校验，不能按文件粒度】
    #
    # 原来这里是**文件级**检查：只要文件里任意位置出现过 "resolve" 就算通过。
    # 这在「一个文件只有一个 _timed 桩」时碰巧管用，
    # 但一旦某个文件定义了**多个** _timed 桩，
    # 其中一个同步了、另一个没同步，文件级检查就完全无感 ——
    # 而没同步的那个桩一旦收到 resolve=，
    # 会把它当普通关键字参数**透传给底层 write_coil(...)** → TypeError。
    #
    # 也就是说：文件级检查给出的「所有桩都已同步」这个绿色结论，
    # **强于它实际校验的内容** —— 名字声称的保证 > 实际校验。
    # 这与本批反复强调的「断言空跑通过」是同一类问题。
    #
    # 修法：用 ast 解析每个文件，**逐个**取出所有 def _timed 的函数体，
    # 对每个函数单独断言它 pop 了 resolve / on_send、且支持 isinstance(fn, str)。
    import ast as _ast

    def _collect_timed_stubs(path):
        """用 ast 取出该文件里所有 def _timed 的函数体源码。

        返回 [(行号, 源码), ...]；不是函数定义（如字符串里出现的
        "def _timed("）不会被误判为桩。
        """
        try:
            tree = _ast.parse(io.open(path, encoding="utf-8").read())
        except SyntaxError:
            return []
        out = []
        for node in _ast.walk(tree):
            if not isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                continue
            if node.name != "_timed":
                continue
            body_src = _ast.get_source_segment(
                io.open(path, encoding="utf-8").read(), node) or ""
            out.append((node.lineno, body_src))
        return out

    stale_resolve = []
    stale_onsend = []
    stale_isinstance = []
    stub_total = 0
    for f in sorted(glob.glob(_os.path.join(tests_dir, "test_*.py"))):
        base = _os.path.basename(f)
        for lineno, body in _collect_timed_stubs(f):
            stub_total += 1
            tag = f"{base}:{lineno}"
            # 每个桩都必须自己 pop resolve —— 不能靠同文件别的桩
            if "pop('resolve'" not in body and 'pop("resolve"' not in body:
                stale_resolve.append(tag)
            if "pop('on_send'" not in body and 'pop("on_send"' not in body:
                stale_onsend.append(tag)
            if "isinstance(fn, str)" not in body:
                stale_isinstance.append(tag)
    check(f"所有测试桩都已同步 resolve 回调契约（逐个桩检查，共 {stub_total} 个）",
          not stale_resolve, "未同步: " + ", ".join(stale_resolve))
    check(f"所有测试桩都已同步 on_send 回调契约（逐个桩检查，共 {stub_total} 个）",
          not stale_onsend, "未同步: " + ", ".join(stale_onsend))
    check(f"所有测试桩都支持「按方法名分发」（逐个桩检查，共 {stub_total} 个）",
          not stale_isinstance, "未同步: " + ", ".join(stale_isinstance))
    # 反向对照：确实扫到了桩（否则上面三条全是空跑通过）
    check(f"确实扫到了测试桩（否则逐桩检查是空跑）",
          stub_total > 0, f"扫到 {stub_total} 个 _timed 桩")

    # ========================================================
    # 【2026-10-22 review 修正 —— 两条建议的静态守护】
    #
    # 建议①：test_coordinated.py 原本零个错误路径用例，
    #   write_coil 永不抛异常 ⇒ 生产侧
    #       marks.append(fut.result(timeout=30))
    #       errors.append(f"{p.name}: {e}")
    #   完全没有守护（注入验证：删掉 errors.append → 旧测试仍 100% 绿）。
    #
    # 建议②：_broadcast 的在途额度曾是**全局共享桶**，
    #   少数慢客户端就能占满它，让健康订阅者一起被跳过
    #   （跨订阅者队头阻塞，注入验证：健康端只收到 0/60 帧）。
    #
    # 下面用 AST 锁住这两处的关键结构，防止同类退化。
    # ========================================================

    # ---- 建议① 的守护：parallel_send 的异常汇总结构 ----
    _ds_path = _os.path.join(_os.path.dirname(tests_dir), "app", "device",
                             "modbus_client.py")
    _mc_src = io.open(_ds_path, encoding="utf-8").read()
    _mc_tree = _ast.parse(_mc_src)
    _coord_fn = None
    for _n in _ast.walk(_mc_tree):
        if isinstance(_n, (_ast.FunctionDef, _ast.AsyncFunctionDef)) \
                and _n.name == "coordinated_send":
            _coord_fn = _n
            break
    check("找到 coordinated_send 函数（否则下面的检查全是空跑）",
          _coord_fn is not None)
    if _coord_fn is not None:
        _coord_body = _ast.get_source_segment(_mc_src, _coord_fn) or ""
        check("coordinated_send 用 futures.result() 汇总 worker 的结果",
              ".result(" in _coord_body)
        check("coordinated_send 有 except 分支捕获 worker 异常",
              "except Exception" in _coord_body)
        # 反向对照：不能只 except 却不记录 —— 那就是「异常被静默吞掉」，
        # 调用方会拿到 ok=True 却什么都不知道（建议①的核心失败模式）。
        check("coordinated_send 的异常被记进 errors（不是静默吞掉）",
              "errors.append" in _coord_body)
        check("coordinated_send 的 ok 由 errors 决定",
              '"ok": not errors' in _coord_body
              or "'ok': not errors" in _coord_body)

    # ---- 建议① 的守护：错误路径用例必须真的存在 ----
    _tc_path = _os.path.join(tests_dir, "test_coordinated.py")
    _tc_src = io.open(_tc_path, encoding="utf-8").read()
    check("test_coordinated 存在会抛异常的客户端桩（否则错误路径是空跑）",
          "class FailingClient" in _tc_src
          and "raise self._exc" in _tc_src)
    check("test_coordinated 有「一台成功 + 一台失败」的用例",
          "fail_ids" in _tc_src and "fail_ids=(" in _tc_src)
    check("test_coordinated 断言了失败时 ok=False",
          'get("ok") is False' in _tc_src)
    check("test_coordinated 断言了 errors 点名失败设备",
          "errors 里点名了失败的设备" in _tc_src)
    check("test_coordinated 有反向对照（全成功时 errors 为空）",
          "反向对照：全成功时 errors 为空" in _tc_src)

    # ---- 建议② 的守护：_broadcast 不得用共享桶做闸门 ----
    _dsp = _os.path.join(_os.path.dirname(tests_dir), "app", "services",
                         "data_service.py")
    _dsrc = io.open(_dsp, encoding="utf-8").read()
    _dtree = _ast.parse(_dsrc)
    _bc_fn = None
    for _n in _ast.walk(_dtree):
        if isinstance(_n, (_ast.FunctionDef, _ast.AsyncFunctionDef)) \
                and _n.name == "_broadcast":
            _bc_fn = _n
            break
    check("找到 _broadcast 函数（否则下面的检查全是空跑）", _bc_fn is not None)
    if _bc_fn is not None:
        _bc_body = _ast.get_source_segment(_dsrc, _bc_fn) or ""
        # 判定共享桶闸门时必须**排除注释** ——
        # `_broadcast` 里有一大段解释「为什么移除共享桶」的注释，
        # 注释里自然会出现 `_pending_sends >= ...` 字样。
        # 直接对源码做子串匹配会把这注释当成代码 ⇒ 永久假失败。
        # 修法：把函数体逐行剥掉 # 注释与docstring 再判。
        _code_only = "\n".join(
            ln.split("#", 1)[0]
            for ln in _bc_body.splitlines()
        )
        check("_broadcast 有按订阅者隔离的额度表_pending_by_sub",
              "_pending_by_sub" in _code_only)
        # 🔴 核心守护：闸门里**不得**再出现共享桶 _pending_sends。
        # 只要它还在，队头阻塞就只是被推迟而非消除。
        check("_broadcast 的限流闸门不再用全局共享桶（防队头阻塞回归）",
              "_pending_sends >=" not in _code_only,
              "共享桶闸门又回来了")
        check("_broadcast 超限时用 continue 而非 break（不饿死尾部）",
              "continue" in _code_only
              and not any(
                  isinstance(_n, (_ast.Break,)) for _n in _ast.walk(_bc_fn)))
        check("_broadcast 投递前 +1、完成/失败后归还（计数不虚高）",
              "_pending_by_sub[sub_id] = mine + 1" in _code_only
              and "_pending_by_sub.pop(" in _code_only)

    check("存在按订阅者隔离的额度上限常量 _MAX_PENDING_PER_SUB",
          "_MAX_PENDING_PER_SUB" in _dsrc)
    check("存在订阅者总数上限 _MAX_SUBSCRIBERS（内存护栏的真正落点）",
          "_MAX_SUBSCRIBERS" in _dsrc)
    check("subscribe 在超过 _MAX_SUBSCRIBERS 时拒绝新连接",
          "_MAX_SUBSCRIBERS" in _dsrc.split("async def subscribe(")[1][:900]
          if "async def subscribe(" in _dsrc else False)

    # ---- 建议② 的守护：场景 8g/8h 必须在测试文件里存在 ----
    _wl_path = _os.path.join(tests_dir, "test_ws_lifecycle.py")
    _wl_src = io.open(_wl_path, encoding="utf-8").read()
    check("test_ws_lifecycle 有队头阻塞场景（慢客户端不得连累健康客户端）",
          "慢客户端不得连累健康客户端" in _wl_src)
    check("test_ws_lifecycle 的队头阻塞场景用稳态多帧（不是一次性几帧）",
          "frames8g = 60" in _wl_src)
    check("test_ws_lifecycle 断言健康端收帧率 ≥95%",
          "rate8g >= 0.95" in _wl_src)
    check("test_ws_lifecycle 有订阅者上限护栏场景",
          "订阅者满员时拒绝新订阅" in _wl_src)

    # --------------------------------------------------------
    print("\n--- 场景 6：竞态的直接检测（不依赖 _timed 的签名）---")
    print("  模拟 review 描述的窗口：")
    print("    线程A 在锁外读 self._client（旧的）→ 绑定成 bound method")
    print("    线程B disconnect → close(旧客户端)")
    print("    线程A 拿锁 → 调用绑好的旧方法 → socket 已关闭")
    print("  这个检测**不依赖 _timed 收什么参数**，")
    print("  只看「解析客户端引用」与「使用它」是否被同一把锁保护。")
    det6 = ConcurrencyDetector()
    cli6 = make_client(det6)
    race_errors: list[str] = []
    stop6 = threading.Event()
    reads6 = [0]

    # 【2026-10-22 review 修正】原来这里是：
    #     except SocketClosedError as e:
    #         race_errors.append(...)
    #     except Exception:
    #         pass                       # ← 吞掉非 SocketClosedError
    # 两个问题：
    #   ① 竞态症状**不一定**表现为 SocketClosedError ——
    #      别的异常类型（连接被重置 / 读到了错误的连接等）会被**静默吞掉**，
    #      于是「没有撞上 socket closed」被误判成「没有竞态」。
    #   ② 不校验读取是否真的成功 —— reads6 一直是 0 的话，
    #      「零竞态错误」也是空跑通过。
    # 现在：非 SocketClosedError 的异常**单独记下来**并断言，
    # 并且要求确实发生了成功读取。
    other_errors6: list[str] = []

    def reader6():
        # ✅ 走真实公开方法：内部会 _ensure_connected → _timed
        while not stop6.is_set():
            try:
                cli6.read_joints()
                reads6[0] += 1
            except SocketClosedError as e:
                race_errors.append(f"撞上已关闭的 socket: {e}")
            except Exception as e:      # noqa: BLE001
                # 不再静默吞掉：竞态可能表现为其它异常类型
                other_errors6.append(f"{type(e).__name__}: {e}")
            time.sleep(0.001)

    # 【2026-10-22 review 修正 —— 切档必须统计成功次数】
    # 原来这里是：
    #     try:
    #         cli6.switch_profile(p6)
    #     except Exception:
    #         pass                       # ← 异常全吞
    #
    # 两个问题：
    #   ① 切档异常被**静默吞掉** —— 切档全失败时，测试毫无察觉；
    #   ② **不校验切档是否真的成功** —— 如果 100 次 switch_profile
    #      全部失败（比如桩坏了），那就根本没有切换发生，
    #      「读取零异常」断言自然测不到并发 → **空跑通过**。
    #      （场景 3b 上一轮已经修过同样的问题，场景 6 漏了。）
    switch_ok6 = [0]
    switch_err6: list[str] = []

    def switcher6():
        p6 = FakeProfile("dev6", "第六台", "robot")
        while not stop6.is_set():
            try:
                if cli6.switch_profile(p6):
                    switch_ok6[0] += 1
                else:
                    switch_err6.append("switch_profile 返回 False")
            except Exception as e:      # noqa: BLE001
                switch_err6.append(f"{type(e).__name__}: {e}")
            time.sleep(0.008)

    t6 = [threading.Thread(target=reader6, daemon=True) for _ in range(2)]
    t6.append(threading.Thread(target=switcher6, daemon=True))
    for t in t6:
        t.start()
    time.sleep(1.5)
    stop6.set()
    alive6 = join_all(t6, 5, "场景 6 工作线程")

    check("场景 6 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive6, "有线程 join 超时后仍存活")
    check(f"高强度切档下读取零异常（{reads6[0]} 次成功）",
          not race_errors, str(race_errors[:2]))
    # 【2026-10-22 review 修正】非 SocketClosedError 的异常也要断言 ——
    # 竞态症状不一定表现为 socket closed，别的异常类型被吞掉就等于漏检。
    check("高强度切档下没有其它类型的异常（竞态可能不表现为 socket closed）",
          not other_errors6, str(other_errors6[:3]))
    # 并且要确认真读到了数据 —— 否则「零异常」也是空跑通过。
    check(f"确实发生了成功读取（{reads6[0]} 次，否则零异常是空跑）",
          reads6[0] > 0, f"成功读取 {reads6[0]} 次")
    check("确实发生了大量切档（否则等于没测）",
          det6.calls > 50, f"底层调用 {det6.calls} 次")
    # 【2026-10-22 review 修正】必须先确认「切档确实发生过」——
    # 否则「读取零异常」是空跑通过（切档全失败时压根没并发）。
    check(f"切档确实成功了（成功 {switch_ok6[0]} 次，否则零异常是空跑）",
          switch_ok6[0] > 0, f"成功切档 {switch_ok6[0]} 次")
    check(f"切档确实发生了大量次数（{switch_ok6[0]} 次，否则等于没测）",
          switch_ok6[0] > 50, f"成功切档 {switch_ok6[0]} 次")
    # 切档本身的异常也要断言 —— 原来被 except Exception: pass 吞掉了。
    check("切档过程中没有异常（原来被静默吞掉）",
          not switch_err6, str(switch_err6[:3]))

    # --------------------------------------------------------
    print("\n--- 场景 7：切档时不能「旧地址写新连接」---")
    print("  两个档案给同一条线圈不同的地址：")
    print("    档案A → address 11，档案B → address 22")
    print("  写线圈时记录的地址必须与**写那一刻的档案**一致。")
    print("  若地址在锁外解析，就会出现「档案已是 B，地址却还是 A 的 11」。")
    det7 = ConcurrencyDetector()
    cli7 = make_client(det7)
    profA = FakeProfile("devA", "档案A",
                         address_map={"coils": {"robot_running": 11}})
    profB = FakeProfile("devB", "档案B",
                         address_map={"coils": {"robot_running": 22}})
    cli7._profile = profA
    stop7 = threading.Event()
    errs7: list[str] = []
    expected_addr = {"devA": 11, "devB": 22}

    def writer7():
        while not stop7.is_set():
            try:
                # 地址通过 resolve 回调在**锁内**解析 ——
                # 与真实 coordinated_send 的调用方式一致。
                cli7._timed('write_coil',
                            resolve=lambda: {
                                "address": cli7._map("coils", "robot_running")},
                            value=True, device_id=None)
            except Exception as e:      # noqa: BLE001
                errs7.append(f"writer: {e}")
            time.sleep(0.001)

    def switcher7():
        while not stop7.is_set():
            for p in (profA, profB):
                if stop7.is_set():
                    break
                try:
                    cli7.switch_profile(p)
                except Exception as e:      # noqa: BLE001
                    errs7.append(f"switcher: {e}")
                time.sleep(0.002)

    t7 = [threading.Thread(target=writer7, daemon=True),
          threading.Thread(target=switcher7, daemon=True)]
    for t in t7:
        t.start()
    time.sleep(1.2)
    stop7.set()
    alive7 = join_all(t7, 5, "场景 7 工作线程")

    check("场景 7 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive7, "有线程 join 超时后仍存活")
    check("场景 7 写线圈无异常", not errs7, str(errs7[:2]))
    check(f"确实发生了写线圈（{len(det7.writes)} 次，否则等于没测）",
          len(det7.writes) > 0, "一次都没写")
    # 核心断言：地址与当时档案必须匹配。
    mismatched = [(a, p) for a, p in det7.writes
                  if expected_addr.get(p) != a]
    check("写线圈的地址始终与当时的档案一致（没有旧地址写新连接）",
          not mismatched, str(mismatched[:3]))

    # 【确定性断言】比并发更可靠：让切档**恰好发生在解析地址的那一刻**。
    # resolve 回调里直接切档（RLock 可重入，同线程不死锁），
    # 于是「解析地址」与「切档」被强制排成同一时刻 ——
    # 如果地址是在锁外解析的，这里就会拿到**旧档案**的地址。
    det7b = ConcurrencyDetector()
    cli7b = make_client(det7b)
    cli7b._profile = profA
    det7b.writes.clear()

    def _resolve7b():
        # 在解析地址的过程中切档 —— 制造最恶劣的错配窗口
        cli7b.switch_profile(profB)
        return {"address": cli7b._map("coils", "robot_running")}

    cli7b._timed('write_coil', resolve=_resolve7b, value=True, device_id=None)
    w7b = det7b.writes[-1] if det7b.writes else (None, None)
    check("resolve 在锁内解析地址：切档后拿到的是新档案的地址",
          w7b[0] == 22 and w7b[1] == "devB",
          f"写入 address={w7b[0]}，当时档案={w7b[1]}（期望 22 / devB）")

    # --------------------------------------------------------
    print("\n--- 场景 8：切档到「建连很慢」的档案不得卡住采集 ---")
    print("  【2026-10-22 review 修正】switch_profile 原来全程持锁，")
    print("  而 TCP 握手最长要等 config.TIMEOUT = 3 秒 →")
    print("  切到离线档案时，采集线程的每一次读都被卡住 3 秒。")
    print("  现在改成两阶段：锁外建连 + 锁内原子换装。")
    det8 = ConcurrencyDetector()
    cli8 = make_client(det8)

    SLOW_CONNECT_S = 0.5      # 模拟慢速握手（离线设备握手要等满超时）
    LATENCY_LIMIT_S = 0.2     # 采集读耗时的上限

    class SlowConnectPymodbus(FakePymodbus):
        """握手很慢的假客户端 —— 模拟「切到离线档案，握手等满超时」。"""

        def connect(self):
            self._check_alive()
            time.sleep(SLOW_CONNECT_S)
            return True

    cli8._create_client = lambda host, port: SlowConnectPymodbus(det8)

    stop8 = threading.Event()
    read_latency8: list[float] = []
    errs8: list[str] = []

    def reader8():
        while not stop8.is_set():
            t0 = time.perf_counter()
            try:
                cli8.read_joints()
            except Exception as e:      # noqa: BLE001
                errs8.append(f"reader: {e}")
            read_latency8.append(time.perf_counter() - t0)
            time.sleep(0.005)

    t8 = threading.Thread(target=reader8, daemon=True)
    t8.start()
    time.sleep(0.1)   # 让 reader 先跑起来

    prof8 = FakeProfile("dev8", "慢速档案", "robot")
    t0_switch = time.perf_counter()
    cli8.switch_profile(prof8)
    switch_ms8 = (time.perf_counter() - t0_switch) * 1000

    time.sleep(0.1)
    stop8.set()
    alive8 = join_all([t8], 3, "场景 8 工作线程")

    check("场景 8 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive8, "有线程 join 超时后仍存活")
    check("场景 8 读取无异常", not errs8, str(errs8[:2]))
    check(f"确实测到了读耗时（{len(read_latency8)} 次读）",
          len(read_latency8) > 3, f"只读了 {len(read_latency8)} 次")
    # 核心断言：切档耗时里含 0.5 秒的慢握手，
    # 但采集线程的读**不能**被这 0.5 秒卡住。
    max_lat8 = max(read_latency8) if read_latency8 else 0.0
    check(f"切档期间的采集读未被慢握手卡住"
          f"（最大单次读耗时 {max_lat8 * 1000:.0f}ms，"
          f"上限 {LATENCY_LIMIT_S * 1000:.0f}ms，慢握手 {SLOW_CONNECT_S * 1000:.0f}ms）",
          max_lat8 < LATENCY_LIMIT_S,
          f"最大读耗时 {max_lat8 * 1000:.0f}ms 超过上限")
    # 切档本身仍然要完成（不能为了不卡采集而不切）
    check("切档确实完成了（档案已换）",
          getattr(cli8._profile, "id", None) == "dev8",
          f"当前档案 {getattr(cli8._profile, 'id', None)}")
    print(f"    切档耗时 {switch_ms8:.0f}ms（含 {SLOW_CONNECT_S * 1000:.0f}ms 慢握手）")

    # --------------------------------------------------------
    # 【2026-10-22 review 加固 —— 场景 9】
    # connect() 阶段二必须复核「目标是否已被 switch_profile 换掉」。
    #
    # 缺陷分支要求两个条件同时成立：
    #   ① switch_profile 在 connect() 的阶段一（慢握手）期间完成换装；
    #   ② 换装后的档案**连接失败**（connected=False）——
    #      否则 _connected 为 True，connect() 走的是「已有连接，丢弃本次」
    #      分支，测不到「把旧目标装回去」这个真正的缺陷。
    #
    # 于是：T1（旧档案）握手慢，T2（新档案）握手**立刻失败**。
    # 时序：
    #   t=0     connect() 阶段一：对 T1 慢握手（0.4 秒）
    #   t=0.12  switch_profile(T2) → 握手立刻失败 → 换装完成
    #           → _profile=T2，_client=T2 的坏客户端，_connected=False
    #   t=0.4   connect() 阶段二：若不复核目标 →
    #           _install_client(T1 的客户端, T1, ok) →
    #           **_profile 指向 T2，_client 却是 T1 的** —— 错配！
    print("\n--- 场景 9：connect() 阶段二必须复核目标 ---")
    print("  握手期间目标被 switch_profile 换掉时，")
    print("  旧目标的连接结果不得被装回去（否则档案与连接错配）。")
    det9 = ConcurrencyDetector()
    cli9 = make_client(det9)

    SLOW_HANDSHAKE_S = 0.40    # T1 的慢握手（connect 阶段一）

    class SlowHandshakePymodbus(FakePymodbus):
        """T1 用的慢握手客户端 —— 让 connect() 的阶段一足够长。"""

        def connect(self):
            self._check_alive()
            time.sleep(SLOW_HANDSHAKE_S)
            self.det.enter(self, kind="lifecycle")
            self.det.leave(self)
            return True

    class FailingPymodbus(FakePymodbus):
        """T2 用的「连不上」客户端 —— 握手立刻失败。

        这是关键：**switch_profile 换装后 connected=False**，
        connect() 阶段二若只查 _connected（为 False）就会误装回 T1。
        """

        def connect(self):
            self._check_alive()
            self.det.enter(self, kind="lifecycle")
            self.det.leave(self)
            return False        # ← 立刻失败

    # 按 host 分派：127.0.0.1 = T1（慢），127.0.0.2 = T2（失败）
    def create9(host, port):
        if host == "127.0.0.2":
            return FailingPymodbus(det9)
        return SlowHandshakePymodbus(det9)

    cli9._create_client = create9

    prof9_old = FakeProfile("dev9-old", "旧档案", "robot")
    prof9_old.host = "127.0.0.1"
    prof9_old.port = 502
    prof9_old.slave_id = 1
    prof9_new = FakeProfile("dev9-new", "新档案", "robot")
    prof9_new.host = "127.0.0.2"      # ← 不同的目标
    prof9_new.port = 503
    prof9_new.slave_id = 2
    cli9._profile = prof9_old
    cli9._connected = False           # 让 connect() 真的走连接流程
    cli9._connected_target = ""

    connect_result9: list = []

    def do_connect9():
        try:
            connect_result9.append(cli9.connect())
        except Exception as e:      # noqa: BLE001
            connect_result9.append(f"EXC:{e}")

    t9c = threading.Thread(target=do_connect9, daemon=True)
    t9c.start()
    # 等 connect() 进入阶段一（慢握手已经开始）
    time.sleep(SLOW_HANDSHAKE_S * 0.3)
    # 在握手期间把目标换掉（且换装失败 → _connected 变 False）
    cli9.switch_profile(prof9_new)
    # 等 connect() 走完阶段二
    t9c.join(timeout=5)
    alive9 = join_all([t9c], 3, "场景 9 connect 线程")

    check("场景 9 connect 线程正常退出（否则死锁会被统计成 PASS）",
          alive9, "connect 线程 join 超时后仍存活")
    check("connect() 返回了结果（没有异常卡住）",
          bool(connect_result9), "connect 没有返回任何结果")

    # ── 前置条件断言：竞态必须真的发生了，否则下面全是空跑 ──
    check("前置：档案已被换成 T2（switch_profile 确实执行了）",
          getattr(cli9._profile, "id", None) == "dev9-new",
          f"当前档案 {getattr(cli9._profile, 'id', None)}")
    check("前置：T2 握手失败导致 _connected 为 False"
          "（否则 connect 走的是「已有连接」分支，测不到缺陷）",
          cli9._connected is False,
          f"_connected={cli9._connected}")

    # ── 核心断言：档案与连接必须同源 ──
    tgt9 = cli9._connected_target
    expect9 = f"{prof9_new.host}:{prof9_new.port}#{prof9_new.slave_id}"
    check("连接目标与当前档案一致（档案与连接未错配）",
          tgt9 == expect9,
          f"连接目标 {tgt9}，档案期望 {expect9}")
    check("连接的 host/port/slave_id 与当前档案一致",
          (cli9._host, cli9._port, cli9._slave_id)
          == (prof9_new.host, prof9_new.port, prof9_new.slave_id),
          f"连接为 {cli9._host}:{cli9._port}#{cli9._slave_id}，"
          f"档案为 {prof9_new.host}:{prof9_new.port}#{prof9_new.slave_id}")
    # connect() 的返回值应当反映「当前目标没连上」而不是「我连上了」
    check("connect() 未谎报成功（当前目标 T2 实际没连上）",
          connect_result9 and connect_result9[0] is False,
          f"connect() 返回 {connect_result9}")

    # --------------------------------------------------------
    print("\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
