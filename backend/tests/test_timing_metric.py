"""
多设备时序测量口径测试 —— issue #8 · H4

【为什么需要这个测试】
原实现只记录每台设备的**完成时刻**（at_ms），算 spread = max - min。

问题：这个值把**串行 I/O 的累积耗时**也算进去了 ——
第 1 台写完（含网络往返）之后第 2 台才开始写，
所以第 2 台的 at_ms 天然比第 1 台大。
测到的是「串行写操作的完成时刻差」，
**不是**「各设备实际开始动作的时间差」。

前一台设备的网络延迟/超时/响应慢，都会累积到后续设备的时间戳里。
所以原来的数字不能用来证明「多设备动作时序误差 ≤50ms」。

修复后分两个口径：
  - `timing_spread_ms`  实际发出时刻的最大差（指标口径）
  - `done_spread_ms`    完成时刻的最大差（含串行累积，仅参考）

这个测试要证明：
  1. 两个口径确实不同（说明原来测的是被污染的量）
  2. 指标口径不受单台设备慢的影响（这才是真正的"下发离散度"）
  3. 返回值里明确标注了测量范围

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_timing_metric.py
"""

import sys
import os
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


class FakeProfile:
    def __init__(self, pid, name, role="plc"):
        self.id = pid
        self.name = name
        self.role = role
        self.host = "127.0.0.1"
        self.port = 502
        self.slave_id = 1


class SlowClient:
    """模拟一台响应慢的设备（写操作耗时长）。"""

    def __init__(self, profile, io_ms=0.0):
        self.profile = profile
        self._slave_id = 1
        self.connected = True
        self.target = f"{profile.id}:502"
        self.io_ms = io_ms
        self._client = self

    def _map(self, kind, name):
        return {"robot_running": 1, "gripper_close": 2}[name]

    def _timed(self, fn, **kw):
        """【2026-10-22】H5 加固后 _timed 收的是**方法名**而不是 bound method。

        这里两种都支持，桩才不会被实现细节绑死：
        - 传字符串 → getattr(self._client, name)(**kw)
        - 传 callable → 直接调用

        【2026-10-22 H4 修正】还要支持 on_send 回调 ——
        真实实现的 on_send 在**锁内、紧邻实际调用之前**触发，
        桩也要照做，否则测不出「send_at 是不是在锁内采的」。
        """

        # 【2026-10-22 review 加固】resolve 也要支持 ——
        # 真实实现里它是 keyword-only 的「锁内参数解析」回调：
        # 调它拿到一个 dict，合并进 kwargs（用于把地址解析搬进锁内）。
        # 桩不 pop 的话，resolve 会被当成 write_coil 的实参传下去。
        resolve = kw.pop('resolve', None)
        if resolve is not None:
            extra = resolve()
            if extra:
                kw.update(extra)
        on_send = kw.pop('on_send', None)
        if isinstance(fn, str):
            if on_send is not None:
                on_send()
            getattr(self._client, fn)(**kw)
        else:
            if on_send is not None:
                on_send()
            fn(**kw)

    def write_coil(self, **kw):
        if self.io_ms:
            time.sleep(self.io_ms / 1000.0)
        return _FakeRR()


class _FakeRR:
    def isError(self):
        return False


def run_coordinated(actions, profiles, clients):
    mgr = mc.DeviceManager.__new__(mc.DeviceManager)
    import threading
    mgr._lock = threading.Lock()
    # 【2026-10-22】L2 加固引入了独立的 _stats_lock，
    # 手工构造 DeviceManager 的桩必须补上，否则 coordinated_send
    # 在更新统计时会 AttributeError。
    mgr._stats_lock = threading.Lock()
    mgr._stats = {"connect_ok": 0, "connect_fail": 0,
                  "coordinated_total": 0, "timing_errors": []}
    mgr._clients = {}
    orig_get = mc.profile_store.get
    mc.profile_store.get = lambda pid: profiles.get(pid)
    mgr.client_for = lambda p: clients[p.id]
    try:
        return mgr.coordinated_send(actions)
    finally:
        mc.profile_store.get = orig_get


def main() -> int:
    print("=" * 70)
    print("  多设备时序测量口径测试（issue #8 · H4）")
    print("=" * 70)

    profiles = {
        "a": FakeProfile("a", "设备A"),
        "b": FakeProfile("b", "设备B"),
        "c": FakeProfile("c", "设备C"),
    }

    # --------------------------------------------------------
    print("\n--- 场景 1：设备B 响应慢，两个口径应当不同 ---")
    clients = {
        "a": SlowClient(profiles["a"], io_ms=1),
        "b": SlowClient(profiles["b"], io_ms=120),   # 慢 120ms
        "c": SlowClient(profiles["c"], io_ms=1),
    }
    actions = [
        {"profile_id": "a", "coil": "robot_running", "value": True},
        {"profile_id": "b", "coil": "robot_running", "value": True},
        {"profile_id": "c", "coil": "robot_running", "value": True},
    ]
    r = run_coordinated(actions, profiles, clients)

    send_spread = r["timing_spread_ms"]
    done_spread = r["done_spread_ms"]
    print(f"  命令下发离散度 send_spread = {send_spread}ms")
    print(f"  完成时刻差     done_spread = {done_spread}ms")

    check("两个口径都被返回", "timing_spread_ms" in r and "done_spread_ms" in r)
    check("两个口径确实不同（说明原实现测的是被污染的量）",
          done_spread > send_spread + 50,
          f"send={send_spread} done={done_spread}")
    check("指标口径（send）明显小于完成时刻差",
          send_spread < 50, f"send={send_spread}")

    # --------------------------------------------------------
    print("\n--- 场景 2：指标口径不受单台设备慢的影响 ---")
    # 这是关键：设备B 慢 500ms，指标口径应该基本不变
    clients2 = {
        "a": SlowClient(profiles["a"], io_ms=1),
        "b": SlowClient(profiles["b"], io_ms=500),
        "c": SlowClient(profiles["c"], io_ms=1),
    }
    r2 = run_coordinated(actions, profiles, clients2)
    check("即使设备B 慢 500ms，指标口径仍 <50ms",
          r2["timing_spread_ms"] < 50,
          f"send={r2['timing_spread_ms']}")
    check("完成时刻差则被拖到 >400ms（证明原口径会被污染）",
          r2["done_spread_ms"] > 400,
          f"done={r2['done_spread_ms']}")

    # --------------------------------------------------------
    print("\n--- 场景 3：每台设备都记录了发出与完成两个时刻 ---")
    marks = r.get("devices", [])
    check("marks 数量正确", len(marks) == 3, str(len(marks)))
    check("每台都有 send_at_ms", all("send_at_ms" in m for m in marks))
    check("每台都有 at_ms（完成时刻）", all("at_ms" in m for m in marks))
    check("每台都有 io_ms（自身耗时）", all("io_ms" in m for m in marks))
    # 并行下发时，线程调度是抢占式的，send_at 不保证按提交顺序递增
    # （但应该都落在同一个很小的窗口内 —— 这正是并行的效果）
    sends = [m["send_at_ms"] for m in marks]
    check("发出时刻都落在很小的窗口内（并行的效果）",
          max(sends) - min(sends) < 50, str(sends))

    # --------------------------------------------------------
    print("\n--- 场景 4：返回值明确标注测量范围 ---")
    check("有 metric_scope 字段", bool(r.get("metric_scope")))
    check("metric_scope 说明了是命令下发口径",
          "命令下发" in r.get("metric_scope", ""), r.get("metric_scope", ""))
    check("有 metric_limit_note 声明边界", bool(r.get("metric_limit_note")))
    check("note 里点明不等于物理动作同步",
          "物理动作" in r.get("metric_limit_note", ""),
          r.get("metric_limit_note", ""))
    check("meets_limit 按指标口径判定",
          r["meets_limit"] == (r["timing_spread_ms"] <= 50))

    # --------------------------------------------------------
    print("\n--- 场景 5：get_stats 也要标注口径 ---")
    st = mc.DeviceManager.__new__(mc.DeviceManager)
    import threading
    st._lock = threading.Lock()
    # 【2026-10-22】L2 加固引入的独立 _stats_lock
    st._stats_lock = threading.Lock()
    st._stats = {"connect_ok": 1, "connect_fail": 0,
                 "coordinated_total": 1, "timing_errors": [0.2, 0.3]}
    gs = st.get_stats()
    check("get_stats 有 metric_scope", bool(gs.get("metric_scope")))
    check("get_stats 声明了物理动作需外部测量",
          "设备侧时间戳" in gs.get("metric_limit_note", ""),
          gs.get("metric_limit_note", ""))
    check("统计数值仍正常", gs["timing_max_ms"] == 0.3)

    # --------------------------------------------------------
    print("\n--- 场景 6：send_at 必须在锁内采样（H4 修正）---")
    # 【2026-10-22】review 指出：send_at 仍在锁外 / 进入 _timed 之前采样，
    # 与「实际发出时刻」口径不符。
    #
    # 原来的写法：
    #     send_at = time.perf_counter()      # ← 锁外
    #     cli._timed('write_coil', ...)      # ← 这里才拿锁
    #
    # 两者之间隔着「等 cli 的锁」+「getattr 解析引用」，
    # 这段时间被算进「实际发出时刻」**之前**，
    # 导致 send_at 系统性提前，timing_spread_ms 失真。
    #
    # 现在用 _timed 的 on_send 回调：它在**锁内、紧邻实际调用前**触发。
    # 本场景用「on_send 之前故意阻塞 30ms」来区分两种实现：
    #   锁内采样 → send_at_ms 会**包含**这 30ms（因为采样点在阻塞之后）
    #   锁外采样 → send_at_ms 不含这 30ms
    class DelayedClient(SlowClient):
        """在 on_send 之后、真正写入之前阻塞一段时间。"""

        def __init__(self, profile, io_ms=0.0, delay_ms=30.0):
            super().__init__(profile, io_ms)
            self.delay_ms = delay_ms

        def _timed(self, fn, **kw):
            on_send = kw.pop('on_send', None)
            # 【2026-10-22 review 加固】本文件里第二个 _timed 桩，
            # 之前只 pop 了 on_send、漏了 resolve ——
            # 真实实现里 resolve 是 keyword-only 的「锁内参数解析」回调，
            # 不pop 的话会被当成 write_coil 的关键字实参传下去 → TypeError。
            # 同文件第一个桩（SlowClient._timed）已 pop，这里也必须 pop：
            # 「同文件任意位置出现过 resolve」不能代表每个桩都同步了。
            resolve = kw.pop('resolve', None)
            if resolve is not None:
                extra = resolve()
                if extra:
                    kw.update(extra)
            # 阻塞放在**采样之前** —— 模拟「等锁 / 准备时间」：
            #   锁内采样（on_send）→ send_at 在阻塞之后 → send_at_ms ≈ 30
            #   锁外采样（调用方在进 _timed 前就采）→ send_at 在阻塞之前 → ≈ 0
            time.sleep(self.delay_ms / 1000.0)
            if on_send is not None:
                on_send()
            if isinstance(fn, str):
                getattr(self._client, fn)(**kw)
            else:
                fn(**kw)

    profiles6 = {"a": FakeProfile("a", "设备A")}
    clients6 = {"a": DelayedClient(profiles6["a"], io_ms=0, delay_ms=30)}
    acts6 = [{"profile_id": "a", "coil": "robot_running", "value": True}]
    r6 = run_coordinated(acts6, profiles6, clients6)
    devs6 = r6.get("devices") or []
    if devs6:
        d6 = devs6[0]
        check("send_at 在 on_send 回调里采样（锁内、紧邻实际调用）",
              d6.get("send_at_ms", 0) >= 25.0,
              f"send_at_ms={d6.get('send_at_ms')}（锁外采样会 <30）")
    else:
        check("send_at 在 on_send 回调里采样（锁内、紧邻实际调用）", False,
              "没拿到设备记录")

    # --------------------------------------------------------
    print("\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
