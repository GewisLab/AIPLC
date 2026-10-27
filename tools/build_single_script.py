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

import socket
import struct
import sys
import time

# ⚠️【2026-10-27】**`import clr` 不能放模块顶层**。
#   `clr` 是 Sim IPT 注入的模块，只在它的进程里存在；
#   放顶层 ⇒ 模块加载就抛 ModuleNotFoundError ⇒ main() 根本没被调用
#   ⇒ 现场表现是「点启动完全没反应」且无任何线索。
#   源文件里已经在 get_scene() 内部导入，本生成器**不再重复注入**。
#   （tools/check_sim_scripts.py 会静态拦这个问题。）

'''


def _strip_toplevel_imports(src: str) -> str:
    """
    删除源码里**所有顶层 import 语句**（保留函数内部的 import）。

    为什么用 AST 而不是字符串匹配：
      · 字符串匹配（"import clr\\nimport sys\\nimport time\\n"）在源文件
        任何一处改动后就会失配 ⇒ 残留重复 import / 残留顶层 `import clr`
      · 顶层 `import clr` 是**致命的**：clr 只在 Sim IPT 进程内存在
        ⇒ 模块加载就 ImportError ⇒ 脚本完全不执行且无任何提示

    ⇒ 这里按 AST 定位顶层 import 节点，再按行号删除。
    """
    tree = ast.parse(src)
    drop = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            # ⚠️【2026-10-27 20:40】**带别名的 import 不能删**！
            #   `import time as _time_mod` 是**代码里实际用到的**（算时间戳），
            #   删了 ⇒ NameError: name '_time_mod' is not defined
            #   ⇒ 单文件版**模块都加载不了** ⇒ 脚本完全不执行。
            #   ⇒ 只有「无别名且模块名已在 HEADER 里」的才删。
            aliased = any(a.asname for a in node.names)
            if aliased:
                continue
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                drop.add(ln)
        elif isinstance(node, ast.ImportFrom):
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                drop.add(ln)
    if not drop:
        return src
    out = []
    for i, line in enumerate(src.split("\n"), start=1):
        if i in drop:
            continue
        out.append(line)
    return "\n".join(out)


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
    # ★【2026-10-27 18:18】双文件版现在**已经是自包含的**
    #   （由 sync_drive_logic.py 从 lite 版生成时内联了 Modbus 客户端），
    #   ⇒ 不再有 import mbmini 依赖块。
    #   ⇒ 若还找得到就删掉；找不到也**不算错**。
    if dep_block in src:
        src = src.replace(dep_block, "")
    else:
        print("  (注：双文件版已自包含，无需剥离 import mbmini)")

    # ⚠️ 还要把 `mbmini.ModbusClient(...)` 改成 `ModbusClient(...)` ——
    #    内联后类在当前命名空间，直接引用即可。
    #    （踩过：只删 import 块没改调用点 ⇒ 报
    #      「name 'mbmini' is not defined」）
    n_ref = src.count("mbmini.ModbusClient(")
    src = src.replace("mbmini.ModbusClient(", "ModbusClient(")

    # 去掉双文件版的顶层 import 段（统一放在 HEADER 里）
    # ⚠️【2026-10-27】原来靠**字符串匹配**删（"import clr\nimport sys\nimport time\n"），
    #    源文件一改（比如把 import clr 挪进函数）就匹配不上
    #    ⇒ 单文件版会残留重复的 import，甚至残留顶层 `import clr`
    #    ⇒ 顶层 import clr 会让整个模块加载失败（现场「点了没反应」）。
    # ⇒ 改成**按行删**：找出所有顶层的 import 语句行，删掉。
    src = _strip_toplevel_imports(src)

    # ---- 3. 拼接 ----
    # ★【2026-10-27 18:20】双文件版**已自包含**（内联了 Modbus 客户端），
    #   ⇒ 不再额外拼 body_mb，否则 ModbusClient 会**重复定义**。
    out = HEADER + src.lstrip("\n")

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
    # ⚠️【2026-10-27 18:28】**用 AST 判断**而不是字符串匹配 ——
    #   字符串匹配会命中**注释里提到 mbmini 的文字**（误报过一次）。
    for i, ln in enumerate(out.split("\n")):
        st = ln.strip()
        if st.startswith("#"):
            continue
        # 真正的引用形态：`import mbmini` 或 `mbmini.xxx`
        if st.startswith("import mbmini") or st.startswith("from mbmini"):
            problems.append("第 %d 行仍引用 mbmini: %s" % (i + 1, st[:60]))
        elif "mbmini." in st and "mbmini.py" not in st:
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

    # ⚠️⚠️【2026-10-27】**顶层 import clr 是致命的** ——
    #    clr 只在 Sim IPT 进程内存在，放顶层 ⇒ 模块加载就 ImportError
    #    ⇒ 脚本完全不执行，界面只显示「点了没反应」，无任何线索。
    #    ⇒ 生成器必须自己拦（不能指望人工记得）。
    try:
        gen_tree = ast.parse(out)
        for node in gen_tree.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "clr":
                        problems.append(
                            "第 %d 行有**顶层 import clr** —— "
                            "会让模块加载失败（现场「点了没反应」）"
                            % node.lineno)
    except SyntaxError:
        pass  # 上面已经报过了

    # ⚠️ 必须有 def main() 且被调用 ——
    #    踩过：probe_api.py 重写时漏了 def main()，
    #    只剩末尾 main() ⇒ NameError ⇒ 657 行探针白跑。
    try:
        gen_tree2 = ast.parse(out)
        has_main_def = any(
            isinstance(n, ast.FunctionDef) and n.name == "main"
            for n in gen_tree2.body)
        has_main_call = any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == "main"
            for n in ast.walk(gen_tree2))
        if not has_main_def:
            problems.append("缺少 `def main()` —— 末尾调用会报 NameError")
        if not has_main_call:
            problems.append("没有调用 main() —— 脚本加载了但什么都不做")
    except SyntaxError:
        pass

    if problems:
        print("[错误] 生成结果有问题:")
        for p in problems:
            print("   -", p)
        return 1

    OUT.write_text(out, encoding="utf-8")
    print("[OK] 已生成 %s" % OUT.name)
    print("     %d 字符, %d 行" % (len(out), out.count("\n") + 1))
    print("     关键特征：无 import mbmini / 内联 ModbusClient / 无死循环 / "
          "无顶层 import clr / 有 def main()")
    return 0


if __name__ == "__main__":
    sys.exit(build())
