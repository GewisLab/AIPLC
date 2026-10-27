# -*- coding: utf-8 -*-
"""
检查脚本里的 % 格式化参数数量是否与参数个数匹配。

【为什么需要】
2026-10-27 写 probe_drive.py 时打错一个括号（`str(v))`），
ast 只报语法错，但**括号不配对的 % 格式化**这类问题
（比如 `'%s %s' % (a,)`）ast **查不出来**，
只有真执行到那一行才会炸 —— 而那可能是在现场 GUI 里。

⇒ 静态扫一遍全部 % 格式化表达式，参数个数对不上就报出来。
"""
import ast
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TWIN = ROOT / "docs" / "twin_scripts"

TARGETS = sorted(TWIN.glob("*.py"))


def check_file(path: Path):
    issues = []
    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
    except SyntaxError as e:
        return [("语法错误: %s (行 %s)" % (e.msg, e.lineno), e.lineno or 0)]
    except Exception as e:
        return [("读取失败: %s" % e, 0)]

    for node in ast.walk(tree):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod)):
            continue
        try:
            fmtstr = node.left.value
        except Exception:
            continue
        if not isinstance(fmtstr, str):
            continue
        # 统计 %s / %d / %f / %.3f 等占位符
        n_spec = 0
        i = 0
        while i < len(fmtstr):
            if fmtstr[i] == '%':
                if i + 1 < len(fmtstr) and fmtstr[i + 1] == '%':
                    i += 2
                    continue
                # 跳过标志/宽度/精度
                j = i + 1
                while j < len(fmtstr) and fmtstr[j] in '-+ #0123456789.*':
                    j += 1
                if j < len(fmtstr):
                    n_spec += 1
                i = j + 1
            else:
                i += 1

        right = node.right
        n_args = len(right.elts) if isinstance(right, ast.Tuple) else 1
        if n_spec != n_args:
            issues.append((
                "第 %d 行：`%%` 占位符 %d 个但只给了 %d 个参数  |  %s"
                % (node.lineno, n_spec, n_args, fmtstr[:50]),
                node.lineno))
    return issues


def main():
    print("=" * 70)
    print("%% 格式化参数配对检查")
    print("=" * 70)
    bad = 0
    for p in TARGETS:
        issues = check_file(p)
        if not issues:
            print("  [OK]   %-28s" % p.name)
            continue
        bad += 1
        print("  [FAIL] %-28s %d 个问题" % (p.name, len(issues)))
        for msg, ln in issues:
            print("         %s" % msg)
    print("=" * 70)
    if bad:
        print("❌ %d 个文件有问题" % bad)
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
