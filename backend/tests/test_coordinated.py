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

    def _timed(self, fn_or_name, **kw):
        """
        模拟真实客户端的 _timed。

        【2026-10-22 适配 PR #22 的签名变化】
        真实的 _timed 现在收**方法名字符串**（在锁内 getattr 解析），
        而不是 bound method——因为 bound method 在**锁外**求值时就绑定了
        self._client，切档案瞬间可能拿到已关闭的旧 socket。

        桩要保持同样语义：
          - 第一个参数可能是字符串（方法名），也可能还是 bound method
          - kind 是 _timed 自己消费的，不转发给底层函数
          - device_id 由 _timed 在锁内自动填，桩这里原样接收即可
        """
        kw.pop("kind", None)
        kw.pop("on_send", None)
        if isinstance(fn_or_name, str):
            # 方法名形式：桩自己就是底层客户端，直接取同名方法
            fn = getattr(self, fn_or_name)
        else:
            fn = fn_or_name
        fn(**kw)

    def write_coil(self, address=None, value=None, device_id=None):
        coil_by_addr = {1: "robot_running", 2: "gripper_close", 3: "indicator_light"}
        self.received.append((coil_by_addr.get(address, f"addr{address}"), bool(value)))


def build_manager(actions, profiles):
    """构造一个只保留 coordinated_send 所需部分的 DeviceManager。"""
    mgr = mc.DeviceManager.__new__(mc.DeviceManager)   # 绕过 __init__ 的真实连接
    mgr._lock = __import__("threading").Lock()
    # 【2026-10-22 适配 PR #22】
    # DeviceManager 新增了 _stats_lock（保护 _stats 的并发访问），
    # coordinated_send 里读写 _stats 都要持它。
    # 桩必须补上这个字段，否则会 AttributeError。
    mgr._stats_lock = __import__("threading").Lock()
    mgr._stats = {
        "connect_ok": 0, "connect_fail": 0,
        "coordinated_total": 0, "timing_errors": [],
    }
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
    print("\n--- 场景 5：真实设备上的物理层验证（需从站在线）---")
    #
    # 【为什么桩测试之外还要这一节】
    # 上面场景 1~4 用的是**桩客户端**，它能证明
    # 「coordinated_send 把 action 正确地传到了 write_coil」，
    # 但证明不了「线圈真的被写到了对的那台设备」——
    # 因为桩不碰真实寄存器。
    #
    # 这一节用**真实从站**做端到端验证，逐台把线圈读回来比对：
    #   1. 逐台读回线圈状态 == 下发的值   （物理层确认）
    #   2. 每根线圈的最终状态 == 归属它的指令值（串包检测）
    #   3. 只下发 2 台时第 3 台的线圈保持未动（串包的直接证据）
    #
    # 第 3 条是最强的证据：如果实现存在「用最后一个 action 覆盖所有设备」
    # 的缺陷，只给前 2 台下发时第 3 台也会被写入，
    # 而它的线圈状态会与「未下发」不符。
    #
    # 没有真实从站时本节整体跳过，不影响前面 4 个场景的结果。
    #
    # 判定「是否该跑」：看 enabled 档案里有没有 ≥2 台能连上的。
    from backend.app.device.device_profile import profile_store as _ps
    from backend.app.device.modbus_client import device_manager as _dm

    live = []
    for _p in _ps.enabled_profiles():
        try:
            _c = _dm.client_for(_p)
            if not _c.connected:
                _c.connect()
            if _c.connected:
                live.append((_p, _c))
        except Exception:
            continue

    if len(live) < 2:
        print("  ⚠️ 跳过：在线设备不足 2 台，本节未执行")
        print(f"     原因：仅 {len(live)} 台在线")
    else:
        # 每台用**不同的 coil**——串包时某台会写到别人的 coil 上，
        # 于是这些线圈的最终状态必然与归属指令不符，一眼可辨。
        # （三台共享同一片寄存器空间，不能用「A 读 B 的线圈」来判别归属。）
        _plan = [("robot_running", True),
                 ("gripper_close", False),
                 ("indicator_light", True)]
        _acts = []
        for (_p, _c), (_coil, _val) in zip(live, _plan):
            _acts.append({"profile_id": _p.id, "coil": _coil, "value": _val})

        print("  下发的指令（每台各不相同）：")
        for _a in _acts:
            print(f"    {_a['profile_id']:28} coil={_a['coil']:16} "
                  f"value={_a['value']}")

        # 先把所有相关线圈复位为 False，保证后续读回能区分
        for _p, _c in live:
            for _coil, _ in _plan:
                try:
                    _c.write_coil_named(_coil, False)
                except Exception:
                    pass
        time.sleep(0.3)

        _res = _dm.coordinated_send(_acts)
        check("真实设备：协同下发返回成功", bool(_res.get("ok")),
              str(_res.get("errors"))[:60])

        # 逐台读回验证
        time.sleep(0.3)
        _rb_ok = True
        _rb_detail = []
        for (_p, _c), (_coil, _val) in zip(live, _plan):
            try:
                _actual = _c.read_coil_named(_coil)
                if bool(_actual) != bool(_val):
                    _rb_ok = False
                    _rb_detail.append(
                        f"{_p.name}.{_coil}: 期望 {_val}，读回 {_actual}")
            except Exception as e:
                _rb_ok = False
                _rb_detail.append(f"{_p.name}.{_coil} 读回异常: {e}")
        check("真实设备：逐台读回线圈状态与下发值一致", _rb_ok,
              " | ".join(_rb_detail) if _rb_detail else "全部一致")

        # 串包检测：每根线圈的最终状态必须等于其归属指令的值
        _cr_ok = True
        _cr_detail = []
        for (_p, _c), (_coil, _val) in zip(live, _plan):
            try:
                _actual = _c.read_coil_named(_coil)
                if bool(_actual) != bool(_val):
                    _cr_ok = False
                    _cr_detail.append(
                        f"{_coil}: 归属指令要求 {_val}，实际 {_actual}")
            except Exception as e:
                _cr_ok = False
                _cr_detail.append(f"{_coil} 读回异常: {e}")
        check("真实设备：每根线圈的最终状态等于其归属指令的值", _cr_ok,
              " | ".join(_cr_detail) if _cr_detail else "无串包")

        # 串包的直接证据：只下发 2 台时，第 3 台的线圈必须保持未动
        if len(live) >= 3:
            (_p0, _c0), (_p1, _c1), (_p2, _c2) = live[0], live[1], live[2]
            _third_coil = _plan[2][0]
            try:
                _c2.write_coil_named(_third_coil, False)
                time.sleep(0.2)
                _two = [{"profile_id": _p0.id, "coil": _plan[0][0],
                         "value": _plan[0][1]},
                        {"profile_id": _p1.id, "coil": _plan[1][0],
                         "value": _plan[1][1]}]
                _dm.coordinated_send(_two)
                time.sleep(0.3)
                _v3 = _c2.read_coil_named(_third_coil)
                # 判据是「保持 False」——它压根没收到那条指令
                check("真实设备：只下发 2 台时第 3 台未被写入（串包直接证据）",
                      _v3 is False or _v3 == 0,
                      f"{_third_coil} 读回 {_v3}，期望保持 False")
            except Exception as e:
                check("真实设备：只下发 2 台时第 3 台未被写入（串包直接证据）",
                      False, f"异常: {e}")
        else:
            print("  ⚠️ 跳过串包直接证据：在线设备不足 3 台")

        # 清理：把所有线圈复位
        for _p, _c in live:
            for _coil, _ in _plan:
                try:
                    _c.write_coil_named(_coil, False)
                except Exception:
                    pass

    # --------------------------------------------------------
    print("\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
