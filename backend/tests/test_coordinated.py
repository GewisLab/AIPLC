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

    def _timed(self, fn, **kw):
        """桩客户端的 _timed：与真实实现保持同样的参数消费语义。

        【为什么要逐个 pop 掉 keyword-only 参数】
        真实 _timed 自己消费 kind / on_send / resolve，不会转发给底层 write_coil。
        桩如果不 pop，kind="write" 会被当成 write_coil 的关键字参数 → TypeError。

        **桩必须与真实实现保持同样的语义**，否则测试会在桩上通过、
        在真实客户端上失败（这类不一致最难排查）。

        参数说明：
          kind     读写分桶标记（本 PR 新增），见 modbus_client._timed
          on_send  H4 修正：紧邻实际调用前的时刻采样回调
          resolve  锁内参数解析回调：调它拿到 dict 并合并进 kw
                    （用于把地址解析搬进锁内，防「拿旧地址访问新连接」）
          fn       方法名字符串（H5 加固后 _timed 收的是方法名而非 bound method）
                    两种都支持，桩才不会被实现细节绑死
        """
        kw.pop("kind", None)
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


class FailingClient(FakeClient):
    """【2026-10-22 review 修正 —— 错误路径】写入时抛异常的客户端。

    【为什么要专门造一个】
    原来所有用例的FakeClient.write_coil 都**永不抛异常**，
    于是整个文件只覆盖「每台设备都写成功」这一条happy path。
    生产侧 coordinated_send 里的
        marks.append(fut.result(timeout=30))
        errors.append(f"{p.name}: {e}")
    完全没有守护 —— 这两行被删掉、被改穿，测试依然全绿。

    真实场景里写线圈是会失败的：ModbusException（从站无响应/地址越界）、
    断线、超时都可能。所以错误路径必须有用例。
    """

    def __init__(self, profile, exc=None):
        super().__init__(profile)
        self._exc = exc or mc.ModbusError(
            f"模拟写入失败：{profile.id} 从站无响应")

    def write_coil(self, address=None, value=None, device_id=None):
        # 抛之前先记账：如果连「准备写」都没发生，
        # 用例就能区分「抛异常」和「压根没被调度」这两种失败。
        super().write_coil(address=address, value=value, device_id=device_id)
        raise self._exc


def build_manager(actions, profiles, fail_ids=()):
    """构造一个只保留 coordinated_send 所需部分的 DeviceManager。

    【2026-10-22 review 修正 —— 错误路径】
    fail_ids 里的 profile_id 会拿到 FailingClient（写入抛异常），
    其余拿普通 FakeClient，用来构造「一台成功 + 一台抛异常」的场景。
    """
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
            if p.id in fail_ids:
                mgr._clients[p.id] = FailingClient(p)
            else:
                mgr._clients[p.id] = FakeClient(p)
        return mgr._clients[p.id]
    mgr.client_for = client_for
    return mgr, orig_get, orig_cf


def run_coordinated(actions, profiles, fail_ids=()):
    mgr, orig_get, orig_cf = build_manager(actions, profiles, fail_ids)
    try:
        return mgr.coordinated_send(actions)
    except Exception as e:
        # 【2026-10-22 review 修正 —— 错误路径】
        # 生产代码**不应该**把异常放出来：调用方是 HTTP 端点，
        # 一旦异常穿出去就是 500，而不是结构化的
        # {"ok": False, "errors": [...]}。
        # 这里把它转成同形状的返回值，便于统一断言，
        # 同时记录 _raised 以便用例区分「返回 ok=False」与「直接崩」。
        return {"ok": False, "devices": [], "errors": [f"RAISED: {e!r}"],
                "_raised": True}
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
    # 【2026-10-22 review 修正 —— 错误路径守护】
    # 原来这个文件里所有用例的 write_coil 都**永不抛异常**，
    # 只覆盖了「每台设备都写成功」这一条 happy path。
    # 生产代码里这两行没有任何守护：
    #     marks.append(fut.result(timeout=30))
    #     errors.append(f"{p.name}: {e}")
    # 删掉 / 改穿，本文件依然全绿。
    print("\n--- 场景 5：错误路径守护（桩：一台成功 + 一台抛异常）---")

    # ---- 5a：ok 必须为False ----
    r5 = run_coordinated(actions, profiles, fail_ids=("robot",))
    check("有设备写入失败时 ok=False",
          r5.get("ok") is False, str(r5.get("errors")))
    check("异常没有穿出 coordinated_send（未抛到调用方）",
          not r5.get("_raised"), str(r5.get("errors")))

    # ---- 5b：errors 里必须点名失败设备 ----
    errs5 = r5.get("errors") or []
    check("errors 里点名了失败的设备（robot）",
          any("robot" in str(e) for e in errs5), str(errs5))
    check("errors 里带上了异常信息（不是空壳）",
          any("模拟写入失败" in str(e) or "无响应" in str(e) for e in errs5),
          str(errs5))
    check("errors 里没有把成功设备也报成失败",
          not any("PLC" in str(e) for e in errs5), str(errs5))

    # ---- 5c：部分失败不能污染成功的那台 ----
    # 这是最关键的一条：并行下发的一台炸了，
    # 另一台**必须仍然收到自己的 coil**（不能被连累）。
    mgr5, orig_get5, _ = build_manager(actions, profiles, fail_ids=("robot",))
    try:
        mgr5.coordinated_send(actions)
    finally:
        mc.profile_store.get = orig_get5
    plc_recv5 = mgr5._clients["plc"].received
    robot_recv5 = mgr5._clients["robot"].received
    check("成功的那台仍收到 1 条指令",
          len(plc_recv5) == 1, str(plc_recv5))
    check("成功的那台收到的是自己的 robot_running",
          plc_recv5 and plc_recv5[0][0] == "robot_running",
          str(plc_recv5))
    check("失败的那台也走到了写入（抛异常而非被跳过）",
          len(robot_recv5) == 1, str(robot_recv5))

    # ---- 5d：marks 只记成功的设备 ----
    marks5 = r5.get("devices") or []
    mark_ids5 = sorted(m["id"] for m in marks5)
    check("marks 只包含成功的设备（不含 robot）",
          "robot" not in mark_ids5, str(mark_ids5))
    check("marks 包含成功的设备（plc）",
          "plc" in mark_ids5, str(mark_ids5))

    # ---- 5e：两台都失败 → ok=False，errors 有两条 ----
    r5e = run_coordinated(actions, profiles, fail_ids=("plc", "robot"))
    errs5e = r5e.get("errors") or []
    check("两台都失败时 ok=False", r5e.get("ok") is False, str(errs5e))
    check("两台都失败时 errors 有 2 条",
          len(errs5e) == 2, f"{len(errs5e)} 条：{errs5e}")
    check("两台都失败时 marks 为空",
          len(r5e.get("devices") or []) == 0,
          str(r5e.get("devices")))

    # ---- 5f：反向对照 —— 全成功时 errors 必须为空 ----
    # 防止「把 errors 判据写得过宽」导致假绿：
    # 比如把 ok 恒写成 False、或者 errors 恒非空也算通过。
    r5f = run_coordinated(actions, profiles)
    check("反向对照：全成功时 ok=True",
          r5f.get("ok") is True, str(r5f.get("errors")))
    check("反向对照：全成功时 errors 为空",
          not (r5f.get("errors")), str(r5f.get("errors")))

    print("\n--- 场景 6：真实设备物理层验证（需从站在线）---")
    #
    # 【为什么桩测试之外还要这一节】
    # 上面场景 1~5 用的是**桩客户端**，它能证明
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
        #
        # 【2026-10-29 修正 —— 这条注释原本的前提是错的】
        #   原文写「三台共享同一片寄存器空间，不能用『A 读 B 的线圈』来判别归属」，
        #   但这句前提与**同一 hunk 里新加的「第3台保持未动」断言自相矛盾**：
        #   若三台真共享一片寄存器空间，那么给第 1 台写 robot_running
        #   必然同时改掉第 3 台的 robot_running ——
        #   「第 3 台保持未动」这条断言就永远不可能成立。
        #
        #   事实是**各站号的寄存器区互相隔离**（已用真实 Modbus 报文实测：
        #   写站号1.coil1=True 后，站号2/3 的 coil1 读回仍是 False；
        #   反向亦然。依据是 pymodbus 的 ModbusServerContext(devices=...)
        #   为每个 device_id 建立独立的 datastore，
        #   fallback/modbus_slave_simulator.py 正是这样逐站号构建的）。
        #
        #   所以「第 3 台保持未动」这条断言**方向是对的**（它正是串包的直接证据），
        #   但它依赖「各站号隔离」这个前提 ——
        #   而前提写在注释里就等于没验证。下面的探测把它变成实测事实。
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

        # ---------- 隔离性探测（前提实测，不是假设）----------
        # 【2026-10-29 新增 —— 把「各站号寄存器区互相独立」从注释变成事实】
        # 下面的「第 3 台保持未动」断言**依赖**这个前提：
        # 若各站号其实共享一片寄存器空间，给第 1 台写线圈就会连带改掉
        # 第 3 台的同名线圈，那条断言就永远不可能成立 ——
        # 也就是说，前提不成立时这条断言**测不出串包，只会恒失败**。
        #
        # 做法：给第 1 台写一根**别的台不会用**的线圈（fan），
        # 再读第 2 台同一根线圈：
        #   · 读回 False → 隔离成立，后续断言有效；
        #   · 读回 True  → 不隔离，跳过依赖该前提的断言（并说明原因）。
        # 用 fan 而不是 _plan 里的线圈：它不参与本次下发，
        # 不会干扰后面的串包判定，探测完复位即可。
        _iso_ok = True
        _iso_detail = ""
        if len(live) >= 2:
            try:
                (_ip0, _ic0), (_ip1, _ic1) = live[0], live[1]
                _ic0.write_coil_named("fan", True)
                time.sleep(0.2)
                _peek = _ic1.read_coil_named("fan")
                _ic0.write_coil_named("fan", False)      # 探测完立即复位
                if bool(_peek):
                    _iso_ok = False
                    _iso_detail = (
                        f"写 {_ip0.name} 的 fan 后，"
                        f"{_ip1.name} 读到 {bool(_peek)} —— "
                        f"各站号共享寄存器空间")
            except Exception as e:
                _iso_ok = False
                _iso_detail = f"隔离性探测异常: {e}"
        check("真实设备：各站号寄存器区互相隔离（串包断言的前提）",
              _iso_ok, _iso_detail or "写 A 台不影响 B 台")
        if not _iso_ok:
            print(f"  ⚠️ 跳过依赖「站号隔离」的串包断言：{_iso_detail}")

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
        #
        # 【2026-10-23 修正 —— review P3：原来这条断言恒真，捕不到任何东西】
        #
        # 原来读的是 `_plan[2][0]`（第 3 台专属的线圈），期望它保持 False。
        # 但**本次下发只涉及 _plan[0] 与 _plan[1]**，
        # _plan[2] 那根压根没出现在指令里 → 它必然保持 False，断言恒真。
        # 实现就算真存在「用最后一个 action 覆盖所有设备」的串包，
        # 写的也是 _plan[1] 那根，这条断言也察觉不到。
        #
        # 修正（按 review 建议）：读**本次下发真正写过的**那两根线圈，
        # 并先把它们在第 3 台上的初始值置成与下发值**相反**。
        # 这样「下发后仍是原值」才真的说明没被误写。
        #
        # 另外补一条**反向断言**：串包 bug 下第 3 台会被写成
        # 「最后一条 action 的值」，所以只要它的线圈不等于那个值就是好的。
        # 两条一起构成完整证据：既验证「没被写」，也验证「不会被写成别人的值」。
        #
        # 【2026-10-29 修正 —— 这条断言依赖「各站号隔离」，前提不成立时必须跳过】
        # 若各站号其实共享一片寄存器空间，给第 1 台写线圈会连带改掉
        # 第 3 台的同名线圈 —— 那么「第 3 台保持未动」**永远不可能成立**，
        # 这条断言就只会恒失败、测不出任何串包。
        # 所以这里以隔离探测（_iso_ok）的结果为门槛：
        # 隔离成立 → 正常执行；不成立 → 跳过并说明原因，不产出假的失败。
        if len(live) >= 3 and not _iso_ok:
            print("  ⚠️ 跳过串包直接证据：站号未隔离，该断言的前提不成立")
        elif len(live) >= 3:
            (_p0, _c0), (_p1, _c1), (_p2, _c2) = live[0], live[1], live[2]
            try:
                # 第 3 台在这两根线圈上先置成「与下发值相反」
                _sp_detail = []
                _sp_ok = True
                for _coil, _val in (_plan[0], _plan[1]):
                    _c2.write_coil_named(_coil, not _val)
                time.sleep(0.2)
                # 记录初始值（应当与下发值相反）
                _init = {}
                for _coil, _val in (_plan[0], _plan[1]):
                    _init[_coil] = _c2.read_coil_named(_coil)

                _two = [{"profile_id": _p0.id, "coil": _plan[0][0],
                         "value": _plan[0][1]},
                        {"profile_id": _p1.id, "coil": _plan[1][0],
                         "value": _plan[1][1]}]
                _dm.coordinated_send(_two)
                time.sleep(0.3)

                # 判据：第 3 台在这两根线圈上仍是初始值（= 与下发值相反）
                for _coil, _val in (_plan[0], _plan[1]):
                    _after = _c2.read_coil_named(_coil)
                    if bool(_after) != bool(_init[_coil]):
                        _sp_ok = False
                        _sp_detail.append(
                            f"{_coil}: 初始 {_init[_coil]}（下发值应为 "
                            f"{_val}），下发后变成 {_after} → 被误写")
                    if bool(_after) == bool(_val):
                        _sp_ok = False
                        _sp_detail.append(
                            f"{_coil}: 第 3 台被写成了下发值 {_val} → 串包")

                check("真实设备：只下发 2 台时第 3 台在「本次下发的线圈上」"
                      "保持未动（串包直接证据）",
                      _sp_ok,
                      " | ".join(_sp_detail) if _sp_detail
                      else f"两根线圈均保持初始值（"
                           f"{_init[_plan[0][0]]}, {_init[_plan[1][0]]}）")
            except Exception as e:
                check("真实设备：只下发 2 台时第 3 台在「本次下发的线圈上」"
                      "保持未动（串包直接证据）",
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
