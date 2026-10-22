#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
把 issue #8 的五组修复推成 5 个堆叠式 PR

【为什么堆叠而不是各自独立】
这 5 组修复改的文件有重叠（modbus_client.py 被 4 组改过，
app.js 被 2 组改过），各自独立于 master 必然冲突。
但它们本身是线性堆叠的（每组基于前一组），所以：

    PR-a: fix/coordinated-send  → master
    PR-b: fix/device-client-lock → fix/coordinated-send
    PR-c: fix/ws-offline        → fix/device-client-lock
    PR-d: fix/timing-metric     → fix/ws-offline
    PR-e: fix/lint-hardening    → fix/timing-metric

每个 PR 的 diff 只含自己那部分（2~7 个文件），
reviewer 可以只看一个主题就合一个。

【AtomGit 的限制】
PR base 只能是目标仓库里的分支，所以分支必须先推到主仓库。
且平台会自动把下游分支 merge 进上游分支，
导致本地与远端分叉 —— 推之前要基于远端 tip 重新应用。
"""
import os
import subprocess
import sys

ROOT = r'D:\new-ai-robot-competition'
os.chdir(ROOT)

MAIN = 'https://atomgit.com/GewisLab/AIPLC.git'

# (分支, PR标题, 描述文件, base分支)
PLAN = [
    ("fix/p0-coordinated",
     "fix(设备): 修多设备协同下发错发指令（issue #8 · P0）",
     "docs/pr/issue8_1_错发指令.md", "feat/verify-panels"),
    ("fix/h1h5-lock",
     "fix(设备): 统一设备客户端锁与生命周期管理（issue #8 · H1 + H5）",
     "docs/pr/issue8_2_锁与生命周期.md", "fix/p0-coordinated"),
    ("fix/h2h3-ws",
     "fix(推送): 清理 WebSocket 死连接 + 断线时广播离线帧（issue #8 · H2 + H3）",
     "docs/pr/issue8_3_死连接与离线帧.md", "fix/h1h5-lock"),
    ("fix/h4-timing",
     "fix(指标): 纠正多设备时序测量口径，改并行下发（issue #8 · H4）",
     "docs/pr/issue8_4_时序口径.md", "fix/h2h3-ws"),
    ("fix/l1l2-harden",
     "fix(加固): 前端转义与统计并发保护（issue #8 · L1 + L2）",
     "docs/pr/issue8_5_转义与并发.md", "fix/h4-timing"),
]


def run(cmd, timeout=120):
    return subprocess.run(cmd, shell=True, capture_output=True,
                          text=True, timeout=timeout)


def git(*args):
    return run("git " + " ".join(args))


def main():
    if "--apply" not in sys.argv:
        print("预览模式（加 --apply 执行）\n")
        for br, title, desc, base in PLAN:
            print(f"  PR: {title}")
            print(f"      head={br}  base={base}  描述={desc}")
        return 0

    # ---- 1. 推分支到主仓库（base 分支必须先在那边存在）----
    print("=" * 70)
    print("  1. 推送分支到主仓库")
    print("=" * 70)
    for br, title, desc, base in PLAN:
        r = git(f"push {MAIN} {br}:{br}")
        ok = r.returncode == 0
        print(f"  {'✅' if ok else '❌'} {br}")
        if not ok:
            print("     " + (r.stderr or r.stdout).strip()[:200])
            return 1

    # ---- 2. 逐个建 PR ----
    print()
    print("=" * 70)
    print("  2. 创建堆叠式 PR")
    print("=" * 70)
    for i, (br, title, desc, base) in enumerate(PLAN, 1):
        cmd = (f'ag-cli pr create GewisLab/AIPLC --base {base} --head {br} '
               f'--title "{title}" --body-file "{desc}"')
        r = run(cmd)
        if r.returncode == 0:
            print(f"  ✅ PR{i}: {r.stdout.strip()}")
        else:
            print(f"  ❌ PR{i}: {(r.stderr or r.stdout).strip()[:200]}")
            return 1

    print()
    print("  ✅ 全部 PR 已创建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
