"""
多设备协同下发测试 —— issue #8

【为什么需要这个测试】
`coordinated_send()` 里有个变量捕获 bug：

    # 第 1 步
    for a in actions:
        ...
        targets.append((p, cli))
    # ← 循环结束后 a 指向【最后一个】action

    # 第 2 步
    for p, cli in targets:
        addr = cli._map("coils", a["coil"])     # ← 用的还是那个 a
        ... value=bool(a["value"])              # ← 用的还是那个 a

于是**所有设备收到的都是最后一个 action 的指令**。

实测复现（修复前）：
    actions = [A: robot_running, B: gripper_close]
    → 设备 A 收到 gripper_close（期望 robot_running）
    → 错发率 1/2

多设备协同是决赛要求（官方 2.2.3「PLC 与机器人的动作时序精准匹配」）。
错发指令会让这个演示直接失效 —— 表面上返回 ok=True，
实际下发的线圈是错的，现场根本看不出来。

所以必须有测试锁住「每台设备收到自己的那条指令」这个行为。

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_coordinated.py
"""

import sys
import os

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
# 桩：假档案 + 假客户端，记录每台设备实际收到的指令
# ============================================================
class FakeProfile:
    def __init__(self, pid, name, role):
        self.id = pid
        self.name = name
        self.role = role


class FakeClient:
    """记录 write_coil 的实参，用来核对「谁收到了哪条指令」。"""

    def __init__(self, profile, slave_id=1):
        self.profile = profile
        self._slave_id = slave_id
        self.connected = True
        self.target = f"{profile.id}:502"
        self.received: list[tuple[str, bool]] = []   # (coil, value)
        self._client = self            # 假装自己就是底层 pymodbus 客户端

    def _map(self, kind, name):
        return {"robot_running": 1, "gripper_close": 2, "indicator_light": 3}[name]

    def _timed(self, fn, **kw):
        """【2026-10-22】H5 加固后 _timed 收的是**方法名**而不是 bound method。

        两种都支持，桩才不会被实现细节绑死。

        【2026-10-22 H4 修正】还要 pop 掉 on_send 回调 ——
        真实实现里它是 keyword-only 参数，不会透传给底层 write_coil；
        桩不 pop 的话，write_coil 会收到意料外的 on_send 关键字参数。
        """

        # 【2026-10-22 H4 修正】还要 pop掉 on_send 回调 ——
        # 真实实现里 on_send 是**可选回调**，在**锁内、紧邻实际调用之前**触发。
        # 桩不 pop 的话，write_coil 会收到意料外的 on_send 关键字参数
        # → TypeError: write_coil() got an unexpected keyword argument 'on_send'
        #
        # 【2026-10-22 review 加固】resolve 也要支持 ——
        # 真实实现里它是 keyword-only 的「锁内参数解析」回调：
        # 调它拿到一个 dict，合并进 kwargs（用于把地址解析搬进锁内）。
        # 桩不 pop 的话，resolve 会被当成 write_coil 的实参传下去。
        on_send = kw.pop('on_send', None)
        resolve = kw.pop('resolve', None)
        if resolve is not None:
            extra = resolve()
            if extra:
                kw.update(extra)
        if on_send is not None:
            on_send()
        if isinstance(fn, str):
            getattr(self._client, fn)(**kw)
        else:
            fn(**kw)

    def write_coil(self, address=None, value=None, device_id=None):
        coil_by_addr = {1: "robot_running", 2: "gripper_close", 3: "indicator_light"}
        self.received.append((coil_by_addr.get(address, f"addr{address}"), bool(value)))


def build_manager(actions, profiles):
    """构造一个只保留 coordinated_send 所需部分的 DeviceManager。"""
    mgr = mc.DeviceManager.__new__(mc.DeviceManager)   # 绕过 __init__ 的真实连接
    mgr._lock = __import__("threading").Lock()
    # 【2026-10-22 review 修正 —— 不再手动补 _stats_lock / _stats】
    # 原来这里必须手写 _stats_lock 与 _stats，
    # 因为生产代码的 coordinated_send / get_stats 会无条件用到它们，
    # 桩漏补就 AttributeError 直接崩。
    #
    # 但那只是把「现在崩」推迟到「生产代码下次加属性又崩」，
    # 而且崩在**用例之外**，整个测试文件挂掉、很难定位。
    # 现在生产代码用 __getattr__ 惰性补齐（见 DeviceManager.__getattr__），
    # 桩**故意不补** —— 顺带充当这条兜底机制的守护测试。
    mgr._clients = {}

    # 打桩 profile_store.get
    orig_get = mc.profile_store.get
    mc.profile_store.get = lambda pid: profiles.get(pid)
    # 打桩 client_for
    orig_cf = mgr.client_for

    def client_for(p):
        if p.id not in mgr._clients:
            mgr._clients[p.id] = FakeClient(p)
        return mgr._clients[p.id]
    mgr.client_for = client_for
    return mgr, orig_get, orig_cf


def run_coordinated(actions, profiles):
    mgr, orig_get, orig_cf = build_manager(actions, profiles)
    try:
        return mgr.coordinated_send(actions)
    finally:
        mc.profile_store.get = orig_get


# ============================================================
# 测试项
# ============================================================
def main() -> int:
    print("=" * 70)
    print("  多设备协同下发测试（issue #8 · 错发指令回归）")
    print("=" * 70)

    profiles = {
        "plc": FakeProfile("plc", "PLC 控制单元", "plc"),
        "robot": FakeProfile("robot", "工业机器人", "robot"),
    }

    # --------------------------------------------------------
    print("\n--- 场景 1：两台设备各拿不同指令（核心回归）---")
    actions = [
        {"profile_id": "plc", "coil": "robot_running", "value": True},
        {"profile_id": "robot", "coil": "gripper_close", "value": True},
    ]
    r = run_coordinated(actions, profiles)
    check("返回 ok", r.get("ok") is True, str(r.get("errors")))

    plc_c = mc.profile_store  # noqa: F841  (仅为可读性)
    received = {}
    for aid, prof in (("plc", profiles["plc"]), ("robot", profiles["robot"])):
        pass

    # 从 DeviceManager._clients 取回实际收到的指令
    # （上面 run_coordinated 内部自建了 mgr，这里重新跑一次以拿到 clients）
    mgr, orig_get, _ = build_manager(actions, profiles)
    try:
        mgr.coordinated_send(actions)
    finally:
        mc.profile_store.get = orig_get

    plc_recv = mgr._clients["plc"].received
    robot_recv = mgr._clients["robot"].received

    check("PLC 收到 1 条指令", len(plc_recv) == 1, str(plc_recv))
    check("机器人收到 1 条指令", len(robot_recv) == 1, str(robot_recv))
    check("PLC 收到的是 robot_running（不是别人的 gripper_close）",
          plc_recv and plc_recv[0][0] == "robot_running",
          str(plc_recv))
    check("机器人收到的是 gripper_close",
          robot_recv and robot_recv[0][0] == "gripper_close",
          str(robot_recv))

    # --------------------------------------------------------
    print("\n--- 场景 2：三台设备，顺序打乱 ---")
    profiles3 = {
        "a": FakeProfile("a", "设备A", "plc"),
        "b": FakeProfile("b", "设备B", "robot"),
        "c": FakeProfile("c", "设备C", "sensor"),
    }
    actions3 = [
        {"profile_id": "c", "coil": "indicator_light", "value": True},
        {"profile_id": "a", "coil": "robot_running", "value": False},
        {"profile_id": "b", "coil": "gripper_close", "value": True},
    ]
    mgr3, orig_get3, _ = build_manager(actions3, profiles3)
    try:
        mgr3.coordinated_send(actions3)
    finally:
        mc.profile_store.get = orig_get3

    expect = {"c": ("indicator_light", True),
              "a": ("robot_running", False),
              "b": ("gripper_close", True)}
    all_ok = True
    for pid, (exp_coil, exp_val) in expect.items():
        got = mgr3._clients[pid].received
        ok = len(got) == 1 and got[0][0] == exp_coil and got[0][1] == exp_val
        all_ok = all_ok and ok
        check(f"设备{pid} 收到 {exp_coil}={exp_val}", ok, str(got))
    check("三台设备各自收到自己的指令", all_ok)

    # --------------------------------------------------------
    print("\n--- 场景 3：marks 里记录的 coil 必须与实际下发一致 ---")
    r3 = run_coordinated(actions3, profiles3)
    marks = r3.get("devices", [])
    mark_ok = True
    for mk in marks:
        pid = mk["id"]
        got = None
        # 用 marks 的 coil 与实际接收比对
        for exp_pid, (exp_coil, _v) in expect.items():
            if exp_pid == pid:
                got = exp_coil
        if mk["coil"] != got:
            mark_ok = False
    check("返回的 marks 里每台设备的 coil 都正确", mark_ok,
          str([(m["id"], m["coil"]) for m in marks]))

    # --------------------------------------------------------
    print("\n--- 场景 4：单台设备不报错 ---")
    actions1 = [{"profile_id": "plc", "coil": "robot_running", "value": True}]
    r1 = run_coordinated(actions1, profiles)
    check("单设备返回 ok", r1.get("ok") is True)
    check("单设备时序误差为 0", r1.get("timing_spread_ms") == 0.0,
          str(r1.get("timing_spread_ms")))

    # --------------------------------------------------------
    print("\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
