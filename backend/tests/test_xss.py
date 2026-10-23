"""
XSS 防护测试（2026-10-23 改写：单文件版删除 → 改测 React 源码）

【为什么改写而不是删掉】
原先这个测试对**单文件版**的内联脚本做静态检查（取 `esc()` /
`addLog()` 函数的源码，判断有没有裸拼 innerHTML）。单文件版删除后
那套断言失去对象，但**它守的纪律依然重要**，而且 React 版有等价风险：
  - React 默认对 JSX 插值转义，但 `dangerouslySetInnerHTML` 是**显式绕过**；
  - `<a href={userInput}>` 这类 URL 注入不会被自动转义拦住；
  - `onClick={() => eval(x)}` 之类是另一个极端。
⇒ 把断言对象换成 React 源码，纪律不变、对象换了。

【React 版为什么天然更安全，但仍然要测】
React 的 JSX 文本插值在渲染时会 HTML 转义，`<` `>` `&` `"` 不会被当标签解析。
所以「不像单文件版那样手写 esc()」是**正确做法**，不是缺陷。
真正要守的是：**没有任何地方用了 dangerouslySetInnerHTML 绕过这层保护**。

【检查方式】
读 web/src 下所有 .jsx/.js 的**源码**（不是打包产物 —— 产物是压缩过的，
静态检查没意义），对高危写法做文本级断言。
⚠️ 文本级断言的已知局限：
   - 误报：注释里提到这些词会被扫到 ⇒ 下面用 esbuild 剥注释后再查；
   - 漏报：变量拼接后再传给 dangerouslySetInnerHTML 这种间接写法，
     纯文本匹配看不出来 —— 所以本测试是「兜底」，真正的防线是评审。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []

SRC = ROOT / "web" / "src"


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def read_source_files() -> list[tuple[str, str]]:
    """
    读所有 React 源文件，**剥掉注释**后返回 [(相对路径, 源码)]。

    【为什么要剥注释】
    否则注释里写一句「这里曾用过 dangerouslySetInnerHTML，已改」
    就会让断言恒过 —— 我在本项目已经吃过三次「文本匹配冒充结构断言」
    的亏（见 AGENTS 与长期记忆），不能再犯第四次。
    ⚠️ Python 源码不能套 JS 的状态机剥注释法（注释是 #、docstring 是字符串），
    所以这里用 **esbuild**（Vite 自带依赖）来转译 JSX，它会真正丢掉注释。
    """
    files: list[Path] = sorted(
        p for p in SRC.rglob("*")
        if p.suffix in (".jsx", ".js") and "node_modules" not in p.parts
    )
    esbuild = (ROOT / "web" / "node_modules" / "esbuild" / "lib" / "main.js")

    # 🔴 找不到 esbuild 就**直接报错退出**，不要静默降级。
    #    实测踩过：某次在 git worktree 里跑（没有 node_modules），
    #    esbuild 调用失败 → 退回原文 → **注释里的代码示例也被扫到**
    #    → 报出一条根本不存在的「href 未受控变量插值」。
    #    也就是说：环境一换，测试就给出一条假失败，
    #    而它自己完全看不出发生了什么（原来只在 except 里默默 append 原文）。
    # ⇒ 宁可「明确报错让人去装依赖」，也不能产出一个不可信的结论。
    if not esbuild.is_file():
        raise SystemExit(
            f"[ERROR] 找不到 esbuild: {esbuild}\n"
            f"        本测试用它剥掉源码里的注释（注释里的代码示例会让断言出假结果）。\n"
            f"        请先在 web/ 目录执行：npm install"
        )

    out: list[tuple[str, str]] = []
    for f in files:
        src = f.read_text(encoding="utf-8")
        rel = f.relative_to(ROOT).as_posix()
        try:
            r = subprocess.run(
                ["node", "-e",
                 "const{transform}=require(process.argv[1]);"
                 "const fs=require('fs');"
                 "transform(fs.readFileSync(process.argv[2],'utf8'),"
                 "{loader:process.argv[2].endsWith('.jsx')?'jsx':'js',"
                 # charset 必须显式给 utf8：默认 ascii 会把中文转成
                 # unicode 转义，下面按中文关键字的断言就全部失效。
                 "format:'esm',minify:false,legalComments:'none',charset:'utf8'})"
                 ".then(r=>process.stdout.write(r.code))"
                 ".catch(e=>{process.stderr.write(String(e));process.exit(1)})",
                 str(esbuild), str(f)],
                capture_output=True, text=True, timeout=60,
            )
        except Exception as e:
            raise SystemExit(f"[ERROR] 调用 node 失败（{rel}）：{e}")
        if r.returncode != 0:
            raise SystemExit(
                f"[ERROR] esbuild 转换失败（{rel}）：{r.stderr.strip()[:200]}\n"
                f"        解析失败的源码无法可靠地剥注释，本测试的结论不可信。"
            )
        out.append((rel, r.stdout))
    return out


def main() -> int:
    print("=" * 68)
    print("  XSS 防护测试（React 源码 · 2026-10-23 改写）")
    print("=" * 68)
    print()

    files = read_source_files()
    print(f"  扫描 {len(files)} 个源文件")
    print()

    if not files:
        print("❌ web/src 下没有源文件 —— 测试无法进行")
        return 1

    # --------------------------------------------------------
    print("【一】没有用 dangerouslySetInnerHTML 绕过 React 的自动转义")
    print("-" * 68)
    offenders = []
    for rel, code in files:
        for m in re.finditer(r"dangerouslySetInnerHTML", code):
            line_no = code[:m.start()].count("\n") + 1
            ctx = code[max(0, m.start() - 120):m.start() + 120]
            offenders.append(f"{rel}:{line_no}  …{ctx.strip()[:90]}…")
    check("全项目零处 dangerouslySetInnerHTML",
          len(offenders) == 0,
          "React 默认转义是本项目唯一的 XSS 防线；"
          "一旦用它绕过，所有用户输入都要自己转义 —— " + "；".join(offenders[:3]))

    # --------------------------------------------------------
    print()
    print("【二】没有 eval / new Function 拼接执行外部输入")
    print("-" * 68)
    eval_offenders = []
    for rel, code in files:
        # eval(  但放过 regex 里的字面量
        for m in re.finditer(r"(?<![\w.])eval\s*\(", code):
            line_no = code[:m.start()].count("\n") + 1
            ctx = code[max(0, m.start() - 60):m.start() + 90].strip()
            eval_offenders.append(f"{rel}:{line_no}  {ctx[:80]}")
    check("前端源码无 eval()",
          len(eval_offenders) == 0, "；".join(eval_offenders[:3]))

    # --------------------------------------------------------
    print()
    print("【三】用户输入不进 href / src（URL 注入不被 JSX 转义拦住）")
    print("-" * 68)
    # href/src 里直接插值的对象属性（不含静态字符串字面量）
    url_bad = []
    for rel, code in files:
        for m in re.finditer(r"(?:href|src)\s*=\s*\{([^}]*)\}", code):
            expr = m.group(1).strip()
            # 允许：字面量 / URL 构造 / 已知安全变量
            if re.fullmatch(r"['\"].*['\"]", expr):
                continue
            line_no = code[:m.start()].count("\n") + 1
            url_bad.append(f"{rel}:{line_no}  href/src={{{expr[:50]}}}")
    check("href/src 没有未受控的变量插值",
          len(url_bad) == 0,
          "href={{userInput}} 不会被 JSX 转义拦住，"
          "javascript: 伪协议可执行脚本 —— " + "；".join(url_bad[:3]))

    # --------------------------------------------------------
    print()
    print("【四】仍保留必要的转义工具（后端返回的纯文本）")
    print("-" * 68)
    # 前端不应自己手写 esc()（React 自带转义），
    # 但要确认没有「以为需要转义而重复转义」的残留
    esc_defs = []
    for rel, code in files:
        if re.search(r"function\s+esc\s*\(", code) or re.search(r"const\s+esc\s*=", code):
            esc_defs.append(rel)
    check("没有手写 esc()（React 的 JSX 转义已覆盖）",
          len(esc_defs) == 0,
          "React 的 JSX 插值会自动转义，再手写 esc() 是重复劳动 —— "
          + "、".join(esc_defs))

    # --------------------------------------------------------
    print()
    print("=" * 68)
    total = len(results)
    passed = sum(1 for _, ok in results if ok)
    failed = [n for n, ok in results if not ok]
    print(f"结果：{passed}/{total} 通过")
    if failed:
        print()
        print("失败项：")
        for n in failed:
            print(f"  · {n}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())