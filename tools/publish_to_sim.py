# -*- coding: utf-8 -*-
"""
发布脚本到 Sim IPT 的 PyCommand 目录（**带强制校验**）。

【为什么需要这个工具】
2026-10-27 16:10 踩坑实录：
  · 我改了 `aiplc_pickplace_lite.py`（加 v8 的 ReachJoints 回退）
  · 但 `aiplc_pickplace.py`（双文件版）**没同步**
  · `build_single_script.py` 从双文件版生成单文件版 ⇒ **单文件版也是旧的**
  · 我发布时**没校验内容**，直接把旧的当新的发出去了
  ⇒ 用户跑 `single_v8.py`，日志显示 `脚本版本: v5-...` —— 白跑一趟。

★ 教训：**文件名带版本号 ≠ 内容是新版**。
  ⇒ 发布前**必须**校验：版本戳 + 关键特征。

【校验项】
1. `SCRIPT_VERSION` 存在且等于期望值
2. 关键特征存在（如 `1) ReachJoints` —— 驱动回退的顺序）
3. 单文件版无 `import mbmini`（依赖已内联）
4. 无顶层 `import clr`（clr 只在 Sim IPT 进程内存在）
5. 有 `def main()` 且末尾调用

【怎么跑】
    .venv/Scripts/python.exe tools/publish_to_sim.py
    .venv/Scripts/python.exe tools/publish_to_sim.py --expect-version v8-20261027-1610
"""
from __future__ import annotations

# ★★【2026-10-27 22:40】**发布必须用新文件名，不能覆盖同名文件**
#   Sim IPT 的脚本编辑器有**缓冲区**：磁盘上的文件改了它不知道，
#   ⇒ 同名覆盖后用户跑的还是旧代码（22:34~22:38 连续踩了 3 次）。
#   ⇒ 每次发布都用**带版本号的新文件名**（v9/v10/v11…）。
#   ⇒ 本工具的 PUBLISH 列表里每个目标名都带版本号，符合这条。

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TWIN = ROOT / "docs" / "twin_scripts"
TARGET = Path(r"D:\机器人大赛\Sim IPT\Sim IPT\PyCommand")

#: 要发布哪些文件：(源文件名, 发布文件名, 期望版本号)
PUBLISH = [
    ("aiplc_pickplace.py", "aiplc_pickplace_v19.py", "v19-20261027-2310"),
    ("aiplc_pickplace_single.py", "aiplc_pickplace_single_v19.py",
     "v19-20261027-2310"),
    # ★ v11lite：单文件自包含 + 内联 Modbus，**只有 56KB**
    #   （推荐用这个，Sim IPT 编辑器加载最稳）
    ("aiplc_pickplace_v19lite.py", "aiplc_pickplace_v19lite.py",
     "v19-20261027-2310"),
]

#: 关键特征（必须在文件里出现）
REQUIRED = [
    # ★ 2026-10-27 21:45：候选首项是「混合轨迹(LIN/PTP)」—— 治「后仰式运动」
    #   （ReachJoints 瞬时到位 ⇒ 六步 1 秒 ⇒ 肉眼看不见 ⇒ 现场像「没反应」）
    "ReachJoints(LIN 直线)",
    # ★ v17 固定抓取姿态 + 真实速度限制
    "GRASP_POSE = [",
    "JOINT_VEL_LIMITS_DEG",
    # ★ v18 高度修正（治后仰的决定性修复）
    "TCP_HOME_Z = 1460.0",
    # ★ v19 运行时定位
    "def locate_scene_targets",
    "ReachJoints(PTP 关节)",
    "SCRIPT_VERSION",
    "def main(",
    # ★ 反馈码必须在「回原点」之前回写（否则回原点一卡住，平台永远收不到）
    "反馈码 <- %d（搬运本体结果）",
    # ★ 回原点用 ReachJoints（MoveJoints 会阻塞）
    "ReachJoints(回原点)",
    # ★ 必须有自建插值（否则运动瞬移，肉眼看不见）
    "def reach_joints_interp",
    # ★ 新协议：只看命令码，执行完清命令码
    "if code == 0:",
    "完成码 <- HR",
    # ★ 轨迹优化
    "def _traj_frames",
    "TRAJ_MAX_DEG_PER_FRAME",
    # ★ 完整抓取
    "IsGrasp 已置 True",
    # ★ 新命令
    "CMD_GRASP_ONLY",
    # ★ v16 混合轨迹（治后仰）
    "def move_tcp_lin",
    "def _traj_frames_lin",
    "ReachJoints(LIN 直线)",
    # ★ v17 固定抓取姿态 + 真实速度限制
    "GRASP_POSE = [",
    "JOINT_VEL_LIMITS_DEG",
    # ★ v18 高度修正（治后仰的决定性修复）
    "TCP_HOME_Z = 1460.0",
    # ★ v19 运行时定位
    "def locate_scene_targets",
]


def version_of(text: str) -> str:
    m = re.search(r"SCRIPT_VERSION\s*=\s*'([^']*)'", text)
    return m.group(1) if m else "(无)"


def verify(text: str, name: str, expect_ver: str) -> list:
    """返回问题列表。"""
    problems = []
    ver = version_of(text)
    if ver != expect_ver:
        problems.append("版本戳 = %s，期望 %s" % (ver, expect_ver))
    for feat in REQUIRED:
        if feat not in text:
            problems.append("缺少关键特征：%s" % feat)
    # 单文件版不能依赖外部 mbmini
    if "single" in name:
        if re.search(r"^\s*import mbmini", text, re.M):
            problems.append("单文件版仍有 import mbmini")
    # 不能有顶层 import clr
    try:
        tree = ast.parse(text)
        for node in tree.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "clr":
                        problems.append("有顶层 import clr")
    except SyntaxError as e:
        problems.append("语法错误：%s" % e)
        return problems
    # 末尾必须调用 main()
    called = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "main":
            called = True
    if not called:
        problems.append("末尾没有调用 main()")
    return problems


def main() -> int:
    expect = None
    if "--expect-version" in sys.argv:
        expect = sys.argv[sys.argv.index("--expect-version") + 1]

    print("=" * 70)
    print("发布到 Sim IPT PyCommand（带强制校验）")
    print("=" * 70)

    # 1. 先重新生成单文件版（从双文件版摘取）
    print()
    print("[1] 重新生成单文件版")
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "build_single_script.py")],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    print((r.stdout or "").strip())
    if r.returncode != 0:
        print((r.stderr or "").strip()[:300])
        print("[X] 生成失败")
        return 1

    # 2. 校验 + 发布
    print()
    print("[2] 校验并发布")
    bad = 0
    for src_name, dst_name, ver in PUBLISH:
        expect_ver = expect or ver
        src = TWIN / src_name
        if not src.exists():
            print("  [X] 源文件不存在：%s" % src)
            bad += 1
            continue
        text = src.read_text(encoding="utf-8")

        problems = verify(text, src_name, expect_ver)
        if problems:
            print("  [FAIL] %s" % src_name)
            for p in problems:
                print("         - %s" % p)
            bad += 1
            continue

        # v9lite 本身就是最终形态，不加说明头
        if "lite" in dst_name:
            (TARGET / dst_name).write_text(text, encoding="utf-8",
                                         newline="\n")
            problems3 = verify(text, dst_name, expect_ver)
            if problems3:
                print("  [FAIL] %s" % dst_name)
                for pp in problems3:
                    print("         - %s" % pp)
                bad += 1
                continue
            print("  [OK]   %-32s → %s  (版本 %s, %d 字节)"
                  % (src_name, dst_name, expect_ver, len(text.encode("utf-8"))))
            continue

        # 加上版本说明头
        marker = "# -*- coding: utf-8 -*-"
        note = (marker + "\n# ★★ v8 版本（2026-10-27 16:10）"
                "—— 第一个**实测能动**的版本\n"
                "#   探针14 实测：只有 Reach* 系列能用（0.2 秒响应），Move* 全阻塞。\n"
                "#   ★ 必须选**带 _v8 后缀**的文件。")
        out = note + text[len(marker):]

        # 发布后再校验一次（防拼接出错）
        problems2 = verify(out, dst_name, expect_ver)
        if problems2:
            print("  [FAIL] %s（拼接后校验不过）" % dst_name)
            for p in problems2:
                print("         - %s" % p)
            bad += 1
            continue

        TARGET.mkdir(parents=True, exist_ok=True)
        (TARGET / dst_name).write_text(out, encoding="utf-8", newline="\n")
        print("  [OK]   %-32s → %s  (版本 %s, %d 字节)"
              % (src_name, dst_name, expect_ver, len(out.encode("utf-8"))))

    # 3. 把所有源文件也同步过去（保持最新）
    print()
    print("[3] 同步其它源文件")
    for f in ("mbmini.py", "aiplc_pickplace_lite.py",
              "probe_drive3.py", "probe_smooth.py", "probe_scan.py",
              "probe_ctx.py", "probe_root.py", "probe_fmt.py",
              "probe_api8.py", "probe_bus.py"):
        p = TWIN / f
        if p.exists():
            (TARGET / f).write_text(p.read_text(encoding="utf-8"),
                                    encoding="utf-8", newline="\n")
            print("  %s" % f)

    print()
    print("=" * 70)
    if bad:
        print("[X] %d 个文件校验未通过 ⇒ **没有发布**" % bad)
        print("    先修上面的问题，别让用户跑旧代码")
        return 1
    print("[OK] 全部发布完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
