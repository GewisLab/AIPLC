# -*- coding: utf-8 -*-
"""
Sim IPT 脚本静态检查 —— 在送进 GUI 之前把低级错误全拦下来。

【为什么需要这个工具】
2026-10-27 出了一次典型事故：
`probe_api.py`（657 行）重写时**漏写了 `def main()`**，
只在文件末尾留了 `main()` 调用
⇒ 运行时 `NameError: name 'main' is not defined`
⇒ 657 行的探针**一行信息都没产出**，用户在 GUI 里白等一趟。

这类错误**不需要开 GUI 就能查出来** —— ast 解析一次就知道。
⇒ 本工具对所有要进 Sim IPT 的脚本做静态体检。

【检查什么】
1. **语法**（ast.parse）—— 铁门，语法错必然跑不起来
2. **有 `def main()` 且在末尾被调用** —— 抓住上面那次事故
3. **有 `def _write()` / 落盘逻辑** —— 探针类脚本必须有落盘，
   否则 GUI 里的报错信息拿不到
4. **危险模式**：
   · 真正的 `while True:` 死循环（会把 Sim IPT 的 GUI 主线程堵死）
   · 顶层 `import clr`（clr 只在 Sim IPT 进程内存在，
     放顶层 ⇒ 模块加载就 ImportError ⇒ 「点启动完全没反应」）
   · `except X, e` 旧式语法（Python 3 语法错，但 IronPython 2.7 能过
     —— 反过来会破坏本地 Py3 回归测试）
5. **IronPython 2.7 兼容性**：`print` 语句、`unicode`、
   `iteritems`、`raw_input` 等在 Py3 里消失的东西
6. **Windows 换行/BOM** —— Sim IPT 读文件的方式对 BOM 敏感

【用法】
    .venv/Scripts/python.exe tools/check_sim_scripts.py
    .venv/Scripts/python.exe tools/check_sim_scripts.py <文件> ...
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TWIN = ROOT / "docs" / "twin_scripts"

# 默认检查的脚本（要送进 Sim IPT 的）
# ★ 探针脚本放在 `probes/` 子目录（explore/probes 分支）或主目录都兼容
_DEFAULT_LIST = [
    "aiplc_pickplace.py",
    "aiplc_pickplace_single.py",
    "aiplc_pickplace_lite.py",
    "aiplc_pickplace_v19lite.py",
    "reset_state.py",
    "probe_api.py",
    "probe_coordinates.py",
    "probe_scene.py",
]


def _resolve(name):
    """在主目录或 probes/ 子目录里找脚本，找不到返回 None。"""
    for d in (TWIN, TWIN / "probes"):
        p = d / name
        if p.exists():
            return p
    return None


DEFAULT_TARGETS = [q for q in (_resolve(n) for n in _DEFAULT_LIST) if q]

# Py3 已移除、IronPython 2.7 里也没有的写法
PY2_ONLY_BAD = [
    ("except .*, *e:", "旧式 except 语法（Py3 语法错，破坏本地回归测试）"),
    (".iteritems()", "iteritems（Py3 已移除）"),
    (".itervalues()", "itervalues（Py3 已移除）"),
    (".has_key(", "has_key（Py3 已移除）"),
    ("raw_input(", "raw_input（Py3 已移除）"),
    ("unicode(", "unicode()（Py3 已移除）"),
    ("xrange(", "xrange（Py3 已移除）"),
    ("basestring", "basestring（Py3 已移除）"),
]


def _has_def(tree: ast.Module, name: str) -> bool:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == name:
                return True
    return False


def _calls_main(tree: ast.Module) -> bool:
    """
    是否有 `main()` 调用（不限于模块级裸调用）。

    ⚠️【2026-10-27 修正】第一版只认「模块级裸调用」，
       于是把 `try: main() except: ...` 这种**完全正确**的写法
       误报成「末尾没有调用 main()」⇒ 误报会让工具失去可信度。
    ⇒ 改成：整棵树里找任何对 main 的 Call。
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "main":
                return True
    return False


def _real_while_true(tree: ast.Module) -> list:
    """找出真正的 while True 循环（注释里的不算）。"""
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.While):
            test = node.test
            if isinstance(test, ast.Constant) and test.value is True:
                hits.append(node.lineno)
    return hits


def _has_daemon_marker(src: str, lineno: int) -> bool:
    """
    该行（或其上一行）是否带 `daemon-thread-ok` 标记。

    ★【2026-11-04 v31 常驻守护】后台线程里的 `while True` 是**合法**的
      （堵 GUI 的是「主线程死循环」，守护/心跳线程死循环反而正是设计）。
      ⇒ 写在后台线程函数里的 while True 请**显式**加标记注释：
         `while True:  # daemon-thread-ok: 守护线程，不在 GUI 主线程`
      没标记的仍然照报 —— GUI 主线程的死循环照样拦。
    """
    lines = src.splitlines()
    for ln in (lineno, lineno - 1):
        if 1 <= ln <= len(lines) and "daemon-thread-ok" in lines[ln - 1]:
            return True
    return False


def _imports_local_modules(src: str, path: Path) -> bool:
    """
    这个文件是不是「被 import 的库模块」。

    判据：它 import 了同目录的其它 .py（且那些不是 stdlib / CLR 模块）。
    ⇒ 库模块**不该有 main()**，也不该在 import 时执行任何东西。

    【为什么需要】
    2026-10-27 加了 `drive_channel.py`（驱动通道适配层，被 probe_bus.py import），
    检查器把它判成「缺少 def main()」⇒ 误报。
    ⇒ 库模块必须豁免，否则真问题会被噪音淹没。
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return False
    stdlib = {
        'clr', 'System', 'os', 'sys', 'time', 'math', 'struct', 'socket',
        'json', 're', 'io', 'traceback', 'threading', 'ctypes', 'logging',
        'datetime', 'tempfile', 'subprocess', 'shutil', 'glob', 'types',
        'collections', 'abc', 'copy', 'random', 'string', 'ast', 'enum',
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                name = a.name.split('.')[0]
                if name in stdlib:
                    continue
                if (path.parent / (name + '.py')).exists():
                    return True
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                name = node.module.split('.')[0]
                if name in stdlib:
                    continue
                if (path.parent / (name + '.py')).exists():
                    return True
    return False


def check_file(path: Path) -> list:
    """返回问题列表 [(级别, 说明, 行号或None)]。"""
    problems = []
    if not path.exists():
        return [("ERR", "文件不存在", None)]

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        problems.append(("ERR", "文件带 UTF-8 BOM —— Sim IPT 读脚本可能出问题", 1))
    # ⚠️ 换行风格**不检查** ——
    #    Python 的 open(...,'w') 在 Windows 上默认就写 CRLF，
    #    IronPython 读 CRLF 完全正常 ⇒ 报这个只会制造噪音，
    #    让人对真问题麻木。（v1 版误报过。）

    try:
        src = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        problems.append(("ERR", "不是合法 UTF-8: %s" % e, None))
        return problems

    # ---- 语法 ----
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        problems.append(("ERR", "语法错误: %s (行 %s)" % (e.msg, e.lineno), e.lineno))
        return problems

    lines = src.split("\n")

    # ---- main() 定义与调用 ----
    if not _has_def(tree, "main"):
        problems.append(
            ("ERR", "**缺少 `def main()`** —— 末尾调用 main() 会报 "
                    "`NameError: name 'main' is not defined`", None))
    if not _calls_main(tree):
        problems.append(
            ("ERR", "**末尾没有调用 main()** —— 脚本加载了但什么都不做", None))

    # ---- 落盘 ----
    is_probe = "probe" in path.name.lower()
    if is_probe and not _has_def(tree, "_write"):
        problems.append(
            ("ERR", "探针脚本缺少 `_write()` —— 探针结果拿不到，GUI 里白跑", None))

    # ---- 死循环 ----
    for ln in _real_while_true(tree):
        if _has_daemon_marker(src, ln):
            continue    # 显式标记的后台线程死循环（v31 守护架构）—— 合法
        problems.append(
            ("ERR", "第 %d 行有 `while True:` 死循环 —— 会把 Sim IPT 的 "
                    "GUI 主线程堵死（界面直接卡住）；"
                    "若确在后台线程里，请在该行加标记 `daemon-thread-ok`"
                    % ln, ln))

    # ---- 顶层 import clr ----
    for node in tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "clr":
                    problems.append(
                        ("ERR", "顶层 `import clr` —— clr 只在 Sim IPT 进程内存在，"
                                "放顶层 ⇒ 模块加载就 ImportError ⇒ "
                                "「点启动完全没反应」", node.lineno))

    # ---- 命令协议自检（2026-10-27 20:55 加）----
    # ⚠️ 只对**搬运脚本**生效（探针脚本没有命令协议）
    # ★ 背景：v13 的「重复执行」分支里误留了 `return`，
    #   ⇒ 第二次点【启动】只打日志就退出 ⇒ 机器人不动。
    #   ⇒ 这里**机械校验**该分支不含 return，防止再犯。
    _src = src
    _is_pick = ('CMD_PICK_PLACE' in _src) and ('HR_CMD_CODE' in _src)
    _m = re.search(r"elif done_code == code:(.*?)\n    fb_written",
                   _src, re.S) if _is_pick else None
    if _m:
        # ⚠️ 只看**代码行**，注释里提到 return 不算
        _blk = '\n'.join(ln for ln in _m.group(1).split('\n')
                          if not ln.strip().startswith('#'))
        if "return" in _blk:
            problems.append(
                ("ERR", "「重复执行」分支里有 `return` ⇒ 第二次点【启动】"
                        "只打日志不执行 ⇒ 机器人不动（2026-10-27 踩过）", None))
    elif _is_pick:
        problems.append(
            ("ERR", "找不到「重复执行」分支（elif done_code == code）"
                    "—— 命令协议可能被改坏了", None))
    # ---- 高度坐标自检（2026-10-27 22:25 加）----
    # ★ 「后仰」的真正根因：抓取位 TCP 目标 Z 被算成 30mm（贴着地面），
    #   而 TCP 原位在 Z=1460mm ⇒ 机械臂要趴下 1400mm 去抓 ⇒ 视觉上后仰。
    # ⇒ 所有高度必须写成 `TCP_HOME_Z - XXX_DZ`（相对原位的偏移）。
    _code_only = '\n'.join(ln for ln in _src.split('\n')
                            if not ln.strip().startswith('#'))
    for bad in ('PICK_XYZ[2] + GRASP_DZ', 'PLACE_XYZ[2] + PLACE_DZ'):
        if bad in _code_only:
            problems.append(
                ("ERR", "抓取/放置高度用了 `%s` ⇒ Z 会算成 30mm（贴地）"
                        "⇒ 机械臂趴下 1400mm ⇒ 视觉上「后仰」。"
                        "应写 `TCP_HOME_Z - GRASP_DZ`" % bad, None))
    # ★ 只对**搬运脚本**要求 TCP_HOME_Z
    #   判据用「定义了 PICK_XYZ **且** 有 move_tcp_target」——
    #   探针脚本里出现 PICK_XYZ 只是文档文字，不该被要求。
    _is_pick_script = ('PICK_XYZ' in _code_only
                       and 'def move_tcp_target' in _code_only)
    if ('TCP_HOME_Z' not in _code_only) and _is_pick_script:
        problems.append(
            ("ERR", "缺少 TCP_HOME_Z（TCP 原位高度 1460mm）", None))

    # 命令码必须**不清零**（清了就没命令了 ⇒ 只有第一次能执行）
    # ★【2026-11-04 v31 豁免】常驻守护架构（含 HR_DAEMON_HEARTBEAT）按
    #   「触发沿 + 命令码」执行，命令消费后清零是正确语义
    #   （平台每次点按钮都会重新写 HR200 + 拉触发位）。
    if (_is_pick and "write_hr(HR_CMD_CODE, 0)" in _src
            and "HR_DAEMON_HEARTBEAT" not in _src):
        problems.append(
            ("ERR", "命令码 HR200 被清零了 ⇒ 执行完就没命令 ⇒ "
                    "第二次点【启动】空转（v12 的坑，v13 已改用完成码）", None))
    # 必须有完成码写入
    if _is_pick and "write_hr(HR_CMD_DONE" not in _src:
        problems.append(
            ("ERR", "缺少完成码写入（HR206）⇒ 平台无法知道命令是否已执行", None))

    # ---- Py2-only 写法 ----
    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        # ⚠️ print 语句必须用**正则精确匹配**，不能用 `"print " in line`
        #    —— 那会命中**文档字符串里提到 print 的文字**（误报过一次）。
        #    真正的 print 语句：行首 print 后面**不跟左括号**。
        if re.match(r"^\s*print\s+(?!\()", line):
            problems.append(
                ("ERR", "第 %d 行: print 语句（Py3 语法错；应写 print(...)）" % i, i))
            continue
        for pat, why in PY2_ONLY_BAD:
            if pat in line:
                problems.append(("ERR", "第 %d 行: %s" % (i, why), i))
                break

    return problems


def main(argv: list) -> int:
    if len(argv) > 1:
        targets = [Path(a) for a in argv[1:]]
    else:
        targets = DEFAULT_TARGETS

    print("=" * 70)
    print("Sim IPT 脚本静态检查")
    print("=" * 70)

    bad = 0
    for p in targets:
        problems = check_file(p)
        name = p.name
        if not problems:
            print("  [OK]   %-28s 无问题" % name)
            continue
        errs = [x for x in problems if x[0] == "ERR"]
        if errs:
            bad += 1
        print("  [%s] %-28s %d 个问题"
              % ("FAIL" if errs else "WARN", name, len(problems)))
        for lvl, msg, ln in problems:
            print("         %s %s%s"
                  % (lvl, ("[行%s] " % ln) if ln else "", msg))

    print("=" * 70)
    if bad:
        print("❌ %d 个脚本有错误 —— **先修，别送进 GUI**" % bad)
        return 1
    print("✅ 全部通过，可以送进 Sim IPT")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
