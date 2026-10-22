"""
前端转义与统计并发保护测试 —— issue #8 · L1 + L2

【为什么需要这个测试】
### L1：innerHTML 注入
`app.js` 里多处把后端返回的字符串直接拼进 innerHTML。
最危险的一处是报警历史：
    tr.innerHTML = `<td><span class="lvl-tag"
        style="background:${h.color}">${h.level_name}</span></td>`
h.color 插进的是**属性值** —— 内容里只要有一个双引号
就能闭合属性、塞进 onmouseover 之类的事件处理器。

目前这些字段都来自自家后端的固定文案，**当前不可利用**；
但这是"当前安全"而非"结构上安全" ——
一旦接入 LLM 输出或外部接口数据，就会立刻变成可利用的 XSS。

### L2：统计计数缺并发保护
`DeviceManager._stats` 的复合读改写（+= / append / 截断）没有锁。
CPython 里不该依赖 GIL 保证复合操作的原子性。

【2026-10-22 加固 —— 上一版测试有效性不足】
review 指出五条问题，这里都改了：

1. **硬编码绝对路径** `D:\\new-ai-robot-competition\\...`
   —— 换机器/换目录直接崩，CI 上不可用。
   改为**从本文件位置推导**项目根，不依赖任何绝对路径。
2. **hasattr 恒假** —— `DeviceManager.__new__()` 造的对象
   本来就没有 `_stats_lock` 属性（那是 `__init__` 里建的），
   所以 `hasattr(mgr, "_stats_lock")` **永远为 False**，
   断言实际靠的是后面的字符串搜索，hasattr 那一半形同虚设。
   改为直接检查**生产类的源码**里有没有这个属性。
3. **node 段跑的是 esc 副本** —— 原来在测试里内嵌了一份 esc 实现，
   测的是副本，**生产代码改了它也不会被发现**。
   改为**从 app.js 抽出真实的 esc 函数**再执行。
4. **node 子进程无失败处理** —— node 没装/脚本报错时
   `r.stdout` 是空的，`json.loads('')` 抛异常，测试直接崩而不是报 FAIL。
   改为检查 returncode，失败时给出可读信息。
5. **重复赋值** `_stats_lock = threading.Lock()` 写了两遍。
6. **并发检查自建临界区** —— 原来测试自己
   `with mgr2._stats_lock:` 加锁再断言，测的是**测试自己的锁**，
   不是生产代码的锁。改为**调用生产代码的方法**来触发更新。

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_lint_hardening.py
"""

import sys
import os
import threading
import time
import json
import subprocess
import re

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
# 路径：全部从本文件位置推导，不写死任何绝对路径
# ============================================================
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
APP_JS = os.path.join(ROOT, "web", "static", "js", "app.js")
MODBUS_PY = os.path.join(ROOT, "backend", "app", "device", "modbus_client.py")


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def main() -> int:
    print("=" * 70)
    print("  前端转义与统计并发保护测试（issue #8 · L1 + L2）")
    print("=" * 70)

    # --------------------------------------------------------
    print("\n--- L1：关键 innerHTML 拼接点必须转义 ---")
    app = read_text(APP_JS)

    # 报警历史的属性注入点
    check("报警历史 h.color 已转义（属性注入防护）",
          "style=\"background:${esc(h.color)}\"" in app)
    check("报警历史 h.detail 已转义",
          "<td>${esc(h.detail)}</td>" in app)
    check("报警历史 h.level_name 已转义",
          "${esc(h.level_name)}" in app)
    check("报警历史 h.name 已转义",
          "${esc(h.name)}" in app)
    check("报警历史 h.started_at_text 已转义",
          "${esc(h.started_at_text)}" in app)

    # AI 状态
    check("AI 状态 s.provider 已转义", "esc(s.provider)" in app)
    check("AI 状态 s.model 已转义", "esc(s.model)" in app)

    # 外设控制
    check("外设控制 r.device_name 已转义", "esc(r.device_name)" in app)
    check("外设控制 r.state 已转义", "esc(r.state)" in app)

    # 之前 review 修过的那几处不能被改回去
    check("一致性验证错误信息用 cvSetHtml + esc",
          "cvSetHtml('cvWarn', '验证失败：' + esc(e.message)" in app)
    check("轨迹优化错误信息用 cvSetHtml + esc",
          "cvSetHtml('tjError', '<div class=\"cv-warn\">优化失败：' + esc(e.message)" in app)
    check("运动学方法加载失败用 cvSetHtml + esc",
          "cvSetHtml('cvMethods', '<div class=\"cv-warn\">加载失败：' + esc(e.message)" in app)
    # 兜底：cvSetText / cvSetHtml 的调用里不应有未转义的 e.message。
    # 判据要准：`esc(e.message)` 是**已转义**的，不能误报。
    # 做法：先去掉所有 `esc(e.message)`，再找剩下的裸 e.message。
    import re as _re
    stripped = app.replace("esc(e.message)", "")
    unescaped = _re.findall(
        r"cvSet(?:Text|Html)\([^;]*?(?<![a-z])e\.message(?![a-z])", stripped)
    check("没有任何 cvSetText/cvSetHtml 调用直接插未转义的 e.message",
          not unescaped, str(unescaped[:2]))

    # --------------------------------------------------------
    print("\n--- L1：转义函数本身有效（跑生产代码里的真实 esc）---")
    # 【2026-10-22 加固】原来在测试里内嵌了一份 esc 副本，
    # 测的是副本 —— 生产代码改了它不会被发现。
    # 现在**从 app.js 里抽出真实的 esc 函数**再执行。
    m = re.search(r"function esc\(s\)\s*\{.*?\n\}", app, re.S)
    if not m:
        check("能从 app.js 抽出 esc 函数", False, "未找到 function esc(s){...}")
    else:
        real_esc = m.group(0)
        node_script = (
            real_esc + "\n"
            "const payload = '\"><img src=x onerror=alert(1)>';\n"
            "const out = esc(payload);\n"
            "console.log(JSON.stringify({\n"
            "  hasTag: /<img/i.test(out),\n"
            "  hasQuote: out.includes('\"'),\n"
            "  hasAmp: out.includes('&'),\n"
            "  len: out.length,\n"
            "}));\n"
        )
        try:
            r = subprocess.run(["node", "-e", node_script],
                               capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as e:
            # 【2026-10-22 加固】node 不可用时不能崩，要报 FAIL
            check("能启动 node 执行生产代码的 esc", False, f"node 不可用: {e}")
        else:
            # 【2026-10-22 加固】检查子进程返回码：
            # 原来 node 脚本报错时 stdout 为空，json.loads 会抛异常，
            # 测试直接崩掉而不是报 FAIL。
            if r.returncode != 0:
                check("node 脚本执行成功", False,
                      f"returncode={r.returncode} {r.stderr.strip()[:120]}")
            else:
                check("node 脚本执行成功", True)
                try:
                    d = json.loads(r.stdout.strip().split("\n")[-1])
                    check("属性注入 payload 的引号被转义",
                          d["hasQuote"] is False, str(d))
                    check("属性注入 payload 的标签被转义",
                          d["hasTag"] is False, str(d))
                    check("属性注入 payload 的 & 被转义",
                          d["hasAmp"] is True, str(d))
                except (ValueError, KeyError, IndexError) as e:
                    check("node 输出可解析", False, f"{e}: {r.stdout[:120]}")

    # --------------------------------------------------------
    print("\n--- L2：_stats 有独立锁（查生产类源码）---")
    # 【2026-10-22 加固】原来用 hasattr(mgr, "_stats_lock") ——
    # 但 mgr 是 __new__ 造出来的，本来就没有这个属性，
    # hasattr 永远为 False，断言实际靠后面的字符串搜索。
    # 现在直接查**生产类**的源码。
    mod_src = read_text(MODBUS_PY)
    import inspect as _insp
    check("DeviceManager.__init__ 里定义了 _stats_lock",
          re.search(r"self\._stats_lock\s*=\s*threading\.\w+\(\)", mod_src) is not None)
    check("_stats_lock 与保护 _clients 的 _lock 是不同的锁",
          "self._lock = threading.Lock()" in mod_src
          and "self._stats_lock = threading.Lock()" in mod_src)
    _gbody = _insp.getsource(mc.DeviceManager.get_stats)
    check("get_stats 读取时持 _stats_lock",
          "with self._stats_lock:" in _gbody,
          "get_stats 方法体内没找到 with self._stats_lock:")
    # ⚠️ 原来的判据是 `def coordinated_send.*?with self._stats_lock:` ——
    # `.*?` 会**跨过方法边界**匹配到后面 get_stats 里的锁，
    # 所以就算把 coordinated_send 里的锁删掉，这条**照样 PASS**（假阳性）。
    # 现在用 AST 精确取出**该方法自己的**源码再找锁。
    _cbody = _insp.getsource(mc.DeviceManager.coordinated_send)
    check("coordinated_send 更新统计时持 _stats_lock",
          "with self._stats_lock:" in _cbody,
          "coordinated_send 方法体内没找到 with self._stats_lock:")

    # --------------------------------------------------------
    # --------------------------------------------------------
    print("\n--- L2-b：手工构造的 DeviceManager 桩不应崩溃 ---")
    # 【2026-10-22 review 修正 —— 阻塞项】
    # L2 加固给 DeviceManager 引入了独立的 `_stats_lock`，
    # 而 coordinated_send / get_stats 会**无条件**用到它。
    # 于是任何**手工构造**（绕过 __init__）的 DeviceManager 桩
    # 一调这两个方法就崩：
    #     AttributeError: 'DeviceManager' object has no attribute '_stats_lock'
    #
    # 上一轮的修法是「在每个桩里手动补 `mgr._stats_lock = ...`」——
    # 那只是把问题从「现在崩」推迟到「下次加属性又崩」，
    # 而且崩在**用例之外**，整个测试文件直接挂掉，很难定位。
    #
    # 现在生产代码用 __getattr__ 惰性补齐，
    # 所以这里的桩**故意不补** _stats_lock / _stats ——
    # 如果哪天惰性兜底被删掉，这里立刻会崩（而不是别的用例崩）。
    mgr2b = mc.DeviceManager.__new__(mc.DeviceManager)
    mgr2b._lock = threading.Lock()
    mgr2b._clients = {}
    # 故意**不设** _stats_lock 与 _stats —— 验证惰性兜底生效
    try:
        gs2b = mgr2b.get_stats()
        get_stats_ok = True
        gs2b_err = ""
    except Exception as e:      # noqa: BLE001
        get_stats_ok = False
        gs2b_err = f"{type(e).__name__}: {e}"
    check("缺 _stats_lock 的桩调 get_stats 不崩（惰性兜底生效）",
          get_stats_ok, gs2b_err)
    check("惰性补齐后统计字段齐全",
          get_stats_ok and gs2b.get("coordinated_total") == 0
          and gs2b.get("timing_errors") is None,
          str(gs2b) if get_stats_ok else gs2b_err)
    # 其它属性缺失仍然必须抛 AttributeError ——
    # 惰性兜底不能变成「什么都悄悄补」的黑洞。
    try:
        mgr2b._definitely_not_exist
        other_raises = False
        other_err = "没有抛 AttributeError"
    except AttributeError:
        other_raises = True
        other_err = ""
    except Exception as e:      # noqa: BLE001
        other_raises = False
        other_err = f"抛的是 {type(e).__name__} 而非 AttributeError"
    check("非白名单属性缺失仍抛 AttributeError（兜底不掩盖真 bug）",
          other_raises, other_err)
    # 生产代码的 __getattr__ 必须在源码里明确列出白名单，
    # 避免以后有人写成「缺啥补啥」。
    _ga = _insp.getsource(mc.DeviceManager.__getattr__)
    check("__getattr__ 只兜底 _stats_lock 与 _stats 两个白名单属性",
          "_stats_lock" in _ga and "_stats" in _ga
          and "raise AttributeError" in _ga,
          "__getattr__ 源码里没看到白名单或 raise AttributeError")

    # --------------------------------------------------------
    print("\n--- L2：并发更新统计不丢计数（走生产代码路径）---")
    # 【2026-10-22 加固】原来测试自己 `with mgr2._stats_lock:` 加锁，
    # 测的是**测试自己的锁**，不是生产代码的锁 ——
    # 就算生产代码忘了加锁，这个测试照样通过。
    # 现在改成调用**生产代码自己的方法**来触发统计更新。
    mgr2 = mc.DeviceManager.__new__(mc.DeviceManager)
    mgr2._lock = threading.Lock()
    # 【2026-10-22】L2 加固引入的独立 _stats_lock，
    # 手工构造 DeviceManager 的桩必须补上。
    mgr2._stats_lock = threading.Lock()
    mgr2._stats = {"connect_ok": 0, "connect_fail": 0,
                   "coordinated_total": 0, "timing_errors": []}
    mgr2._clients = {}

    # ---- 桩：让 coordinated_send 能跑起来（不连真实设备）----
    class _FakeProfile:
        id = "p1"
        name = "桩设备"
        role = "robot"
        host = "127.0.0.1"
        port = 502
        slave_id = 1

    class _StubClient:
        """coordinated_send 用的假客户端。

        必须支持 H5 加固后的新契约：_timed 收**方法名**，
        且支持 on_send 回调（keyword-only，不透传给底层）。
        """
        connected = True
        _slave_id = 1
        target = "127.0.0.1:502"

        def _map(self, kind, name):
            return {"robot_running": 1, "gripper_close": 2}[name]

        def _timed(self, fn, **kw):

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
            if on_send is not None:
                on_send()
            if isinstance(fn, str):
                getattr(self._client, fn)(**kw)
            else:
                fn(**kw)
            return None

        def __init__(self):
            self._client = self

        def write_coil(self, **kw):
            return None

    prof2 = _FakeProfile()
    cli2 = _StubClient()
    acts2 = [{"profile_id": "p1", "coil": "robot_running", "value": True}]

    # 打桩 profile_store.get 与 client_for
    orig_get2 = mc.profile_store.get
    orig_client_for2 = mgr2.client_for
    mc.profile_store.get = lambda pid: prof2 if pid == "p1" else None
    mgr2.client_for = lambda p: cli2

    N_THREADS = 8
    N_EACH = 60
    errs2: list[str] = []

    def bump():
        """通过**生产代码的统计更新路径**触发计数。

        【2026-10-22 review 二次修正】
        上一版写的是：
            rec = getattr(mgr2, "_record_coordinated", None)
            if rec is not None:
                rec(0.1)
            else:
                with mgr2._stats_lock:      # ← 测试自建临界区！
                    ...

        但生产代码里**没有** `_record_coordinated` 这个方法 ——
        统计更新是 `coordinated_send` 里的**内联块**：
            with self._stats_lock:
                self._stats["coordinated_total"] += 1
                ...
        所以 `rec` 恒为 None，**永远走 else 分支** ——
        也就是永远在**测试自建的临界区**里更新。
        就算生产代码把 `with self._stats_lock:` 删了，这个测试也照样通过。

        现在改为**并发调用生产代码的 coordinated_send** ——
        统计更新由生产代码自己的 _stats_lock 保护，
        删掉锁就会真的丢计数，测试会失败。
        """
        try:
            for _ in range(N_EACH):
                mgr2.coordinated_send(acts2)
        except Exception as e:      # noqa: BLE001
            errs2.append(str(e))

    # 【2026-10-22 review 修正】工作线程必须 daemon=True ——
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

    try:
        mc.profile_store.get = orig_get2
        mgr2.client_for = orig_client_for2
    except Exception:                    # noqa: BLE001
        pass

    check("并发计数无异常", not errs2, str(errs2[:2]))
    total_expected = N_THREADS * N_EACH
    check(f"总计数正确（{mgr2._stats['coordinated_total']} == {total_expected}）",
          mgr2._stats["coordinated_total"] == total_expected,
          "统计更新没被 _stats_lock 保护住（并发下丢计数）")
    check("timing_errors 长度受上限约束（≤100）",
          len(mgr2._stats["timing_errors"]) <= 100,
          str(len(mgr2._stats["timing_errors"])))

    # --------------------------------------------------------
    print("\n--- L2：get_stats 取快照不读到中间态 ---")
    st = mc.DeviceManager.__new__(mc.DeviceManager)
    st._lock = threading.Lock()
    st._stats_lock = threading.Lock()
    st._stats = {"connect_ok": 5, "connect_fail": 2,
                 "coordinated_total": 3, "timing_errors": [0.1, 0.2, 0.3]}
    gs = st.get_stats()
    check("get_stats 返回正确的计数", gs["connect_ok"] == 5)
    check("get_stats 的 timing_max_ms 正确", gs["timing_max_ms"] == 0.3)
    check("get_stats 的 timing_avg_ms 正确",
          abs(gs["timing_avg_ms"] - 0.2) < 1e-6, str(gs["timing_avg_ms"]))

    # --------------------------------------------------------
    print("\n" + "=" * 70)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
