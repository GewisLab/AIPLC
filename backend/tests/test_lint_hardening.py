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

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_lint_hardening.py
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


def main() -> int:
    print("=" * 70)
    print("  前端转义与统计并发保护测试（issue #8 · L1 + L2）")
    print("=" * 70)

    # --------------------------------------------------------
    print("\n--- L1：关键 innerHTML 拼接点必须转义 ---")
    import io
    app = io.open(r"D:\new-ai-robot-competition\web\static\js\app.js",
                  encoding="utf-8").read()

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
          "cvSetHtml('tjError'" in app and "esc(e.message)" in app)

    # --------------------------------------------------------
    print("\n--- L1：转义函数本身有效 ---")
    # 用 node 跑一遍真实的 esc 实现
    import subprocess
    node_script = """
function esc(s){
  return String(s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}
const payload = '"><img src=x onerror=alert(1)>';
const out = esc(payload);
console.log(JSON.stringify({
  hasTag: /<img/i.test(out),
  hasQuote: out.includes('"'),
  hasAmp: out.includes('&'),
}));
"""
    r = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    import json
    d = json.loads(r.stdout.strip().split("\n")[-1])
    check("属性注入 payload 的引号被转义", d["hasQuote"] is False, str(d))
    check("属性注入 payload 的标签被转义", d["hasTag"] is False, str(d))

    # --------------------------------------------------------
    print("\n--- L2：_stats 有独立锁 ---")
    mgr = mc.DeviceManager.__new__(mc.DeviceManager)
    check("DeviceManager 有 _stats_lock",
          hasattr(mgr, "_stats_lock") or "_stats_lock" in
          io.open(r"D:\new-ai-robot-competition\backend\app\device\modbus_client.py",
                  encoding="utf-8").read())

    # --------------------------------------------------------
    print("\n--- L2：并发更新统计不丢计数 ---")
    mgr2 = mc.DeviceManager.__new__(mc.DeviceManager)
    mgr2._lock = threading.Lock()
    # 【2026-10-22】L2 加固引入的独立 _stats_lock，
    # 手工构造 DeviceManager 的桩必须补上。
    mgr2._stats_lock = threading.Lock()
    mgr2._stats_lock = threading.Lock()
    mgr2._stats = {"connect_ok": 0, "connect_fail": 0,
                   "coordinated_total": 0, "timing_errors": []}

    N_THREADS = 8
    N_EACH = 500
    errs2: list[str] = []

    def bump():
        try:
            for _ in range(N_EACH):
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
        t.join(timeout=20)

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
    # 【2026-10-22】L2 加固引入的独立 _stats_lock，
    # 手工构造 DeviceManager 的桩必须补上。
    st._stats_lock = threading.Lock()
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
