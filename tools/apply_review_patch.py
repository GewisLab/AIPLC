#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
把「线圈地址也改在锁内解析 + join 后查 is_alive」这套修复
套用到任意基线的分支上。

【为什么用脚本而不是 git merge-file】
各 PR 是**堆叠分支**，基线各不相同（串行/并行下发、有无 test_timing_metric、
_test_concurrency 断言条数都不同），三方合并产生 27 处冲突，
逐个手工解冲突既慢又容易解错。
而本次修复的**语义**在各分支上完全一致：
  ① _timed 支持 resolve 回调，在锁内、解析客户端引用**之前**执行
  ② coordinated_send 的线圈地址改由 resolve 在锁内解析
  ③ join(timeout) 后查 is_alive
  ④ 测试桩同步 resolve 契约
所以用精确文本替换更稳：每个替换都带上下文字符串，
匹配不上就**报错退出**（绝不静默跳过）。

用法：python tools/apply_review_patch.py
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)

APPLIED = []
SKIPPED = []


def patch(path: str, old: str, new: str, label: str, optional: bool = False) -> None:
    """做一次精确文本替换。匹配不上就报错退出（除非 optional）。"""
    p = os.path.join(ROOT, path)
    if not os.path.exists(p):
        SKIPPED.append(f"{path} :: {label}（文件不存在）")
        return
    s = io.open(p, encoding="utf-8").read()
    if new in s:
        SKIPPED.append(f"{path} :: {label}（已是新形态，跳过）")
        return
    if old not in s:
        if optional:
            SKIPPED.append(f"{path} :: {label}（该分支无此形态，跳过）")
            return
        print(f"✗ 匹配失败：{path} :: {label}")
        print("  期望片段：", old.strip().splitlines()[0][:100])
        sys.exit(1)
    s = s.replace(old, new, 1)
    io.open(p, "w", encoding="utf-8", newline="\n").write(s)
    APPLIED.append(f"{path} :: {label}")


# ============================================================
# ① modbus_client.py —— _timed 支持 resolve
# ============================================================
MC = "backend/app/device/modbus_client.py"

# ①-1 签名加 resolve
patch(MC,
      "def _timed(self, method_name: str, *args, on_send=None, **kwargs):",
      "def _timed(self, method_name: str, *args, on_send=None, resolve=None, **kwargs):",
      "_timed 签名加 resolve")

# ①-2 锁内：先 resolve，再解析客户端引用
patch(MC,
      """            with self._lock:
                # ⚠️ 必须在锁内解析：self._client 可能刚被 _rebuild_client 换掉
                func = getattr(self._client, method_name)""",
      """            with self._lock:
                # ⚠️ 顺序很重要：先 resolve（锁内解析地址等实参），
                # **再**解析客户端引用。
                # 因为 resolve 里可能会触发档案切换（换档案 → 换连接），
                # 若先取了 func 再 resolve，拿到的就是**已被换掉的旧客户端**
                # （socket 已关闭 → SocketClosedError）。
                # 现在的顺序保证：地址、站号、客户端引用三者同源同刻。
                #
                # ⚠️ 地址等实参也要在锁内解析：
                # 调用方若在外面算好 address，切档案瞬间就会
                # 「用旧档案的地址写新连接」。resolve 回调在锁内执行。
                if resolve is not None:
                    resolved = resolve()
                    if resolved:
                        kwargs.update(resolved)
                # ⚠️ 必须在锁内解析：self._client 可能刚被 _rebuild_client 换掉
                func = getattr(self._client, method_name)""",
      "_timed 锁内先 resolve 再取客户端")

# ①-3 文档补充（插在 device_id 说明段之后）
patch(MC,
      """           现在调用点传 device_id=None（或干脆不传），
           由 _timed 在锁内取当前的 self._slave_id。
        \"\"\"""",
      """           现在调用点传 device_id=None（或干脆不传），
           由 _timed 在锁内取当前的 self._slave_id。

        【2026-10-22 review 加固 —— resolve：地址等实参也必须在锁内解析】
        上面两个问题都源于同一件事：**实参在进函数之前就求值了**。
        device_id 已经改成锁内自动填，但**地址**（address）此前仍是
        调用方在外面算好的：

            addr = cli._map("coils", act["coil"])   # ← 锁外读档案地址表
            cli._timed('write_coil', address=addr, ...)

        `_map()` 读的是 `self._profile.address_map` ——
        切档案时档案与地址表会一起被换掉。于是存在这样的窗口：
            线程A: 锁外算出 addr（**旧档案**的地址）
            线程B: switch_profile() → 换档案 → 换连接
            线程A: 拿锁 → 用**旧地址**写**新连接** → 写到了错误的线圈

        锁挡不住这一下，因为被换掉的是地址表本身。
        修法：新增 keyword-only 参数 `resolve` ——
        它是一个**回调**，在**锁内**被调用，返回要合并进 kwargs 的字典。
        调用方把「怎么算地址」交给 _timed，由它在锁内执行：

            cli._timed('write_coil',
                       resolve=lambda: {"address": cli._map("coils", act["coil"])},
                       ...)

        这样地址、站号、客户端引用三者**同源同刻**，
        不会再出现「旧地址写新连接」。
        \"\"\"""",
      "_timed 文档补充 resolve 说明")

# ①-4 coordinated_send：串行版
patch(MC,
      """                addr = cli._map("coils", act["coil"])
                # 【H5 加固 2026-10-22】传方法名而不是 bound method ——
                # 这里跨客户端调用（cli 不是 self），所以要在 cli 自己的锁内
                # 解析它当前的客户端引用，否则切档案时可能用到已关闭的旧客户端。
                cli._timed('write_coil',
                           address=addr, value=bool(act["value"]))""",
      """                # 【2026-10-22 review 加固 —— 地址也必须在锁内解析】
                # 原来这里写的是：
                #     addr = cli._map("coils", act["coil"])      ← 锁外
                #     cli._timed('write_coil', address=addr, ...)
                # `_map()` 读的是 cli._profile.address_map，
                # 而 switch_profile() 会在锁内把档案连同地址表一起换掉。
                # 于是切档瞬间会出现：
                #     线程A: 锁外算出 addr（旧档案的地址）
                #     线程B: switch_profile() → 换档案 + 换连接
                #     线程A: 进锁 → 用**旧地址**写**新连接** → 写错线圈
                # 锁挡不住，因为被换掉的是地址表本身。
                # 现在把「怎么算地址」交给 _timed，由它在**锁内**执行：
                # 地址、站号、客户端引用三者同源同刻。
                #
                # 【H5 加固 2026-10-22】传方法名而不是 bound method ——
                # 这里跨客户端调用（cli 不是 self），所以要在 cli 自己的锁内
                # 解析它当前的客户端引用，否则切档案时可能用到已关闭的旧客户端。
                #
                # device_id 同样**不显式传** —— 实参会锁外求值；
                # 传 None 让 _timed 在锁内取 cli 当前的 _slave_id。
                cli._timed('write_coil',
                           resolve=lambda: {
                               "address": cli._map("coils", act["coil"])},
                           value=bool(act["value"]),
                           device_id=None)""",
      "coordinated_send（串行版）地址改在锁内解析", optional=True)

# ①-5 coordinated_send：并行版（master 形态）
patch(MC,
      """            send_at = [0.0]        # 用列表包一下，供闭包回填
            addr = cli._map("coils", act["coil"])""",
      """            send_at = [0.0]        # 用列表包一下，供闭包回填
            # 【2026-10-22 review 加固 —— 地址也必须在锁内解析】
            # 原来这里写的是：
            #     addr = cli._map("coils", act["coil"])      ← 锁外
            #     cli._timed('write_coil', address=addr, ...)
            # `_map()` 读的是 cli._profile.address_map，
            # 而 switch_profile() 会在锁内把档案连同地址表一起换掉。
            # 于是切档瞬间会出现：
            #     线程A: 锁外算出 addr（旧档案的地址）
            #     线程B: switch_profile() → 换档案 + 换连接
            #     线程A: 进锁 → 用**旧地址**写**新连接** → 写错线圈
            # 锁挡不住，因为被换掉的是地址表本身。
            # 现在把「怎么算地址」交给 _timed，由它在**锁内**执行：
            # 地址、站号、客户端引用三者同源同刻。""",
      "coordinated_send（并行版）注释说明", optional=True)

patch(MC,
      """            cli._timed('write_coil',
                       address=addr, value=bool(act["value"]),
                       device_id=cli._slave_id,
                       on_send=lambda: send_at.__setitem__(
                           0, time.perf_counter()))""",
      """            #
            # device_id 同样**不显式传** —— 实参会锁外求值；
            # 传 None 让 _timed 在锁内取 cli 当前的 _slave_id。
            cli._timed('write_coil',
                       resolve=lambda: {
                           "address": cli._map("coils", act["coil"])},
                       value=bool(act["value"]),
                       device_id=None,
                       on_send=lambda: send_at.__setitem__(
                           0, time.perf_counter()))""",
      "coordinated_send（并行版）地址改在锁内解析", optional=True)


# ============================================================
# ② test_concurrency.py —— join 后查 is_alive
# ============================================================
TC = "backend/tests/test_concurrency.py"

patch(TC,
      """def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))
""",
      """def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def join_all(threads, timeout: float, label: str) -> bool:
    \"\"\"join 所有线程并检查它们**真的结束了**。

    【2026-10-22 review 修正 —— join(timeout) 后必须查 is_alive】
    原来只写 `t.join(timeout=5)`：
      - join 超时**不会抛异常**，也不改变返回值；
      - 线程如果死锁（真死锁时 RLock 变回 Lock 就会发生），
        join 到期后线程仍活着，**测试却照样往下走、照样报 PASS**。

    也就是说：**死锁会被统计成 PASS** —— 这是最坏的失败模式，
    因为它让整个套件在出问题时依然显示全绿。

    现在 join 完逐个查 `is_alive()`，还有活着的就是死锁 → 报 FAIL。
    \"\"\"
    for t in threads:
        t.join(timeout=timeout)
    alive = [t for t in threads if t.is_alive()]
    if alive:
        print(f"[{FAIL}] {label}：{len(alive)} 个线程在 join 超时后仍存活"
              f"（死锁！）")
        return False
    return True
""",
      "新增 join_all 辅助函数")

# 场景 1
patch(TC,
      """    stop.set()
    for t in threads:
        t.join(timeout=3)

    check("并发读写无异常", not errors, str(errors[:2]))""",
      """    stop.set()
    alive1 = join_all(threads, 3, "场景 1 工作线程")

    check("场景 1 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive1, "有线程 join 超时后仍存活")
    check("并发读写无异常", not errors, str(errors[:2]))""",
      "场景 1 join 后查 is_alive")

# 场景 2
patch(TC,
      """    stop2.set()
    for t in ths:
        t.join(timeout=5)

    check(f"切档案期间读取未撞上已关闭的 socket（{reads_ok[0]} 次成功读取）",""",
      """    stop2.set()
    alive2 = join_all(ths, 5, "场景 2 工作线程")

    check("场景 2 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive2, "有线程 join 超时后仍存活")
    check(f"切档案期间读取未撞上已关闭的 socket（{reads_ok[0]} 次成功读取）",""",
      "场景 2 join 后查 is_alive")

# 场景 3b
patch(TC,
      """    ts3b.join(timeout=10)
    stop3b.set()
    for t in tp:
        t.join(timeout=3)
""",
      """    ts3b.join(timeout=10)
    stop3b.set()
    alive3b = join_all(tp, 3, "场景 3b 探针线程")

    check("场景 3b 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive3b, "有线程 join 超时后仍存活")
    check("场景 3b 切档线程正常退出（否则死锁会被统计成 PASS）",
          not ts3b.is_alive(), "切档线程 join 超时后仍存活")
""",
      "场景 3b join 后查 is_alive")

# 场景 6
patch(TC,
      """    stop6.set()
    for t in t6:
        t.join(timeout=5)

    check(f"高强度切档下读取零异常（{reads6[0]} 次成功）",""",
      """    stop6.set()
    alive6 = join_all(t6, 5, "场景 6 工作线程")

    check("场景 6 工作线程全部正常退出（否则死锁会被统计成 PASS）",
          alive6, "有线程 join 超时后仍存活")
    check(f"高强度切档下读取零异常（{reads6[0]} 次成功）",""",
      "场景 6 join 后查 is_alive")


# ============================================================
# ③ 测试桩同步 resolve 契约
# ============================================================
STUB_RESOLVE = """
{ind}# 【2026-10-22 review 加固】resolve 也要支持 ——
{ind}# 真实实现里它是 keyword-only 的「锁内参数解析」回调：
{ind}# 调它拿到一个 dict，合并进 kwargs（用于把地址解析搬进锁内）。
{ind}# 桩不 pop 的话，resolve 会被当成 write_coil 的实参传下去。
{ind}resolve = kw.pop('resolve', None)
{ind}if resolve is not None:
{ind}    extra = resolve()
{ind}    if extra:
{ind}        kw.update(extra)
"""


def patch_stub_resolve(path: str) -> None:
    """给测试文件里的 _timed 桩加上 resolve 支持。

    各分支的桩形态不一样（有的有 on_send、有的没有），
    所以按「_timed 函数体内」定位插入点，而不是整段文本替换。
    """
    p = os.path.join(ROOT, path)
    if not os.path.exists(p):
        SKIPPED.append(f"{path} :: 测试桩同步 resolve 契约（文件不存在）")
        return
    s = io.open(p, encoding="utf-8").read()
    if "def _timed(" not in s:
        SKIPPED.append(f"{path} :: 测试桩同步 resolve 契约（无 _timed 桩）")
        return
    if "kw.pop('resolve'" in s:
        SKIPPED.append(f"{path} :: 测试桩同步 resolve 契约（已是新形态）")
        return
    lines = s.split("\n")
    out = []
    i = 0
    n = len(lines)
    done = False
    while i < n:
        out.append(lines[i])
        if not done and "def _timed(" in lines[i]:
            # 找到 _timed 函数体：跳过 docstring，直到第一个非注释代码行
            j = i + 1
            body_indent = None
            while j < n:
                ln = lines[j]
                st = ln.strip()
                if st.startswith(('"""', "'''")):
                    # 跳过 docstring
                    q = st[:3]
                    if st.count(q) >= 2 and len(st) > 3:
                        j += 1
                        break
                    j += 1
                    while j < n and q not in lines[j]:
                        j += 1
                    j += 1
                    break
                if st and not st.startswith("#"):
                    body_indent = len(ln) - len(ln.lstrip())
                    break
                j += 1
            # 把 i+1 .. j-1 先原样输出
            out.extend(lines[i + 1:j])
            if body_indent is None:
                body_indent = 8
            ind = " " * body_indent
            out.append(STUB_RESOLVE.format(ind=ind).rstrip("\n"))
            i = j
            done = True
            continue
        i += 1
    if not done:
        print(f"✗ 匹配失败：{path} :: 测试桩同步 resolve 契约"
              f"（找不到 _timed 函数体）")
        sys.exit(1)
    io.open(p, "w", encoding="utf-8", newline="\n").write("\n".join(out))
    APPLIED.append(f"{path} :: 测试桩同步 resolve 契约")


for f in ("backend/tests/test_coordinated.py",
          "backend/tests/test_timing_metric.py",
          "backend/tests/test_lint_hardening.py"):
    patch_stub_resolve(f)


# ============================================================
# ④ test_lint_hardening.py / test_motion_calc.py —— daemon + is_alive
# ============================================================
patch("backend/tests/test_lint_hardening.py",
      """    ts = [threading.Thread(target=bump) for _ in range(N_THREADS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)
""",
      """    # 【2026-10-22 review 修正】工作线程必须 daemon=True ——
    # 否则真死锁时进程会**永久挂住**而不是报 FAIL。
    ts = [threading.Thread(target=bump, daemon=True)
          for _ in range(N_THREADS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)
    # join 超时不会抛异常，线程还活着就是死锁 —— 必须查 is_alive。
    alive = [t for t in ts if t.is_alive()]
    check("并发统计工作线程全部正常退出（否则死锁会被统计成 PASS）",
          not alive, f"{len(alive)} 个线程 join 超时后仍存活")
""",
      "test_lint_hardening：daemon + is_alive")

patch("backend/tests/test_motion_calc.py",
      """threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("多线程并发无异常", not _errors, f"错误={_errors}")""",
      """# 【2026-10-22 review 修正】daemon=True ——
# 万一真死锁，进程能退出并报 FAIL，而不是永久挂住。
threads = [threading.Thread(target=worker, args=(i,), daemon=True)
           for i in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join(timeout=10)
# join 超时不抛异常，线程还活着就是死锁 —— 必须查 is_alive。
_alive = [t for t in threads if t.is_alive()]
check("多线程全部正常退出（否则死锁会被统计成 PASS）",
      not _alive, f"{len(_alive)} 个线程 join 超时后仍存活")
check("多线程并发无异常", not _errors, f"错误={_errors}")""",
      "test_motion_calc：daemon + is_alive")


# ============================================================
# ⑤ test_coordinated.py —— 补 _stats_lock 桩
# ============================================================
# 【2026-10-22】上一轮把 L2 的 _stats_lock 传播到本分支时，
# 漏了 test_coordinated.py 里手工构造 DeviceManager 的桩 ——
# 桩没补 _stats_lock，coordinated_send 里的
# `with self._stats_lock:` 会抛 AttributeError，
# 该套件在本分支**基线就是失败的**。
patch("backend/tests/test_coordinated.py",
      """    mgr._lock = __import__("threading").Lock()
    mgr._stats = {""",
      """    mgr._lock = __import__("threading").Lock()
    # 【2026-10-22】L2 加固引入的独立 _stats_lock，
    # 手工构造 DeviceManager 的桩必须补上。
    mgr._stats_lock = __import__("threading").Lock()
    mgr._stats = {""",
      "test_coordinated 桩补 _stats_lock", optional=True)


# ============================================================
# ⑥ test_concurrency.py —— 守护「地址也在锁内解析」
# ============================================================
NEW_GUARDS = '''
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
    csrc = inspect.getsource(mc.DeviceManager.coordinated_send)
    # 注释里保留了「旧写法」的示例，所以要**剥掉注释**再查，
    # 否则会把说明文字当成残留代码。
    csrc_code = "\\n".join(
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
    # resolve 必须在**解析客户端引用之前**执行 ——
    # 否则 resolve 里触发切档时，拿到的还是已被换掉的旧客户端。
    getattr_at = src.find("func = getattr(self._client, method_name)")
    check("resolve 在解析客户端引用之前执行（避免用到旧连接）",
          res_at >= 0 and getattr_at >= 0 and res_at < getattr_at,
          f"resolve@{res_at} getattr@{getattr_at}")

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
'''

patch(TC,
      """    check("调用点已无「锁外传 bound method」的写法",
          not leftovers, str(leftovers[:2]))
""",
      """    check("调用点已无「锁外传 bound method」的写法",
          not leftovers, str(leftovers[:2]))
""" + NEW_GUARDS,
      "新增守护「地址在锁内解析」的断言", optional=True)


# ============================================================
# ⑦ test_concurrency.py —— 场景 7：旧地址写新连接
# ============================================================
SCENARIO7 = '''
    # --------------------------------------------------------
    print("\\n--- 场景 7：切档时不能「旧地址写新连接」---")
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
'''

patch(TC,
      """    # --------------------------------------------------------
    print("\\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)""",
      SCENARIO7 + """
    # --------------------------------------------------------
    print("\\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)""",
      "新增场景 7：旧地址写新连接", optional=True)


# ============================================================
# ⑧ test_concurrency.py —— 桩要能记录写线圈时的地址与档案
# ============================================================
patch(TC,
      """        self.calls = 0
        self.violations = 0""",
      """        self.calls = 0
        self.violations = 0
        # 【2026-10-22 review 加固】记录每次写线圈时的
        # （地址, 当时客户端所属档案 id），用来检测
        # 「旧地址写新连接」这种错配。
        self.writes: list[tuple] = []
        # 指向被测的 ModbusDeviceClient（由 make_client 填），
        # 桩在写的时候读它当前的 _profile。
        self.owner = None""",
      "ConcurrencyDetector 记录 writes", optional=True)

patch(TC,
      """    def write_coil(self, **kw):
        self._check_alive()
        self.det.enter()
        time.sleep(0.003)
        self.det.leave()
        return _FakeRR([0])""",
      """    def write_coil(self, **kw):
        self._check_alive()
        self.det.enter()
        time.sleep(0.003)
        self.det.leave()
        # 【2026-10-22 review 加固】记录「写到了哪个地址」与
        # 「写的时候客户端属于哪个档案」——
        # 两者不一致就是「旧地址写新连接」。
        owner = getattr(self.det, "owner", None)
        pid = getattr(getattr(owner, "_profile", None), "id", None)
        self.det.writes.append((kw.get("address"), pid))
        return _FakeRR([0])""",
      "FakePymodbus.write_coil 记录地址与档案", optional=True)

patch(TC,
      """    c._profile = FakeProfile()
    c._client = FakePymodbus(detector)""",
      """    c._profile = FakeProfile()
    c._client = FakePymodbus(detector)
    # 【2026-10-22 review 加固】让桩知道被测客户端是谁 ——
    # 写线圈时要记录「写的时候属于哪个档案」，
    # 才能检测「旧地址写新连接」。
    detector.owner = c""",
      "make_client 绑定 detector.owner", optional=True)

patch(TC,
      """    def __init__(self, pid="dev1", name="测试设备", role="plc"):
        self.id = pid
        self.name = name
        self.role = role
        self.host = "127.0.0.1"
        self.port = 502
        self.slave_id = 1""",
      """    def __init__(self, pid="dev1", name="测试设备", role="plc",
                 address_map=None):
        self.id = pid
        self.name = name
        self.role = role
        self.host = "127.0.0.1"
        self.port = 502
        self.slave_id = 1""",
      "FakeProfile 支持 address_map 参数", optional=True)

patch(TC,
      """        # 导致场景 2 根本没跑到真正的并发点上。
        self.address_map = {}""",
      """        # 导致场景 2 根本没跑到真正的并发点上。
        # 【2026-10-22 review 加固】address_map 可传 ——
        # 不同档案给不同的线圈地址，用来检测「旧地址写新连接」。
        self.address_map = address_map if address_map is not None else {}""",
      "FakeProfile 用传入的 address_map", optional=True)

patch(TC,
      """    check("所有测试桩都已同步「按方法名分发」的新 _timed 契约",
          not stale_stubs, "未同步: " + ", ".join(stale_stubs))""",
      """    check("所有测试桩都已同步「按方法名分发」的新 _timed 契约",
          not stale_stubs, "未同步: " + ", ".join(stale_stubs))

    # 【2026-10-22 review 加固】resolve 契约也要同步 ——
    # 真实实现的 resolve 是 keyword-only 回调，不 pop 掉的话
    # 它会被当成底层 write_coil 的实参传下去（TypeError），
    # 或者更糟：静默不生效，让测试以为走通了新路径。
    stale_resolve = []
    for f in sorted(glob.glob(_os.path.join(tests_dir, "test_*.py"))):
        src2 = io.open(f, encoding="utf-8").read()
        if "def _timed(" not in src2:
            continue
        if "resolve" not in src2:
            stale_resolve.append(_os.path.basename(f))
    check("所有测试桩都已同步 resolve 回调契约",
          not stale_resolve, "未同步: " + ", ".join(stale_resolve))""",
      "新增「所有桩同步 resolve 契约」检查", optional=True)


# ============================================================
# 校验：串行版与并行版至少要有一个被改到
_mc = io.open(os.path.join(ROOT, MC), encoding="utf-8").read()
if "resolve=lambda:" not in _mc:
    print("✗ 校验失败：modbus_client.py 里没有 resolve=lambda —— "
          "串行版与并行版的补丁都没命中")
    sys.exit(1)

print("\n===== 已应用 =====")
for a in APPLIED:
    print("  ✓", a)
print("===== 已跳过 =====")
for s in SKIPPED:
    print("  -", s)
print(f"\n合计：应用 {len(APPLIED)} 项，跳过 {len(SKIPPED)} 项")
