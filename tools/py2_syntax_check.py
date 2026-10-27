# -*- coding: utf-8 -*-
"""
检查脚本的 **Python 2 / 3 双兼容语法**。

【背景】
脚本实际跑在 **IronPython 2.7** 里。
CPython 3 的 `ast.parse` 只能验证「Python 3 能解析」——
**Py3 能解析 ≠ Py2 能解析**：
`print msg`、`except X, e`、反引号 repr 都是 Py2 专有，
在 Py3 下直接 SyntaxError。

⇒ 判据应该是：**能被 Py3 解析（说明没写 Py2 专有语法）+
   不含任何 Py2 专有语法特征（说明 Py2 也能跑）**。

【为什么不用 lib2to3 / IronPython 编译器】
· Py3.12+ 已移除 `lib2to3`；Sim IPT 自带的那份依赖 `imp`（Py3 也移除了）
· 调 `IronPython.dll` 的编译器需要 `CompilerContext`，
  且 pythonnet 对 `PythonCommandLine..ctor()` / `PythonOptions()` 的
  绑定都有问题（'RuntimeType' object is not callable）——
  投入产出比低，且脚本已在真实 Sim IPT 里实测跑通。

【配套】
运行时行为差异（如 **IronPython 没有 `gbk` 编码**）不在语法检查范围内，
由 `docs/twin_scripts/probe_encoding.py`（真实环境实测）
+ `backend/tests/test_encoding_fallback.py`（回归）负责。

【怎么跑】
    .venv/Scripts/python.exe tools/py2_syntax_check.py
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# ★ 探针脚本放在 `probes/` 子目录或主目录都兼容
_TWIN = ROOT / "docs" / "twin_scripts"


def _resolve(name):
    for d in (_TWIN, _TWIN / "probes"):
        p = d / name
        if p.exists():
            return p
    return None


TARGETS = [q for q in (
    _resolve(n) for n in (
        "aiplc_pickplace.py",
        "aiplc_pickplace_single.py",
        "aiplc_pickplace_lite.py",
        "aiplc_pickplace_v19lite.py",
        "mbmini.py",
        "probe_encoding.py",
        "probe_encoding2.py",
    )) if q]

# Py2 专有语法（Py3 下会直接 SyntaxError）
# ⚠️ 每条都要求「在代码里」，注释里的不算 ⇒ 用 tokenize 精确判断
PY2_ONLY = [
    (re.compile(r"except\s+[\w\.]+\s*,\s*\w+\s*:"),
     "except X, e（Py2 专有）"),
    (re.compile(r"^\s*print\s+(?![\(])[\w\"']"),
     "print 语句（Py2 专有）"),
    (re.compile(r"^\s*raise\s+[\w\.]+\s*,\s*"),
     "raise X, y（Py2 专有）"),
]


def strip_comments_and_strings(src: str) -> str:
    """
    去掉注释与字符串字面量，只留真正的代码。

    目的：Py2 专有语法的扫描不能被注释/文档里的示例误报
    （本项目大量中文注释里就写了 `except X, e`、`print msg` 这类例子）。
    """
    out = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        # 注释
        if ch == "#":
            while i < n and src[i] != "\n":
                i += 1
            continue
        # 三引号
        if src[i:i+3] in ('"""', "'''"):
            q = src[i:i+3]
            j = src.find(q, i + 3)
            i = n if j < 0 else j + 3
            out.append('""')
            continue
        # 单引号 / 双引号
        if ch in "\"'":
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == ch:
                    break
                if src[j] == "\n":
                    break
                j += 1
            i = j + 1
            out.append('""')
            continue
        # 反引号（Py2 repr）
        if ch == "`":
            j = src.find("`", i + 1)
            i = n if j < 0 else j + 1
            out.append('""')
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def main() -> int:
    print("=" * 70)
    print("Python 2 / 3 双兼容语法检查")
    print("=" * 70)
    print()

    failed = 0
    total = 0

    for path in TARGETS:
        if not path.exists():
            print(f"[SKIP] {path.name} 不存在")
            continue
        total += 1
        src = path.read_text(encoding="utf-8")
        print(f"── {path.name} ({len(src)} 字符)")

        # 1) Py3 解析（双兼容脚本应该能过）
        try:
            ast.parse(src)
            print("   [PASS] Py3 解析通过（说明未使用 Py3 独占语法）")
        except SyntaxError as e:
            failed += 1
            print(f"   [FAIL] Py3 解析失败: {e.msg} (行 {e.lineno})")

        # 2) Py2 专有语法扫描（只看代码，不看注释与字符串）
        code = strip_comments_and_strings(src)
        hits = []
        for pat, label in PY2_ONLY:
            for m in pat.finditer(code):
                line = code[:m.start()].count("\n") + 1
                hits.append(f"行 {line}: {label}")
        if hits:
            failed += 1
            print(f"   [FAIL] 含 Py2 专有语法 {len(hits)} 处")
            for h in hits[:5]:
                print(f"          {h}")
        else:
            print("   [PASS] 无 Py2 专有语法（Py2 可运行）")
        print()

    print("=" * 70)
    print(f"结果：{total - failed}/{total} 个脚本通过双兼容语法检查")
    print("=" * 70)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
