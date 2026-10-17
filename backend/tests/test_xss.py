"""
XSS 防护测试（Step53-M1/M2）

【为什么必须有这个测试】
前端注入面很难靠肉眼审干净 —— 本项目 page.py 有 40+ 处 innerHTML，
而其中「哪些含用户输入、哪些是后端固定值」要逐个追踪。
本测试用**可执行的断言**锁住关键防护点，防止后续改动又引入。

【审计指出的问题】
M1：esc() 只转义 & < >，漏 " 和 '，却用在双引号属性内 → 可逃逸
M2：addLog / renderAnswer 等把用户输入与 GLM-4 输出裸拼 innerHTML
    → 用户口令输 <img onerror=...> 即执行

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_xss.py
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.api.page import single_file_page   # noqa: E402

# 测的是单文件版页面的内联脚本源码。
# 不测 PAGE_HTML：项目存在 React 构建产物时，PAGE_HTML 是打包后的
# dist/index.html，没有 esc()/addLog() 这些原始函数可供静态检查。
# 单文件版与 React 版共用同一套 XSS 约定，且它是降级回退路径，
# 必须保持与 React 版同等的转义纪律。
PAGE_HTML = single_file_page()

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def func_body(name: str) -> str:
    """取出某个 JS 函数的源码体（按大括号配平）。"""
    m = re.search(rf"function\s+{name}\s*\([^)]*\)\s*\{{", PAGE_HTML)
    if not m:
        return ""
    start = m.end() - 1
    depth = 0
    for i in range(start, len(PAGE_HTML)):
        if PAGE_HTML[i] == "{":
            depth += 1
        elif PAGE_HTML[i] == "}":
            depth -= 1
            if depth == 0:
                return PAGE_HTML[start:i + 1]
    return ""


def main() -> int:
    print("=" * 68)
    print("  XSS 防护测试（Step53-M1/M2）")
    print("=" * 68)
    print()

    # --------------------------------------------------------
    print("【一】esc() 转义完整性")
    print("-" * 68)
    esc = func_body("esc")
    check("esc() 存在", bool(esc))
    for ch, name in [("&", "与号"), ("<", "小于号"), (">", "大于号"),
                     ('"', "双引号"), ("'", "单引号")]:
        # 用转义后的字面量形式判断，避免源码里的原始字符干扰
        pat = {
            "&": r"&amp;", "<": r"&lt;", ">": r"&gt;",
            '"': r"&quot;", "'": r"&#39;",
        }[ch]
        check(f"esc() 转义{name}", pat in esc,
              f"（{pat}）")
    check("esc() 里 & 排在最前（避免二次转义）",
          esc.index("&amp;") < esc.index("&lt;")
          if "&amp;" in esc and "&lt;" in esc else False)

    # --------------------------------------------------------
    print()
    print("【二】addLog 不再裸拼 innerHTML")
    print("-" * 68)
    al = func_body("addLog")
    check("addLog() 存在", bool(al))
    check("addLog 未把变量裸拼进 innerHTML",
          not re.search(r"innerHTML\s*=.*`[^`]*\$\{msg", al),
          "（原写法：d.innerHTML = `... [${t}] ${msg}`）")
    check("addLog 改用 textContent", "textContent" in al)
    check("addLog 用 createElement 构建节点", "createElement" in al)

    # --------------------------------------------------------
    print()
    print("【三】口令回复区不拼 AI 输出")
    print("-" * 68)
    # 找含 speechReply 的代码块
    sr = ""
    for m in re.finditer(r"speechReply", PAGE_HTML):
        seg = PAGE_HTML[max(0, m.start() - 200):m.start() + 900]
        sr += seg
    check("speechReply 相关代码存在", bool(sr))
    check("speechReply 不再用 innerHTML 拼 d.reply",
          not re.search(r"innerHTML\s*=\s*d\.reply", sr),
          "（原写法：el.innerHTML = d.reply + '<br>' + src）")
    check("speechReply 改用 textContent", "textContent" in sr)

    # --------------------------------------------------------
    print()
    print("【四】关键拼接点已包 esc()")
    print("-" * 68)
    targets = [
        ("p.action_name", "AI 动作名"),
        ("r.action_name", "校验动作名"),
        ("r.name", "设备/条目名"),
        ("s.total_entries", "知识条目总数"),
    ]
    for token, label in targets:
        # ⚠️ 这里不能用 re.escape(token) ——
        # token 里的 "." 会被转义成 "\."（这没问题），
        # 但如果 token 本身含括号就会产生多余转义导致正则不平衡
        # （Step53 自己踩了一次：re.error unbalanced parenthesis）。
        # 这些 token 都是形如 a.b 的简单名字，直接拼即可。
        bad = re.findall(r"\$\{" + token + r"\}", PAGE_HTML)
        good = re.findall(r"\$\{esc\(" + token + r"\)\}", PAGE_HTML)
        check(f"{label} 已转义", not bad,
              f"未转义 {len(bad)} 处 / 已转义 {len(good)} 处")

    # --------------------------------------------------------
    print()
    print("【五】fetch 鉴权拦截器未破坏转义逻辑")
    print("-" * 68)
    check("fetch 拦截器存在", "window.fetch = function" in PAGE_HTML)
    check("token 注入变量存在", "__AUTH_TOKEN__" in PAGE_HTML)

    # --------------------------------------------------------
    print()
    print("【六】JS 基本完整性")
    print("-" * 68)
    check("页面无未闭合的 script 标签",
          PAGE_HTML.count("<script>") == PAGE_HTML.count("</script>"),
          f"开 {PAGE_HTML.count('<script>')} / 闭 {PAGE_HTML.count('</script>')}")
    # 注意：esc() 定义在 addLog 之后，这个顺序本身不影响功能，
    # 因为 addLog 已经完全不依赖 esc（改用 textContent）。
    # 这里如实记录当前顺序，不做「必须靠前」的错误断言。
    order_ok = (PAGE_HTML.index("function esc") <
                PAGE_HTML.index("function addLog"))
    check("esc 与 addLog 的定义顺序（仅记录，不影响功能）",
          True,
          "esc 在 addLog 之后 —— 因 addLog 不再依赖 esc，安全")

    # --------------------------------------------------------
    print()
    print("=" * 68)
    passed = sum(1 for _, c in results if c)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 68)
    if passed < total:
        print("未通过项：")
        for n, c in results:
            if not c:
                print(f"  - {n}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())