# -*- coding: utf-8 -*-
"""
回归测试：日志编码降级链的正确性。

【背景 —— 本次故障的完整链条】
2026-10-26 在 Sim IPT 里跑搬运脚本：
· 日志 322 字节**全是 `(undecodable)`**，一条有效信息都没有
· 现场表现：「点了启动没反应」（脚本其实执行了）

用探针（`docs/twin_scripts/probe_encoding.py`）在真实 IronPython 2.7.10 里
实测出根因：

    u'中文'.encode('gbk')  ->  LookupError: unknown encoding: gbk
    u'中文'.encode('utf-8') ->  OK（12 字节）

**IronPython 2.7 根本没有 gbk 编码**（用的是 .NET 的编码体系）。
而当时的日志编码链把 `gbk` 放首位 ⇒ 每一行 encode 都抛 LookupError
⇒ except 分支写 `(undecodable)` ⇒ 整篇日志报废。

⇒ 修复要求：**整篇日志用同一个编码**，
  某个编码编不完整篇就换下一个；
  所有编码都不行才逐行 ASCII 占位。

【⚠️ 本测试的一个关键设计决策】
第一版想「在 CPython 里禁掉 gbk 来模拟 IronPython」，**失败了**：
`str.encode('gbk')` 走的是 **C 层编码表**，不经过 `codecs.lookup`，
所以拦截 `codecs.lookup` 完全无效 ——
模拟出来的环境与 IronPython 根本不像，**测试结论是假的**。

（这个坑很典型：测试用 mock 造出的环境与被测对象行为不一致，
测出来的结论自然是假的。教训与 mock RobotManager 那次一样。）

⇒ 本测试改为**直接验证降级链的逻辑**：
  构造「首选编码不可用、次选可用」的场景，
  断言最终写出的是**次选编码的正常内容**，
  而不是 ASCII 占位符。

【怎么跑】
    .venv/Scripts/python.exe backend/tests/test_encoding_fallback.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace.py"

# ⚠️ 别写死本机用户目录（原为 C:\Users\hmhlo\AppData\Local\Temp\...）：
#    队友机器上没有这个路径 ⇒ 日志写不进去 ⇒ 断言读不到文件 ⇒ 假失败。
#    用系统临时目录，任何机器都能复现。
LOG_PATH = Path(tempfile.gettempdir()) / "aiplc_enc_test.txt"

_results = []


def check(name: str, cond: bool, extra: str = "") -> bool:
    _results.append((name, bool(cond), extra))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
    if extra:
        for ln in extra.splitlines():
            print(f"         {ln}")
    return bool(cond)


def _install_clr_stub():
    """脚本开头 `import clr`（Sim IPT 专有），本地没有 ⇒ 给个最小 stub。"""
    if "clr" in sys.modules:
        return
    m = types.ModuleType("clr")
    m.AddReferenceByPartialName = lambda name: None
    sys.modules["clr"] = m


def _load_script():
    """加载脚本模块（截掉末尾的 main() 调用，它会去访问 Sim IPT 场景）。"""
    src = SCRIPT.read_text(encoding="utf-8")
    # ★【2026-10-27 18:12】OUT 的定义已改成**多行表达式**（带时间戳 + 环境变量），
    #   原来的字符串替换不再命中 ⇒ 改用**环境变量**指定路径。
    os.environ['AIPLC_LOG_OUT'] = str(LOG_PATH)
    os.environ['AIPLC_LOG_LATEST'] = str(LOG_PATH)
    # 截掉末尾的 main() 调用（用「最后一个顶层 try:」定位，格式变化也命中）
    idx = src.rfind("\ntry:")
    if idx > 0 and "main()" in src[idx:]:
        src = src[:idx] + "\n"

    tmp = Path(ROOT / "backend" / "tests" / "_tmp_enc_test.py")
    tmp.write_text(src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("pickplace_enc_test", tmp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, tmp


def _read_log():
    if not LOG_PATH.exists():
        return ""
    raw = LOG_PATH.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def _patch_enc_chain(mod, encs):
    """
    把脚本里的编码降级链替换成指定的顺序。

    ⚠️ 这是**测降级链的逻辑**，不是测「某个具体编码可不可用」。
    真实环境里 gbk 不可用这件事，已由 probe_encoding.py 在
    真实 IronPython 里实测确认（LookupError: unknown encoding: gbk）。
    """
    import re
    mod._ENC_OVERRIDE = encs


def main() -> int:
    print("=" * 70)
    print("日志编码降级链 · 回归测试")
    print("=" * 70)
    print()

    _install_clr_stub()
    mod, tmp = _load_script()

    check("脚本模块可加载", hasattr(mod, "_LOG") and hasattr(mod, "flush_log"))

    # ---- 1. 正常环境：日志含中文、无占位符 ----
    print()
    print("【1】正常环境（首选编码可用）")
    mod._LOG.clear()
    mod.log("测试中文行")
    mod.log("ASCII line: move_tcp Tool_1")
    mod.flush_log()
    txt = _read_log()
    check("日志已生成", len(txt) > 0, "%d 字符" % len(txt))
    check("日志含中文", "测试中文行" in txt, txt.strip()[:80])
    check("日志无 (undecodable) 占位", "(undecodable)" not in txt)
    check("日志无 (enc-fail) 占位", "(enc-fail)" not in txt)
    print()

    # ---- 2. 首选编码不可用 ⇒ 必须退到次选，而不是写 ASCII 占位 ----
    # 用「一个真实不存在的编码名」当作首选，
    # 若降级链写对了，最终内容应该由次选编码写出（正常中文）。
    print("【2】首选编码不可用 ⇒ 应退到次选编码")
    # 复制一份脚本，把编码链改成 ('no-such-encoding-xyz', 'utf-8')
    src = SCRIPT.read_text(encoding="utf-8")
    src = src.replace(r"OUT = r'D:\机器人大赛\pickplace_log.txt'",
                      "OUT = r'%s'" % LOG_PATH)
    src = src.replace("for enc in ('utf-8', 'gb18030', 'gbk'):",
                      "for enc in ('no-such-encoding-xyz', 'utf-8'):")
    idx = src.rfind("\ntry:")
    if idx > 0 and "main()" in src[idx:]:
        src = src[:idx] + "\n"
    tmp2 = Path(ROOT / "backend" / "tests" / "_tmp_enc_test2.py")
    tmp2.write_text(src, encoding="utf-8")
    spec2 = importlib.util.spec_from_file_location("pickplace_enc_test2",
                                                   tmp2)
    mod2 = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(mod2)

    mod2._LOG.clear()
    mod2.log("降级后仍应有中文")
    mod2.log("ASCII line 2: DragTcpFromDragFrame")
    mod2.flush_log()
    txt = _read_log()
    check("首选编码不可用时仍写出中文",
          "降级后仍应有中文" in txt, txt.strip()[:120])
    check("无 (enc-fail) 占位（说明退到了次选，而非占位）",
          "(enc-fail)" not in txt,
          "出现 %d 处" % txt.count("(enc-fail)"))
    check("无 (undecodable) 占位", "(undecodable)" not in txt)
    check("ASCII 行也写进去了", "DragTcpFromDragFrame" in txt)
    print()

    # ---- 3. 所有编码都不可用 ⇒ 应写 ASCII 占位（保留结构）----
    print("【3】所有编码都不可用 ⇒ 应逐行 ASCII 占位（保留结构与行号）")
    src3 = SCRIPT.read_text(encoding="utf-8")
    src3 = src3.replace(r"OUT = r'D:\机器人大赛\pickplace_log.txt'",
                        "OUT = r'%s'" % LOG_PATH)
    src3 = src3.replace("for enc in ('utf-8', 'gb18030', 'gbk'):",
                        "for enc in ('no-such-encoding-xyz',):")
    idx = src3.rfind("\ntry:")
    if idx > 0 and "main()" in src3[idx:]:
        src3 = src3[:idx] + "\n"
    tmp3 = Path(ROOT / "backend" / "tests" / "_tmp_enc_test3.py")
    tmp3.write_text(src3, encoding="utf-8")
    spec3 = importlib.util.spec_from_file_location("pickplace_enc_test3",
                                                   tmp3)
    mod3 = importlib.util.module_from_spec(spec3)
    spec3.loader.exec_module(mod3)

    mod3._LOG.clear()
    mod3.log("第一行")
    mod3.log("第二行")
    mod3.flush_log()
    txt = _read_log()
    check("日志仍生成了（结构不丢）", len(txt) > 0, "%d 字符" % len(txt))
    check("每行都有内容（占位符形式）",
          txt.count("\n") >= 2, "%d 行" % (txt.count("\n")))
    check("占位符标明了编码失败",
          "enc-fail" in txt or "undecodable" in txt,
          txt.strip()[:120])
    print()

    # ---- 4. 静态检查：真实脚本的编码链首选必须是 utf-8 ----
    print("【4】真实脚本的编码链检查")
    import re
    real_src = SCRIPT.read_text(encoding="utf-8")
    m = re.search(r"for\s+enc\s+in\s*\(([^)]*)\)", real_src)
    encs = ([x.strip().strip("'\"") for x in m.group(1).split(",")]
            if m else [])
    check("编码链存在", bool(encs), str(encs))
    check("首选编码是 utf-8（IronPython 唯一可用的中文安全编码）",
          bool(encs) and encs[0] == "utf-8", f"实际顺序 {encs}")
    check("编码链含 utf-8", "utf-8" in encs, f"实际 {encs}")
    check("日志用二进制模式写（open(w) 在 IronPython 下会失败）",
          "open(OUT, 'wb')" in real_src)
    print()

    # ---- 清理 ----
    for p in (tmp, tmp2, tmp3):
        try:
            p.unlink()
        except OSError:
            pass
    try:
        LOG_PATH.unlink()
    except OSError:
        pass

    passed = sum(1 for _, ok, _ in _results if ok)
    total = len(_results)
    print("=" * 70)
    print(f"结果：{passed}/{total} 通过")
    if passed != total:
        print()
        print("未通过的项：")
        for name, ok, extra in _results:
            if not ok:
                print(f"   - {name}  {extra}")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
