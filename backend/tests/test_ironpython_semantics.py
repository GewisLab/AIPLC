# -*- coding: utf-8 -*-
"""
IronPython 2.7 语义模拟测试 —— 抓「在 Py3 里测不出来」的 bug

【为什么需要这个】
2026-10-27 现场踩坑：`read_coil` 里写了 `data[0] & 0x01`，
在 **Py3 本地测试全绿**（Py3 的 `bytes[i]` 返回 int），
但**在 IronPython 2.7 里必然炸**：

    IronPython 2.7 的 `str[i]` 返回的是 **1 字符的 str**，不是 int
    ⇒ `str & int` 抛
      「联编程序"IronPython.Runtime.Binding.BinaryRetTypeBinder"
        生成的动态绑定的结果类型"System.Object"与调用站点期望的
        结果类型"System.Boolean"不兼容」

现场表现极有欺骗性：
  · 前面 20 行日志全对（场景就绪 / 标定成功 / Modbus 已连接）
  · 偏偏在最后读线圈时炸 ⇒ 看着像「网络问题」或「从站不对」
  · 而真正的原因跟网络、从站都无关

⇒ **Py3 测不出来的东西，必须用模拟来测。**

【模拟原理】
IronPython 2.7 的 `str` 索引语义 = Python 2 的 `str` 索引语义。
用一个 `Py2Str` 包装类模拟：
  · `__getitem__(i)` 返回 **1 字符的 str**（不是 int）
  · `__getitem__(slice)` 返回 str
  · 与 int 做 `&` 运算时**抛异常**（模拟动态绑定报错）

然后把脚本里的 Modbus 客户端类**换成这个模拟版**跑一遍，
看它会不会炸。

【怎么跑】
    .venv/Scripts/python.exe backend/tests/test_ironpython_semantics.py
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[2]
TWIN = ROOT / "docs" / "twin_scripts"

TARGETS = [
    TWIN / "mbmini.py",
    TWIN / "aiplc_pickplace.py",
    TWIN / "aiplc_pickplace_single.py",
    TWIN / "aiplc_pickplace_lite.py",
]


class Py2Str(object):
    """
    模拟 IronPython 2.7 的 `str`（Python 2 的 str）。

    关键差异：
      Py3  bytes[i]  → int
      Py2  str[i]    → str（1 字符）⇒ `str & int` 会炸
    """

    def __init__(self, s):
        self._s = s

    def __len__(self):
        return len(self._s)

    def __getitem__(self, key):
        r = self._s[key]
        if isinstance(key, slice):
            # ★ Py2 语义：str 切片返回 str，而 Py2 的 str **同时也是字节序列**
            #   ⇒ struct.unpack 能直接吃它。
            #   模拟时返回 bytes（Py3 里 bytes 才是字节序列）。
            return r.encode('latin-1')
        return Py2Str(r)          # ★ Py2 语义：索引返回 str，不是 int

    def __and__(self, other):
        raise TypeError(
            "unsupported operand type(s) for &: 'str' and '%s'"
            "（IronPython 会报 BinaryRetTypeBinder 动态绑定类型不兼容）"
            % type(other).__name__)

    def __int__(self):
        return int(self._s)

    def __bytes__(self):
        return self._s.encode('latin-1')

    def __index__(self):
        return int(self._s)

    def __eq__(self, other):
        if isinstance(other, Py2Str):
            return self._s == other._s
        return self._s == other

    def __hash__(self):
        return hash(self._s)

    def __repr__(self):
        return "Py2Str(%r)" % self._s

    def decode(self, enc='latin-1'):
        return self._s


def check_source(path: Path) -> List:
    """
    静态检查：源码里有没有「裸的字节索引 + 位运算」这种 IronPython 会炸的写法。

    模式：`xxx[i] & 0x..` 或 `ord` 缺失的字节取值
    """
    problems = []
    src = path.read_text(encoding="utf-8")
    lines = src.split("\n")

    # 收集所有 docstring 的行号（文档里的示例代码不是真代码）
    # ⚠️ 模块级 docstring 不在 ast.walk 的节点里（它只是 Module.body[0]），
    #    要单独处理；函数/类的 docstring 是它们 body[0]。
    doc_lines = set()
    try:
        tree2 = ast.parse(src)
        for node in ast.walk(tree2):
            if not isinstance(node, (ast.FunctionDef,
                                     ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                continue
            if not node.body:
                continue
            first = node.body[0]
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                doc_lines.update(range(first.lineno, first.end_lineno + 1))
        # 模块级 docstring
        if tree2.body:
            f0 = tree2.body[0]
            if (isinstance(f0, ast.Expr)
                    and isinstance(f0.value, ast.Constant)
                    and isinstance(f0.value.value, str)):
                doc_lines.update(range(f0.lineno, f0.end_lineno + 1))
    except SyntaxError:
        pass

    # 只看真正的代码行（跳过注释与文档字符串里的说明文字）
    for i, line in enumerate(lines, start=1):
        st = line.strip()
        if st.startswith("#"):
            continue
        if i in doc_lines:
            continue
        # 匹配 `name[idx] & 0xNN` —— 但要求 name 像是响应体变量
        for m in re.finditer(r"\b(body|data|buf|rsp|resp)\[([^\]]+)\]\s*&\s*0x", line):
            var, idx = m.group(1), m.group(2)
            # 如果这一行用了 ord() 包裹，就是安全的
            if re.search(r"ord\(\s*%s\[%s" % (re.escape(var), re.escape(idx)), line):
                continue
            problems.append(
                (i, "第 %d 行 `%s[%s] & 0x..` —— IronPython 的 str[i] 返回 str，"
                    "位运算会炸。请用 ord(%s[%s:%s+1])"
                    % (i, var, idx, var, idx, idx)))

    # ---- 检查 2：**跨行数据流** ----
    #   `fc = body[0]`  然后下一行 `if fc & 0x80:` —— 这是**同一个 bug**，
    #   但上面那条「同行匹配」**抓不到**！
    #   （2026-10-27 现场：修好了 read_coil，却漏了 _transact 里的 fc，
    #     结果报错一字不差，白跑两轮。）
    # ⇒ 这里扫「从 body[i] 赋值的变量」，看它后面有没有参与位运算。
    assigned = {}          # 变量名 -> (行号, 索引)
    for i, line in enumerate(lines, start=1):
        if i in doc_lines:
            continue
        st = line.strip()
        if st.startswith("#"):
            continue
        # `fc = body[0]`
        m = re.match(r"^(\w+)\s*=\s*(body|data|buf|rsp|resp)\[([^\]]+)\]\s*$", st)
        if m:
            var, idx = m.group(1), m.group(3)
            if 'ord(' in st:
                continue          # 已用 ord() 包裹 = 安全
            assigned[var] = (i, idx)
            continue
        # 该变量参与了位运算？
        m2 = re.match(r"^if\s+(\w+)\s*&\s*0x", st)
        if m2 and m2.group(1) in assigned:
            var = m2.group(1)
            a_line, idx = assigned[var]
            problems.append(
                (a_line, "第 %d 行 `%s = body[%s]` 取到的是 str（IronPython 语义），"
                    "却在第 %d 行参与位运算 `%s & 0x..` ⇒ 必然炸。"
                    "请改成 `ord(body[%s:%s+1])`"
                    % (a_line, var, idx, i, var, idx, idx)))
    return problems


def check_runtime(path: Path) -> List:
    """运行时检查：把 Modbus 响应包成 Py2Str，看解析会不会炸。"""
    problems = []
    src = path.read_text(encoding="utf-8")
    if "class ModbusClient" not in src:
        return problems

    # 提取类定义，注入一个能返回 Py2Str 的 _transact
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [(0, "语法错误: %s" % e)]

    cls_node = None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "ModbusClient":
            cls_node = node
            break
    if cls_node is None:
        return problems

    # 构造一个最小可执行环境（注入脚本里用到的模块级常量与异常类）
    ns = {"struct": __import__("struct")}
    for fc_name, fc_val in (("FC_READ_HR", 3), ("FC_READ_COIL", 1),
                             ("FC_WRITE_HR", 6), ("FC_WRITE_COIL", 5)):
        ns[fc_name] = fc_val
    try:
        exec(compile(ast.parse("class ModbusError(Exception): pass"),
                     "<err>", "exec"), ns)
    except Exception:
        ns["ModbusError"] = Exception
    mod = ast.Module(body=[cls_node], type_ignores=[])
    try:
        exec(compile(mod, "<%s>" % path.name, "exec"), ns)
    except Exception as e:
        return [(0, "类无法独立执行: %s" % e)]

    ModbusClient = ns.get("ModbusClient")
    if ModbusClient is None:
        return problems

    # 构造一个假实例，替换 socket 与 _transact
    try:
        obj = ModbusClient.__new__(ModbusClient)
    except Exception as e:
        return [(0, "无法实例化: %s" % e)]

    def make_transact(payload):
        def _t(pdu):
            return Py2Str(payload)
        return _t

    # 逐个功能码测：正常响应 + 异常响应
    cases = [
        ("read_hr", '\x03\x02\x12\x34', "读保持寄存器"),
        ("read_coil", '\x01\x01\x01', "读线圈 (True)"),
        ("read_coil", '\x01\x01\x00', "读线圈 (False)"),
    ]
    for meth, payload, desc in cases:
        obj._transact = make_transact(payload)
        try:
            fn = getattr(obj, meth)
            r = fn(0)
            problems.append((0, "OK  %s (%s) -> %r" % (meth, desc, r)))
        except Exception as e:
            problems.append((0, "FAIL %s (%s): %s: %s"
                            % (meth, desc, type(e).__name__, str(e)[:120])))
    return problems


def main() -> int:
    print("=" * 70)
    print("IronPython 2.7 语义模拟测试")
    print("=" * 70)
    print()
    print("【背景】Py3 里 bytes[i] 返回 int，Py2/IronPython 里 str[i] 返回 str。")
    print("        后者做位运算会炸 —— 这类 bug 本地 Py3 测试**测不出来**。")
    print()

    total = 0
    failed = 0
    for p in TARGETS:
        if not p.exists():
            print("  [SKIP] %s 不存在" % p.name)
            continue
        print("--- %s ---" % p.name)
        probs = check_source(p)
        if probs:
            for ln, msg in probs:
                print("  [FAIL] %s" % msg)
                failed += 1
        else:
            print("  [PASS] 静态：无裸字节索引位运算")

        # 运行时
        for ln, msg in check_runtime(p):
            if msg.startswith("OK"):
                print("  [PASS] %s" % msg)
            elif msg.startswith("FAIL"):
                print("  [FAIL] %s" % msg)
                failed += 1
            else:
                print("  [WARN] %s" % msg)
        total += 1

    print()
    print("=" * 70)
    if failed:
        print("❌ %d 处 IronPython 语义问题 —— 现场会炸" % failed)
        return 1
    print("✅ 全部通过（%d 个脚本）" % total)
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
