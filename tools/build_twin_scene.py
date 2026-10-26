# -*- coding: utf-8 -*-
r"""
⚠️⚠️ 【已作废 · 2026-10-26】本流程产出的场景 **Sim IPT 打不开** ⚠️⚠️

它依赖 `inject_scene_script.py`，而那个工具的字节级替换会破坏
.msgpack 里 ext 类型的标记 ⇒ .NET 反序列化失败 ⇒ 文件打不开。
（实测：用户反馈 `产线搭建2_带搬运脚本_标记.hemz` 打不开。）

**替代方案**：在 Sim IPT 内置脚本编辑器里粘贴脚本 ——
脚本是单文件自包含版，用 `scripts/copy_pickplace.bat` 一键复制到剪贴板。

【原文（工具说明，保留供追溯）】
一键生成「带搬运脚本的产线场景」

【为什么需要】
答辩只有 8 分钟，赛前现场在 Sim IPT 里粘贴脚本是高风险动作。
实测发现 `产线搭建2.hemz` 的 ScriptAction 节点**内嵌了完整 Python 源码**
（`scriptType: "Python"` + `scriptCode: "<源码>"`）——
说明**脚本可以提前存进场景**，Sim IPT 加载场景就自带脚本，现场零粘贴。

本脚本把这条流程固化：
  搬运脚本(.py)  →  注入场景  →  预览图加标记  →  放进 Layout 目录

【产出】
  D:\机器人大赛\产线搭建2_带搬运脚本_标记.hemz
  D:\机器人大赛\Sim IPT\Sim IPT\CAMData\Layout\\  （同名副本）

【什么时候需要重跑】
  改了 `docs/twin_scripts/aiplc_pickplace.py` 之后 —— 场景里存的是快照，
  改完脚本不重跑，场景里跑的还是旧版。

【用法】
    .venv/Scripts/python.exe tools/build_twin_scene.py
"""
from __future__ import annotations

import sys

if "--force" not in sys.argv:
    print("[已作废] 本流程产出的场景在 Sim IPT 里打不开（2026-10-26 实测）。")
    print("        原因：注入工具的字节级替换破坏了 msgpack 的 ext 类型标记。")
    print("        替代方案：内置脚本编辑器粘贴，")
    print("        用 scripts\\copy_pickplace.bat 一键复制。")
    print("        确需强行运行请加 --force。")
    sys.exit(1)


import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PY = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace.py"
TOOLS = ROOT / "tools"

SCENE_DIR = Path(r"D:\机器人大赛")
BASE_SCENE = SCENE_DIR / "产线搭建2.hemz"
OUT_SCENE = SCENE_DIR / "产线搭建2_带搬运脚本_标记.hemz"
LAYOUT_DIR = SCENE_DIR / "Sim IPT" / "Sim IPT" / "CAMData" / "Layout"


def run(desc: str, cmd: list) -> bool:
    print(f"--- {desc} ---")
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = (r.stdout or "").strip()
    if out:
        for line in out.splitlines():
            print(f"  {line}")
    if r.returncode != 0:
        print(f"  [失败] 退出码 {r.returncode}")
        if r.stderr:
            for line in r.stderr.strip().splitlines()[-5:]:
                print(f"  {line}")
        return False
    return True


def main() -> int:
    print("=" * 66)
    print("生成「带搬运脚本的产线场景」")
    print("=" * 66)
    print()

    if not SCRIPT_PY.exists():
        print(f"! 找不到搬运脚本: {SCRIPT_PY}")
        return 1
    if not BASE_SCENE.exists():
        print(f"! 找不到基准场景: {BASE_SCENE}")
        return 1
    print(f"搬运脚本 : {SCRIPT_PY}")
    print(f"基准场景 : {BASE_SCENE}")
    print()

    # 步骤 1：注入脚本
    tmp = SCENE_DIR / "产线搭建2_带搬运脚本.hemz"
    if not run("步骤 1/3 注入脚本到场景", [
            sys.executable, str(TOOLS / "inject_scene_script.py"),
            str(SCRIPT_PY), str(tmp)]):
        return 1
    print()

    # 步骤 2：预览图加标记
    if not run("步骤 2/3 预览图加标记（便于在下拉框里认出）", [
            sys.executable, str(TOOLS / "mark_scene_preview.py"),
            str(tmp), str(OUT_SCENE)]):
        return 1
    print()

    # 步骤 3：放进 Layout
    if LAYOUT_DIR.exists():
        dst = LAYOUT_DIR / OUT_SCENE.name
        try:
            import shutil
            shutil.copy2(OUT_SCENE, dst)
            print(f"--- 步骤 3/3 放进 Layout 目录 ---")
            print(f"  [OK] {dst}")
        except Exception as e:  # noqa: BLE001
            print(f"  [失败] 复制到 Layout 失败: {e}")
            return 1
    else:
        print(f"! Layout 目录不存在: {LAYOUT_DIR}")
        return 1
    print()

    # 复核
    print("--- 复核：场景里的脚本是否与仓库一致 ---")
    try:
        import zipfile

        import msgpack
        src = SCRIPT_PY.read_text(encoding="utf-8")
        with zipfile.ZipFile(OUT_SCENE) as z:
            inner = [n for n in z.namelist()
                     if n.lower().endswith(".hemz")][0]
            data = z.read(inner)
        i = data.find(b"scriptCode")
        up = msgpack.Unpacker(raw=False, strict_map_key=False,
                              max_buffer_size=0)
        up.feed(data[i + len(b"scriptCode"):])
        got = next(iter(up))
        if got == src:
            print(f"  [OK] 一致（{len(got)} 字符）")
        else:
            print(f"  [失败] 不一致（场景 {len(got)} vs 仓库 {len(src)}）")
            return 1
        n_joint = data.count(b"remote_siemens_plc_robot_joint")
        print(f"  [OK] 六关节地址绑定 {n_joint} 处仍在")
    except Exception as e:  # noqa: BLE001
        print(f"  [失败] 复核异常: {type(e).__name__}: {e}")
        return 1

    print()
    print("=" * 66)
    print("完成。答辩时在 Sim IPT 里打开：")
    print(f"  {OUT_SCENE.name}")
    print("（预览图右下角有橙色标记，别开错）")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
