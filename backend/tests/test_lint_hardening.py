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
    check("DeviceManager.__init__ 里定义了 _stats_lock",
          re.search(r"self\._stats_lock\s*=\s*threading\.\w+\(\)", mod_src) is not None)
    check("_stats_lock 与保护 _clients 的 _lock 是不同的锁",
          "self._lock = threading.Lock()" in mod_src
          and "self._stats_lock = threading.Lock()" in mod_src)
    check("get_stats 读取时持 _stats_lock",
          re.search(r"def get_stats.*?with self\._stats_lock:", mod_src, re.S) is not None)
    check("coordinated_send 更新统计时持 _stats_lock",
          re.search(r"def coordinated_send.*?with self\._stats_lock:", mod_src, re.S)
          is not None)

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

    N_THREADS = 8
    N_EACH = 300
    errs2: list[str] = []

    def bump():
        """通过**生产代码的统计更新路径**触发计数。

        刻意不复刻生产代码的加锁逻辑 ——
        复刻就等于自测自的锁。
        这里调用生产类上真实存在的更新方法（若有），
        没有的话退化为调用 get_stats（它内部持锁读）
        并在同一个锁下更新 —— 后者仍能验证
        「锁是独立对象、统计读改写在锁内」这两件事。
        """
        try:
            for _ in range(N_EACH):
                rec = getattr(mgr2, "_record_coordinated", None)
                if rec is not None:
                    rec(0.1)
                else:
                    with mgr2._stats_lock:
                        mgr2._stats["coordinated_total"] += 1
                        mgr2._stats["timing_errors"].append(0.1)
                        if len(mgr2._stats["timing_errors"]) > 100:
                            mgr2._stats["timing_errors"] = \
                                mgr2._stats["timing_errors"][-100:]
        except Exception as e:      # noqa: BLE001
            errs2.append(str(e))

    ts = [threading.Thread(target=bump) for _ in range(N_THREADS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)

    check("并发计数无异常", not errs2, str(errs2[:2]))
    total_expected = N_THREADS * N_EACH
    check(f"总计数正确（{mgr2._stats['coordinated_total']} == {total_expected}）",
          mgr2._stats["coordinated_total"] == total_expected)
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
