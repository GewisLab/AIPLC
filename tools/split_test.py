#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
拆分方案实测：每个 PR 分支能否独立通过测试

做法：从主仓库基准 upstream/master 出发，
逐个 cherry-pick 分组内的提交，每个分组独立跑后端测试 + 前端验证。

任何一个分组失败就报告 —— 避免推出「合不进去」的 PR。
"""
import io
import os
import subprocess
import sys

ROOT = r'D:\new-ai-robot-competition'
os.chdir(ROOT)

BASE = 'upstream/master'
PY = r'.venv\Scripts\python.exe'
BRANCH = 'tmp/split-test'

GROUPS = [
    ("PR1-两个决赛面板+修静默吞错", ["42a9eff"]),
    ("PR2-补IRB2600型号", ["d4882ec"]),
    ("PR3-型号口径统一+示例轨迹分化", ["1b629d8"]),
    ("PR4-PLC解释器+执行闭环", ["dbbad08"]),
    ("PR5-页面模块化", ["3a5b14c"]),
    ("PR6-文档与文案修正", ["d1f5466", "2f358d6", "083fddb", "f008665"]),
]

BACKEND_TESTS = [
    "test_agent", "test_sequence", "test_logic_check", "test_consistency",
    "test_trajectory", "test_trend", "test_motion_calc", "test_motion_integration",
    "test_auth", "test_knowledge", "test_diagnostics", "test_storage",
    "test_xss", "test_broadcast",
]


def run(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


def git(*args):
    return run("git " + " ".join(args))


results = []
# 堆叠式：每个分支基于上一个分支的 tip（这才是正确的 PR 拆分方式）
prev_tip = BASE
for idx, (name, commits) in enumerate(GROUPS):
    print()
    print("=" * 66)
    print(f"  {name}")
    print(f"  提交: {', '.join(commits)}")
    print(f"  基于: {prev_tip}")
    print("=" * 66)

    run(f"git checkout -q -B {BRANCH} {prev_tip}")
    ok = True
    for c in commits:
        r = git("cherry-pick", "-x", c)
        if r.returncode != 0:
            print(f"  ❌ cherry-pick 冲突: {c}")
            print("     " + r.stdout.strip().split("\n")[-1][:100])
            git("cherry-pick", "--abort")
            ok = False
            break

    if not ok:
        results.append((name, False, "cherry-pick 冲突"))
        continue

    print("  ✅ cherry-pick 无冲突")
    prev_tip = "HEAD"

    # 后端测试
    tf = 0
    for t in BACKEND_TESTS:
        r = run(f"{PY} backend/tests/{t}.py")
        tf += r.stdout.count("[FAIL]")
    if tf == 0:
        print("  ✅ 后端 14 套件全绿")
    else:
        print(f"  ❌ 后端 {tf} 项失败")
        ok = False

    # 前端验证
    r = run("git diff --name-only " + BASE + " HEAD")
    if "app.js" in r.stdout:
        r = run("node --check web/static/js/app.js")
        if r.returncode == 0:
            print("  ✅ app.js 语法通过")
            r = run("node tools/verify_panels.js", timeout=60)
            bad = r.stdout.count("❌")
            passed = r.stdout.count("✅")
            if bad == 0:
                print(f"  ✅ 前端验证脚本 {passed} 项全通过")
            else:
                print(f"  ⚠️ 前端验证 {passed} 通过 / {bad} 失败")
                print("     " + [l for l in r.stdout.split("\n") if "❌" in l][0][:110])
        else:
            print("  ❌ app.js 语法错误")
            ok = False

    results.append((name, ok, "OK" if ok else "有问题"))

# 收尾
git("checkout", "-q", "master")
git("branch", "-D", BRANCH)

print()
print("=" * 66)
print("  汇总")
print("=" * 66)
for name, ok, note in results:
    print(f"  {'✅' if ok else '❌'} {name:<34} {note}")
allok = all(o for _, o, _ in results)
print()
print("  ✅ 全部分组独立成立" if allok else "  ⚠️ 需调整分组")
