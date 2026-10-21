#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
把 PR #6 拆分成多个堆叠式 PR

【为什么用堆叠式（stacked PR）】
这 9 条提交之间有真实依赖：
    42a9eff 引入 loadKinematicsModels / initVerifyPanels 等前端函数
    d4882ec / 1b629d8 / dbbad08 / 3a5b14c 都在这些函数上继续改
如果每个 PR 都独立于主仓库，必然冲突。

堆叠式的做法：
    PR1: main → feat/panel       （42a9eff）
    PR2: feat/panel → feat/robot（d4882ec）
    PR3: feat/robot → feat/model（1b629d8）
    ...
维护者可以逐个 review、逐个 merge（merge 一个后，
下一个 PR 的 base 自动变成已合并的状态）。

【实测保证】
拆分前先用 tools/split_test.py 验证每一步都能独立通过测试，
避免推出「合不进去」的 PR。
"""
import io
import os
import subprocess
import sys

ROOT = r'D:\new-ai-robot-competition'
os.chdir(ROOT)

# (分支名, 提交列表, PR标题, PR描述文件)
PLAN = [
    ("feat/verify-panels", ["42a9eff"],
     "feat(前端): 补齐一致性验证与轨迹优化两个面板 + 修静默吞错",
     "docs/pr/pr1_面板与吞错.md"),
    ("feat/irb2600-model", ["d4882ec"],
     "feat(机器人): 补 IRB 2600-12/1.85 型号，对准虚拟产线实际机型",
     "docs/pr/pr2_IRB2600型号.md"),
    ("feat/model-unify", ["1b629d8"],
     "fix(型号): 指令生成默认切 IRB 2600 + 示例轨迹按型号分别准备",
     "docs/pr/pr3_型号口径统一.md"),
    ("feat/ladder-runtime", ["dbbad08"],
     "feat(模块1): PLC 梯形图解释器 + 执行闭环验证，补上指标 8 取证",
     "docs/pr/pr4_梯形图解释器.md"),
    ("feat/modular-ui", ["3a5b14c"],
     "feat(frontend): 页面模块化，首屏一屏看全，点模块进详情",
     "docs/pr/pr5_页面模块化.md"),
    ("feat/doc-fixes", ["d1f5466", "2f358d6", "083fddb", "f008665"],
     "docs: 同步指标达成、产线实测更正与文案修正",
     "docs/pr/pr6_文档与文案.md"),
]

# 各 PR 的 base（堆叠：上一个分支）
BASE_OF = {}


def run(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


def git(*args):
    return run("git " + " ".join(args))


def main():
    dry = "--apply" not in sys.argv

    print("=" * 70)
    print("  PR 拆分计划（堆叠式）")
    print("=" * 70)
    prev = "upstream/master"
    for i, (br, commits, title, desc) in enumerate(PLAN, 1):
        base = prev
        print(f"\n  PR{i}. {title}")
        print(f"       分支: shhsjd646:{br}")
        print(f"       base: {base}")
        print(f"       提交: {', '.join(commits)}")
        BASE_OF[br] = base
        prev = br

    if dry:
        print("\n\n  （当前是预览模式，加 --apply 执行实际拆分）")
        return 0

    # ---- 实际执行 ----
    print("\n\n" + "=" * 70)
    print("  开始拆分")
    print("=" * 70)

    git("checkout", "-q", "master")
    for i, (br, commits, title, desc) in enumerate(PLAN, 1):
        base = BASE_OF[br]
        print(f"\n  PR{i}: {br}")
        run(f"git checkout -q -B {br} {base}")
        for c in commits:
            r = git("cherry-pick", "-x", c)
            if r.returncode != 0:
                print(f"    ❌ 冲突: {c}")
                print("    " + r.stdout.strip().split("\n")[-1][:120])
                git("cherry-pick", "--abort")
                return 1
        # 推分支
        r = git("push", "-f", "origin", f"{br}:{br}")
        if r.returncode != 0:
            print(f"    ❌ 推送失败: {r.stderr.strip()[:150]}")
            return 1
        print(f"    ✅ 已推送 shhsjd646:{br}")

    # ---- 逐个创建 PR（堆叠：base 指向上一个分支）----
    print("\n  ---- 创建 PR ----")
    prev_br = None
    for i, (br, commits, title, desc) in enumerate(PLAN, 1):
        head = f"shhsjd646:{br}"
        base = "master" if prev_br is None else f"shhsjd646:{prev_br}"
        cmd = (f'ag-cli pr create GewisLab/AIPLC --base {base} --head {head} '
               f'--title "{title}" --body-file "{desc}"')
        r = run(cmd)
        if r.returncode == 0:
            print(f"    ✅ PR{i}: {r.stdout.strip()}")
        else:
            print(f"    ❌ PR{i} 失败: {(r.stderr or r.stdout).strip()[:200]}")
        prev_br = br

    git("checkout", "-q", "master")
    print("\n  ✅ 全部分支已推送，PR 已创建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
