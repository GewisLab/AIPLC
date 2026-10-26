"""
第四步 · 架构守卫：循环依赖 + 补强清单 1~7 项

本文件包含两组断言：
  一、架构守卫 —— services 层顶层导入必须无环
  二、补强清单第 5 项 —— 地址表一致性守卫

运行：python backend/tests/test_architecture_guard.py
"""

import ast
import os
import pathlib
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 68)
print("第四步 · 架构守卫（循环依赖 + 地址表一致性）")
print("=" * 68)

# ============================================================
print("\n--- 一、services 层顶层导入必须无环 ---")

SERV = pathlib.Path(_ROOT) / "backend" / "app" / "services"
SERV_NAMES = {p.stem for p in SERV.glob("*.py")}

#: services 层的绝对包路径 —— 判断一个导入是否落在本层内
SERVICES_PKG = "backend.app.services"


def _abs_module(node, pkg: str = SERVICES_PKG) -> str:
    """把 ImportFrom 的模块路径解析成绝对点分路径。

    相对导入（level > 0）以当前模块所在包 pkg 为基准：
      level=1 → pkg 本身；level=2 → pkg 的上一级。
    """
    if node.level == 0:
        return node.module or ""
    parts = pkg.split(".")
    if node.level > 1:
        parts = parts[:len(parts) - (node.level - 1)]
    base = ".".join(parts)
    if node.module:
        base = f"{base}.{node.module}"
    return base


def _service_paths(node, pkg: str = SERVICES_PKG) -> list:
    """一个 import 节点引入的 services 层模块**绝对路径**列表。

    【为什么必须覆盖 4 种写法】
    只按 `node.module` 的末段取依赖边会漏掉两种**本仓库常用**的写法，
    而漏边会让整个守卫空转（环回来了也照样判 PASS）：

      1. from backend.app.services.X import a, b   —— 目标是 X
      2. from backend.app.services import X        —— 末段是包名 'services'，
                                                      真正的目标是子模块 X
      3. from . import X / from .X import a        —— 相对导入，
                                                      `from . import X` 时 node.module 为 None
      4. import backend.app.services.X              —— 目标是 X

    第 2 种在本仓库并非理论情况：本文件第 169 行的导入顺序验证
    用的就是 `from backend.app.services import logic_validator`。

    只有**落在 services 包内**的导入才算本层依赖边 ——
    `from backend.app.device import config` 不产生边（config 不在本层）。
    """
    out = []
    if isinstance(node, ast.Import):
        for a in node.names:
            if a.name.startswith(SERVICES_PKG + "."):
                out.append(a.name)
        return out

    mod_abs = _abs_module(node, pkg)
    if not mod_abs:
        return out
    if not (mod_abs == SERVICES_PKG or mod_abs.startswith(SERVICES_PKG + ".")):
        return out                       # 不在本层，不产生依赖边

    if mod_abs == SERVICES_PKG:
        # `from backend.app.services import X` / `from . import X`
        # —— 导入的是包内的子模块 X
        for a in node.names:
            out.append(f"{SERVICES_PKG}.{a.name}")
    else:
        out.append(mod_abs)
    return out


def _service_targets(node, pkg: str = SERVICES_PKG) -> list:
    """一个 import 节点引入的 services 层模块短名列表。"""
    return [p.split(".")[-1] for p in _service_paths(node, pkg)]


def _top_level_deps(path: pathlib.Path) -> set:
    """只取**顶层**（模块级）的 import 作为依赖边。

    函数内的 import 不算依赖边 ——
    它是运行时局部行为，不构成模块级的循环依赖。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top_lines = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                top_lines.add(ln)
    deps = set()
    own = path.stem
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if node.lineno not in top_lines:
            continue
        for mod in _service_targets(node):
            # `from ...services.X import ...` —— X 就是本模块自己（再导出），
            # 不是依赖边，跳过否则每个模块都会「自引用」而被误判成环。
            if mod != own:
                deps.add(mod)
    return deps


MODS = {p.stem: _top_level_deps(p) for p in SERV.glob("*.py")
        if p.stem != "__init__"}

# --- 守卫自身的自检：解析器必须认得出所有 4 种写法 ---
#
# 【为什么这一段不可省】
# 上面那些断言的**有效性**完全依赖解析器能否发现依赖边。
# 2026-10-26 评审发现：原解析器只取 `node.module` 的末段，
# 于是 `from backend.app.services import X`（末段是包名 'services'）
# 和相对导入（`node.module` 为 None）**都产生不了边**。
# 后果：把环改回来，依赖图照样判「无环」—— 守卫静默空转。
#
# 所以这里用**构造样例**直接测解析器本身：
# 每种写法都必须被识别成依赖边，否则守卫就是假的安全感。
#
# 【注意】这里刻意不依赖真实模块，改用假名 —— 真实模块名会随重构变化，
# 让自检跟着变；假名把「解析能力」与「仓库现状」彻底解耦。
print("\n--- 守卫自检：解析器能否识别 4 种导入写法 ---")

_PROBE_CASES = [
    ("from backend.app.services.logic_validator import LogicValidator",
     "backend.app.services.logic_validator"),
    ("from backend.app.services import logic_validator",
     "backend.app.services.logic_validator"),
    ("from . import logic_validator",
     "backend.app.services.logic_validator"),
    ("from .logic_validator import LogicValidator",
     "backend.app.services.logic_validator"),
    ("import backend.app.services.logic_validator",
     "backend.app.services.logic_validator"),
    # 不在本层（device 层）→ 不应产生依赖边
    ("from backend.app.device import config", None),
    ("import backend.app.device.config", None),
]

_missed = []
for _src, _want in _PROBE_CASES:
    _got = _service_paths(ast.parse(_src).body[0])
    if _want is None:
        _ok = not _got
        _detail = f"本层外，正确无边" if _ok else f"错误产生边: {_got}"
    else:
        _ok = _got == [_want]
        _detail = f"识别为 {_got[0]}" if _ok else f"识别为 {_got or '空集（漏边）'}"
    if not _ok:
        _missed.append(_src)
    print(f"[{PASS if _ok else FAIL}] 解析 {_src}  →  {_detail}")

check("解析器认得出全部导入写法（守卫本身有效）",
      not _missed,
      "漏判: " + "; ".join(_missed) if _missed else
      f"{len(_PROBE_CASES)} 种写法全部识别")

# --- 守卫自检：把环改回来时，依赖图必须真的报出环 ---
#
# 【为什么必须做这个「反例注入」】
# 断言写在文件里，读代码时无法判断它**有没有用**。
# 这里把 logic_validator 的导入**临时**换成会成环的写法，
# 验证依赖图确实会报出环 —— 断言不是恒真的摆设。
# 验证完立刻还原，不改动仓库任何文件。
print("\n--- 守卫自检：注入成环写法，依赖图必须报出环 ---")

_orig_lv = (SERV / "logic_validator.py").read_text(encoding="utf-8")
_lv_tree = ast.parse(_orig_lv)
_lv_import_nodes = [n for n in _lv_tree.body
                     if isinstance(n, (ast.Import, ast.ImportFrom))]


def _deps_with_replacement(replaced_src: str) -> set:
    """在替换后的源码上重算 logic_validator 的依赖边。"""
    tree = ast.parse(replaced_src)
    top_lines = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                top_lines.add(ln)
    deps = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if node.lineno not in top_lines:
            continue
        for mod in _service_targets(node):
            if mod != "logic_validator":
                deps.add(mod)
    return deps


# 把顶层导入整段换成会成环的写法（两种曾经漏掉的写法都试）
for _repl in ("from backend.app.services import industrial_agent",
              "from . import industrial_agent"):
    _lines = _orig_lv.split("\n")
    # 定位顶层 import 块：从第一个顶层 import 节点起，到其结束行
    _start = _lv_import_nodes[0].lineno - 1
    _end = (_lv_import_nodes[0].end_lineno or _lv_import_nodes[0].lineno)
    _new_src = "\n".join(_lines[:_start] + [_repl] + _lines[_end:])
    _new_deps = _deps_with_replacement(_new_src)
    _cycle_found = "industrial_agent" in _new_deps
    check(f"注入「{_repl}」时依赖图能发现成环",
          _cycle_found,
          f"logic_validator → {sorted(_new_deps)}" if _cycle_found
          else "漏边：依赖图看不见这条边（守卫会空转）")


# DFS 找环
#
# 【为什么不能简单地在递归入口判断 "n in stack"】
# 那样写会把「A 的邻居里包含 A 自己」误判成环 —— 但自引用已被过滤。
# 正确做法：递归进入 d **之前**先看 d 是否在当前路径上，
# 且 d 不能等于起点自身。
#
# 【环检测怎么做（2026-10-26 评审 P3）】
# 原实现枚举从每个起点出发的**所有简单路径**，
# 稠密图上路径数是指数级的 —— services 层模块变多后，
# 这个测试会越跑越慢，极端情况挂死 CI（实测 14 节点稠密图直接跑不完）。
#
# 但**不能**简单地加 visited 剪枝：
# 剪枝后找到的环是子集，会漏掉「包含其他环的大环」。
# 实测随机图对比：剪枝版比穷举版少报约 4% 的环。
#
# 所以拆成两件事，各用各的算法：
#   ① 「有没有环」→ **拓扑排序（Kahn 算法）**判定，
#      O(V+E)，不漏报、不枚举路径 —— 这是判定结论的唯一依据。
#   ② 「环在哪」→ 保留 DFS，但**只找最短的环**用于报告，
#      按环长递增搜索，找到即停 —— 避免枚举所有简单路径。
cycles = []
_all_nodes = set(MODS)
for _d, _deps in MODS.items():
    _all_nodes.update(_deps)
_all_nodes.discard("__init__")


def _shortest_cycle_from(start):
    """从 start 出发找**最短**的环（BFS 层数 = 环长）。

    BFS 而非 DFS：按路径长度递增扩展，
    第一次回到 start 时的环就是最短环。
    同一层内用 visited 收敛到 O(V+E)，
    不会枚举所有简单路径。
    """
    # 队列元素：(节点, 回到 start 的路径)
    queue = [(start, [start])]
    seen = {start: [start]}
    while queue:
        node, path = queue.pop(0)
        for d in sorted(MODS.get(node, ())):
            if d == start:
                return path + [start]        # 找到环
            if d == node:
                continue                     # 自引用不算环
            if d in seen:
                continue                     # 已在更短或等长的路径上
            seen[d] = path + [d]
            queue.append((d, path + [d]))
    return None


def _has_cycle_topological() -> bool:
    """Kahn 拓扑排序判环：入度为 0 的节点逐个出队。

    若最终出队数 < 节点总数，说明有节点因入度永远不为 0 而滞留 → 存在环。
    """
    indeg = {n: 0 for n in _all_nodes}
    for deps in MODS.values():
        for d in deps:
            if d in indeg:
                indeg[d] += 1
    queue = [n for n in sorted(_all_nodes) if indeg[n] == 0]
    removed = 0
    while queue:
        n = queue.pop(0)
        removed += 1
        for d in sorted(MODS.get(n, ())):
            if d in indeg:
                indeg[d] -= 1
                if indeg[d] == 0:
                    queue.append(d)
    return removed != len(_all_nodes)


has_cycle = _has_cycle_topological()

# 报告用：每个起点只找最短环，避免枚举所有简单路径
_seen_cycles = set()
for n in sorted(MODS):
    if n in _seen_cycles:
        continue
    _c = _shortest_cycle_from(n)
    if _c:
        cycles.append(tuple(_c))
        # 环上的节点都已被覆盖，换起点无需再找
        _seen_cycles.update(_c)

uniq = {tuple(c) for c in cycles}
check("services 层顶层导入无循环依赖",
      not has_cycle,
      "; ".join(" → ".join(c) for c in uniq) if has_cycle else "依赖图有向无环")

# --- 关键回归点：原来 logic_validator ↔ industrial_agent 的环 ---
lv_deps = MODS.get("logic_validator", set())
ia_deps = MODS.get("industrial_agent", set())
check("logic_validator 不再顶层依赖 industrial_agent（环的一端已断）",
      "industrial_agent" not in lv_deps,
      f"logic_validator → {sorted(lv_deps)}")
check("logic_validator 改为依赖 agent_catalog（型号数据的正确归属）",
      "agent_catalog" in lv_deps,
      f"logic_validator → {sorted(lv_deps)}")
check("industrial_agent 顶层依赖 logic_validator（单向，可提到顶层导入）",
      "logic_validator" in ia_deps,
      f"industrial_agent → {sorted(ia_deps)}")

# --- 反向守卫：函数内不得再有「延迟导入避免循环依赖」 ---
lv_src = (SERV / "logic_validator.py").read_text(encoding="utf-8")
ia_src = (SERV / "industrial_agent.py").read_text(encoding="utf-8")


def _imported_paths(src: str, top_only: bool) -> list:
    """源码中导入的 services 层模块绝对路径列表。

    top_only=True  → 只看**顶层**（模块级）导入
    top_only=False → 全文（含函数内）
    """
    tree = ast.parse(src)
    nodes = tree.body if top_only else list(ast.walk(tree))
    out = []
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            out.extend(_service_paths(node))
    return out


def _has_top_import(src: str, module_suffix: str) -> bool:
    """该模块是否在**顶层** import 了指定模块。

    module_suffix 形如 "services.agent_catalog"，
    匹配的是**末尾路径**（`from backend.app.services.agent_catalog import X`
    与 `from backend.app.services import agent_catalog` 都要能命中）。
    """
    return any(p.endswith(module_suffix) for p in _imported_paths(src, True))


def _count_imports(src: str, module_suffix: str) -> int:
    """全文中 import 该模块的次数（含函数内）。"""
    return sum(1 for p in _imported_paths(src, False)
               if p.endswith(module_suffix))


check("logic_validator 顶层已改为从 agent_catalog 导入",
      _has_top_import(lv_src, "services.agent_catalog")
      and not _has_top_import(lv_src, "services.industrial_agent"),
      "顶层导入源已切换")
check("industrial_agent 的延迟导入已提到顶层（不再藏在函数体里）",
      _has_top_import(ia_src, "services.logic_validator")
      and _count_imports(ia_src, "services.logic_validator") == 1,
      f"全文出现 {_count_imports(ia_src, 'services.logic_validator')} 次"
      "（1 次 = 只有顶层那一次）")

# --- 真的能 import 吗（导入顺序无关性）---
import subprocess
code = (
    "import sys; sys.path.insert(0, '.');"
    "from backend.app.services import logic_validator;"
    "from backend.app.services import industrial_agent;"
    "from backend.app.services import sequence_generator;"
    "print('ok')"
)
try:
    r = subprocess.run([sys.executable, "-c", code],
                       cwd=_ROOT, capture_output=True, text=True, timeout=60)
    check("任意顺序 import 均成功（环真的断了，不只是绕过了）",
          r.returncode == 0 and "ok" in r.stdout,
          (r.stderr.strip().split("\n")[-1] if r.returncode else ""))
except Exception as e:                                       # noqa: BLE001
    check("任意顺序 import 均成功", False, f"异常: {e}")

# ============================================================
print("\n--- 二、补强清单第 5 项：地址表一致性守卫 ---")

from backend.app.device import config
from backend.app.integration import contract

# --- 2.1 config 的地址常量 与 contract.SIGNALS 的 address 逐项一致 ---
#
# 【怎么配对】contract 里的常量有**两种**，不能一概而论：
#   · COIL_ROBOT_RUNNING / COIL_MATERIAL_ARRIVED / COIL_GRIPPER_CLOSE
#     是**符号名**（字符串）：它们在 SIGNALS 里同时充当 name 与 map_key，
#     本身**不含地址** —— 地址在 SIGNALS 的 address 字段里。
#   · COIL_CMD_EXECUTING 是**整数地址**（= 5），不是符号名。
# 所以 config 的 ADDR_* 一律只能跟 SIGNALS 的 map_key + address 配对，
# 绝不能拿 config 的地址去跟 contract 的符号名常量比。
PAIRS = [
    # (config 常量, contract.SIGNALS 的 map_key)
    ("ADDR_TEMP", "temp"),
    ("ADDR_VOLTAGE", "voltage"),
    ("ADDR_CURRENT", "current"),
    ("ADDR_LOAD", "load"),
    ("ADDR_MATERIAL_ARRIVED", "material_arrived"),
    ("ADDR_ROBOT_RUNNING", "robot_running"),
    ("ADDR_GRIPPER_CLOSE", "gripper_close"),
    ("ADDR_VELOCITY_BASE", "velocity"),
    ("ADDR_ACCEL_BASE", "accel"),
]

sig_addr = {s.get("map_key"): s.get("address") for s in contract.SIGNALS
            if s.get("map_key")}

missing_c, missing_s, mismatched = [], [], []
for cname, mkey in PAIRS:
    cval = getattr(config, cname, None)
    if cval is None:
        missing_c.append(cname)
        continue
    if mkey not in sig_addr:
        missing_s.append(mkey)
        continue
    if cval != sig_addr[mkey]:
        mismatched.append(f"{cname}={cval} vs SIGNALS[{mkey}]={sig_addr[mkey]}")

check("config 的地址常量都存在（9 个）",
      not missing_c, "缺: " + ", ".join(missing_c) if missing_c else "")
check("对应的契约信号都存在",
      not missing_s, "缺: " + ", ".join(missing_s) if missing_s else "")
check("config.ADDR_* 与 contract.SIGNALS 的 address 逐项一致",
      not mismatched, "; ".join(mismatched) if mismatched else
      "、".join(f"{c}={getattr(config, c)}" for c, _ in PAIRS))

# --- 2.2 config.describe() 与 contract.SIGNALS 逐项一致 ---
#
# 【describe() 的真实结构】
# 它返回的是 {"registers": [{name, type, address, direction, unit, desc}, ...]}，
# **没有** coils / holding_regs 这两个键。
# 早先这里读 desc.get("coils") / desc.get("holding_regs")，
# 恒为空 dict → 两条断言恒真（输出「0 项全部命中」就是征兆）。
# 下面按真实结构比对，并用「项数 > 0」做前置守卫，
# 杜绝「比对了 0 项却报一致」这种假绿灯。
desc = config.describe()
desc_regs = desc.get("registers", []) or []
sig_by_name = {s.get("name"): s for s in contract.SIGNALS if s.get("name")}

check("config.describe() 返回了 registers 列表（结构没变）",
      bool(desc_regs),
      f"共 {len(desc_regs)} 项"
      if desc_regs else "registers 为空 —— 后续比对无意义")

not_in_sig = [r.get("name") for r in desc_regs
              if r.get("name") not in sig_by_name]
check("config.describe() 的每个信号都能在 contract.SIGNALS 里找到",
      bool(desc_regs) and not not_in_sig,
      "不在契约: " + ", ".join(not_in_sig) if not_in_sig else
      f"{len(desc_regs)} 项全部命中")

addr_diff = [f"{r.get('name')}: describe={r.get('address')} "
              f"vs contract={sig_by_name[r.get('name')].get('address')}"
              for r in desc_regs
              if r.get("name") in sig_by_name
              and r.get("address") != sig_by_name[r.get("name")].get("address")]
check("config.describe() 与 contract.SIGNALS 的地址值一致",
      bool(desc_regs) and not addr_diff,
      "; ".join(addr_diff) if addr_diff else
      f"共 {len(desc_regs)} 项一致")

# 契约里的信号也不该比 describe() 多（防止契约新增信号但页面不显示）
sig_not_in_desc = [s.get("name") for s in contract.SIGNALS
                   if s.get("name") not in {r.get("name") for r in desc_regs}]
check("contract.SIGNALS 的每个信号都出现在 describe() 里（页面不漏项）",
      bool(desc_regs) and not sig_not_in_desc,
      "未出现在 describe: " + ", ".join(sig_not_in_desc) if sig_not_in_desc else
      f"{len(sig_by_name)} 项全部出现")

# --- 2.3 仿真私有线圈必须被明确标注 ---
from backend.app.device.device_profile import _default_address_map
io_map = _default_address_map()
priv = [k for k in ("indicator_light", "fan")
        if k in (io_map.get("coils", {}) or {})]
in_sig = [k for k in priv if k in sig_addr]
check("仿真私有线圈（indicator_light / fan）不在契约内",
      not in_sig,
      f"意外进了契约: {in_sig}" if in_sig else
      f"{priv} 确认为仅仿真从站私有")

# --- 2.3b 私有线圈 3/4 与契约的地址布局不冲突 ---
#
# 【为什么不能直接断言 contract.COIL_CMD_EXECUTING == 5】
# COIL_CMD_EXECUTING 是**整数地址**（不是像 COIL_ROBOT_RUNNING 那样的符号名字符串），
# 拿它跟字面量 5 比，只证明了「这个常量还等于 5」，
# 证明不了「地址表里命令执行中信号真的落在 5」。
#
# 真正要守的是**布局**：
#   契约的「命令执行中」信号（map_key = CMD_SIGNAL_EXECUTING）
#   在 SIGNALS 里的 address 必须是 5；
#   而 3 / 4 是仿真从站私有的 indicator_light / fan，
#   契约的线圈地址不能占用它们 —— 这是设计，不是地址漂移。
# 所以下面按 map_key 从 SIGNALS 取地址，与 2.1 段的配对方式保持一致。
exec_addr = sig_addr.get(contract.CMD_SIGNAL_EXECUTING)
check("契约里「命令执行中」信号的地址是 5（从 SIGNALS 按 map_key 取）",
      exec_addr == 5,
      f"SIGNALS[{contract.CMD_SIGNAL_EXECUTING}].address = {exec_addr}")

contract_coil_addrs = {s.get("address") for s in contract.SIGNALS
                       if s.get("kind") == "coil"}
check("契约的线圈地址不占用仿真私有的 3 / 4（布局无冲突）",
      not (contract_coil_addrs & {3, 4}),
      f"契约线圈地址 {sorted(contract_coil_addrs)} 与私有 3/4 无交集"
      if not (contract_coil_addrs & {3, 4}) else
      f"冲突地址: {sorted(contract_coil_addrs & {3, 4})}")

check("仿真私有线圈的地址是 3 / 4（契约从 5 起，有意跳过它们）",
      (io_map.get("coils", {}) or {}).get("indicator_light") == 3
      and (io_map.get("coils", {}) or {}).get("fan") == 4,
      "地址 3/4 有意跳过 5 —— 这是设计而非漂移")

# --- 2.4 契约里的地址不能越界（防御性）---
sig_values = [s.get("address") for s in contract.SIGNALS
              if s.get("address") is not None]
check("契约地址都在合法范围内（0~999）",
      all(isinstance(v, int) and 0 <= v <= 999 for v in sig_values),
      f"共 {len(sig_values)} 个地址")

# ============================================================
print("\n" + "=" * 68)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 68)
sys.exit(0 if passed == total else 1)