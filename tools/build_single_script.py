# -*- coding: utf-8 -*-
"""
生成「单文件自包含粘贴版」搬运脚本。

【为什么需要这个工具】
实际要粘进 Sim IPT 内置脚本编辑器的是**单文件版**：
Modbus TCP 客户端内联在脚本里，不 `import mbmini`。
理由：粘贴后的脚本不在 `PyCommand` 目录里，import 外部模块必然失败。

⚠️ 【2026-10-26 踩过的坑】
单文件版最初是**手工拼接**出来的，结果它与双文件版**越改越不同步**：
改了双文件版的 find_tool_part（排除 Base_1）后，单文件版没跟着改，
测试跑出来 `grab -> Base_1` —— 工件被挂到机器人基座上，物理上是错的。
还因为它仍留着 `while True`，把 GUI 堵死。

⇒ 本工具把「双文件版 + mbmini」**自动合成**成单文件版，
   只要双文件版改了，重跑本工具即可，**不可能不同步**。

【用法】
    .venv/Scripts/python.exe tools/build_single_script.py
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TWIN = ROOT / "docs" / "twin_scripts"
SRC = TWIN / "aiplc_pickplace.py"          # 双文件版（仓库源码形态）
MBMINI = TWIN / "mbmini.py"                # Modbus 客户端
OUT = TWIN / "aiplc_pickplace_single.py"   # 单文件版（粘贴用）

HEADER = '''# -*- coding: utf-8 -*-
# ==============================================================================
# AIPLC 虚拟产线 · 闭环搬运脚本（单文件自包含版 · 直接粘贴到 Sim IPT）
# ==============================================================================
# ⚠️ 本文件是**自动生成**的，不要手改！
#    源文件：docs/twin_scripts/aiplc_pickplace.py（双文件版）
#    生成器：tools/build_single_script.py
#    改逻辑请改源文件，然后重跑生成器。
#
# 【用途】
#   复制本文件全部内容 → 粘贴进 Sim IPT 的「脚本编辑器」运行。
#
# 【它做什么】
#   在 Sim IPT 进程内读一次 Modbus 命令通道：
#     · 有待执行命令 → 执行搬运（移到工件 → 抓取 → 移到工位 → 放下 → 回原点）
#       → 回写反馈码 HR204（与命令码一致才算成功）→ 复位触发位 → 退出
#     · 无待执行命令 → 打印场景自检信息（工件/工具坐标系/关节角/仿真状态）
#       → 退出
#
#   ⚠️ 【单次执行，不是轮询】原设计是 `while True` 死循环轮询，
#      结果把 Sim IPT 的 **GUI 主线程堵死**，界面直接卡住。
#      官方脚本全部是 `main()` 跑一次就 return（ABBStandard.py 等），
#      反射 ScriptBase 也没有定时器钩子 ⇒ 脚本必须单次执行。
#      持续闭环由**平台侧 ↔ 自研从站的六步握手**承担。
#
# 【为什么自己写 Modbus 客户端（内联在下方）】
#   官方脚本用 getModbus()/setModbus()，但这两个函数在本机不存在
#   （HedraSim.dll 缺失，import 就崩），导致反馈码恒为 0。
#   脚本跑在 Sim IPT 进程内（IronPython 2.7），装不了现代 pymodbus，
#   于是用原生 socket 手写 Modbus TCP —— 见本文件下方的 ModbusClient。
#
# 【驱动方式：官方 RobotUtil API + 运行时自标定】
#   · Lab3dCore.Lab3dPart.PartUtility.RobotUtil 是官方封装：
#       MoveTcpTarget / MoveJointsWithTcpTarget / ReachTcpTarget /
#       MoveJoints / ReachJoints /
#       GetJointsValueFromTcpTarget / GetTcpTargetFromJointsValue
#     文档明确写「如果仿真未开启，会自动开启仿真，操作完成后再关闭仿真」
#     ⇒ 自带仿真开关，比手工控制 Sim IPT 可靠。
#   · TCP 目标数组的长度与单位文档没写 ⇒ 脚本**运行时自标定**：
#       关节角 → TCP目标 → 平移+δ → 反算关节角 → 变了才算对（闭环验证）。
#   · 兜底 Common.DragTcpFromDragFrame：**单位是毫米**。
#
# 【★ 单位陷阱（现场故障根因）】
#   官方示例 settcpposition.py / getmatrix.py 里的 `mat[12] /= 1000`、`*= 1000`
#   是给 **rj（HedraSim）通道**用的 —— **那套是米**。
#   Lab3dCore.Common 这套**吃的是毫米**。
#   两套混用 ⇒ 坐标缩小 1000 倍 ⇒ 机器人几乎不动
#   ⇒ 现场表现就是「点了启动没反应」。**Common 路径不要除 1000。**
#
# 【目标坐标（基座系，mm）】
#   工件 Cuboid_1 相对基座 = (-387.1412, 1354.0158, 0)
#   工位 工作台    相对基座 = ( 933.8835,       0, 0)
#   （探针 3 实测 + 算术验证：GetTcpDragFrame(mgr,'Tool_1',Base_1)
#     恰等于 Tool_1 世界坐标 − 基座坐标 ⇒ 第三参数是参考系）
#
# 【Python 2 / 3 双兼容】
#   Sim IPT 内嵌解释器是 IronPython 2.7，但本文件刻意只用两边都合法的语法
#   （except X as e / print(...)），这样也能在本地 Py3 下做回归测试。
# ==============================================================================

import clr
import socket
import struct
import sys
import time

'''


def build() -> int:
    src = SRC.read_text(encoding="utf-8")
    mb = MBMINI.read_text(encoding="utf-8")

    # ---- 1. 摘出 mbmini 的可执行主体（跳过文件头说明与 import）----
    marker = "import socket\nimport struct\n"
    if marker not in mb:
        print("[错误] mbmini.py 结构变了，找不到 import 段")
        return 1
    body_mb = mb.split(marker, 1)[1]
    idx = body_mb.find("# ---- 功能码 ----")
    if idx < 0:
        print("[错误] mbmini.py 里找不到「功能码」分节")
        return 1
    body_mb = body_mb[idx:].rstrip()

    # ---- 2. 摘出双文件版的主体（去掉它自己的 import 段与外部依赖）----
    dep_block = (
        "# 让同目录的 mbmini.py 可被 import（IronPython 的 sys.path 不含脚本目录）\n"
        "sys.path.insert(0, r'D:\\机器人大赛\\Sim IPT\\Sim IPT\\PyCommand')\n"
        "\n"
        "import mbmini\n"
    )
    if dep_block not in src:
        print("[错误] 双文件版里找不到 import mbmini 依赖块，"
              "请同步更新 build_single_script.py")
        return 1
    src = src.replace(dep_block, "")

    # ⚠️ 还要把 `mbmini.ModbusClient(...)` 改成 `ModbusClient(...)` ——
    #    内联后类在当前命名空间，直接引用即可。
    #    （踩过：只删 import 块没改调用点 ⇒ 报
    #      「name 'mbmini' is not defined」）
    n_ref = src.count("mbmini.ModbusClient(")
    src = src.replace("mbmini.ModbusClient(", "ModbusClient(")

    # 去掉双文件版的 import 段（统一放在 HEADER 里）
    for old in ("import clr\nimport sys\nimport time\n",
                "import clr\nimport sys\nimport time\n\n"):
        if old in src:
            src = src.replace(old, "", 1)
            break

    # ---- 3. 拼接 ----
    out = HEADER + body_mb + "\n\n\n" + src.lstrip("\n")

    # ---- 4. 校验 ----
    try:
        ast.parse(out)
    except SyntaxError as e:
        print("[错误] 生成结果语法有误: %s" % e)
        return 1

    problems = []
    if "import mbmini" in out:
        problems.append("仍残留 import mbmini")
    # ⚠️ 任何形式的 mbmini 引用都不该存在（不只是 import）
    #    踩过：只删了 import 块，调用点 `mbmini.ModbusClient(...)` 还在
    #    ⇒ 运行时报「name 'mbmini' is not defined」
    for i, ln in enumerate(out.split("\n")):
        st = ln.strip()
        if st.startswith("#"):
            continue
        if "mbmini" in st:
            problems.append("第 %d 行仍引用 mbmini: %s" % (i + 1, st[:60]))
    if "class ModbusClient" not in out:
        problems.append("缺少内联的 ModbusClient")
    if out.count("class ModbusClient") != 1:
        problems.append("ModbusClient 重复定义")
    if out.count('result = ["OK"') != 1:
        problems.append("result 定义重复或缺失")
    if "while True" in out:
        # 允许注释里出现（官方脚本对照说明），但不允许是真正的循环语句
        for i, ln in enumerate(out.split("\n")):
            st = ln.strip()
            if st.startswith("while True") and not st.startswith("#"):
                problems.append("第 %d 行仍有真正的 while True 循环" % (i + 1))
    if problems:
        print("[错误] 生成结果有问题:")
        for p in problems:
            print("   -", p)
        return 1

    OUT.write_text(out, encoding="utf-8")
    print("[OK] 已生成 %s" % OUT.name)
    print("     %d 字符, %d 行" % (len(out), out.count("\n") + 1))
    print("     关键特征：无 import mbmini / 内联 ModbusClient / 无死循环")
    return 0


if __name__ == "__main__":
    sys.exit(build())
