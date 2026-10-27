"""
孤儿连接防护的专项测试

【背景 —— 这份测试要防住什么】
本 PR 引入 `DeviceManager.remove_client()`（删档案 = 释放资源），
并在 `connect_all()` 里加了「建连后确认自己仍在册」的复查，
以消除「客户端已被移出 `_clients` 但 socket 仍开着」的孤儿连接。

评审指出：这个复查**只写在 connect_all() 一处**，而
`coordinated_send()` 与 `/api/connection/connect` 端点
是**完全相同的调用序列**却没有复查 ——
于是「删除档案 = 释放资源」这条新契约只对 connect_all 成立，
对其它同类调用点不成立，修复不完整。

修法：把不变式收进 `DeviceManager.connect_profile()`，
所有建连路径统一走它。

本文件测两件事：
  1. **静态守卫**：任何 `client_for(...)` 之后紧跟 `connect()` 的地方，
     都必须走 `connect_profile()` —— 防止以后又漏一处
  2. **动态验证**：真的模拟「建连期间档案被删」的竞态，
     确认 socket 被回收、不产生孤儿

运行：.venv/Scripts/python.exe backend/tests/test_orphan_guard.py
"""

import ast
import os
import pathlib
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.device import modbus_client as mc  # noqa: E402

PASS = 0
FAIL = 0
results: list = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    tag = "\033[92m PASS \033[0m" if cond else "\033[91m FAIL \033[0m"
    print(f"[{tag}] {name}" + (f"  {detail}" if detail else ""))


_ROOT = Path(__file__).resolve().parents[2]
_SRV = _ROOT / "backend" / "app"


# ============================================================
# 1. 静态守卫：所有建连路径必须走 connect_profile
# ============================================================
print("\n--- 1. 静态守卫：建连路径统一走 connect_profile ---")

# 【为什么必须做静态扫描】
# 评审说的失败模式是「同一类不变式散落成调用方各自实现」。
# 光靠运行时测试**测不出来** —— 因为竞态窗口极窄，
# 而「某个调用点漏了复查」在正常运行时永远不会显现。
#
# 静态扫描能直接回答那个真正的问题：
# **代码里还有没有「client_for + connect」这种裸调用序列？**
#
# 判定规则：
#   形如 `X.client_for(...)` 的调用，其结果**直接**被 `.connect()` 调用
#   ⇒ 是裸建连，必须改走 connect_profile

_CONNECT_PROFILE = "connect_profile"


def _is_client_for_call(node) -> bool:
    """这个表达式是不是 client_for(...) 的调用。"""
    return (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "client_for")


def _scan_scope(scope_node) -> list:
    """在一个作用域（模块 / 函数）内找裸调用。

    【关键：必须按作用域隔离变量】
    server.py 里有两个不同的函数都用 `cli` 这个变量名：
        第 474 行（临时直连端点）： cli = ModbusDeviceClient(tmp)
        第 591 行（外设控制端点）： cli = device_manager.client_for(p)
    如果按「变量名全局匹配」扫，第 474 行的 `cli.connect()`
    会被第 591 行的赋值「牵连」→ **误报**。
    反过来，如果按「只认同一函数」而漏了跨行/跨块的赋值，
    又会**漏报**。

    正确做法：按作用域（函数）分别处理 ——
    每个函数内独立建立「变量 → 来自 client_for」的映射。
    """
    hits = []
    from_client_for: set = set()

    # 建立本作用域内的「变量名 → 来自 client_for」映射
    for node in ast.walk(scope_node):
        if isinstance(node, ast.Assign) and _is_client_for_call(node.value):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    from_client_for.add(t.id)

    # 找本作用域内所有 .connect() 调用
    for node in ast.walk(scope_node):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "connect"):
            continue
        recv = func.value
        # 形态 A：直接链式  dm.client_for(p).connect()
        if _is_client_for_call(recv):
            hits.append((node.lineno, ast.unparse(node)[:70]))
        # 形态 B：变量中转  cli = dm.client_for(p) ; cli.connect()
        elif isinstance(recv, ast.Name) and recv.id in from_client_for:
            hits.append((node.lineno, ast.unparse(node)[:70]))

    return hits


def _scan_text(src: str) -> list:
    """找出「client_for(...) 的结果被 .connect() 调用」的地方。

    【为什么要处理「变量中转」】
    真实代码几乎不会写成一行：
        dm.client_for(p).connect()
    而是：
        cli = dm.client_for(p)
        ok = cli.connect()
    中间隔了一行。若只匹配「直接链式」形态，这种写法会被漏掉 ——
    而它恰恰是最常见的形态。所以必须回溯变量赋值。

    返回：[(行号, 源码片段), ...]
    """
    tree = ast.parse(src)
    hits = []

    # 逐个作用域处理（模块顶层 + 每个函数），
    # 避免不同函数里同名变量互相牵连。
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            hits.extend(_scan_scope(node))
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    hits.extend(_scan_scope(sub))
                else:
                    hits.extend(_scan_scope(sub))
        else:
            hits.extend(_scan_scope(node))

    return sorted(set(hits))


def _bare_client_for_connect(path: pathlib.Path) -> list:
    """扫一个文件，返回其中的裸 client_for + connect 调用点。"""
    return _scan_text(path.read_text(encoding="utf-8"))


# --- 1.1 DeviceManager 自身：client_for + connect 只应出现在 connect_profile 内 ---
mod_path = _SRV / "device" / "modbus_client.py"
mod_src = mod_path.read_text(encoding="utf-8")
mod_tree = ast.parse(mod_src)

# 定位 connect_profile 的函数体范围
_cp_range = None
for node in ast.walk(mod_tree):
    if isinstance(node, ast.FunctionDef) and node.name == _CONNECT_PROFILE:
        _cp_range = (node.lineno, node.end_lineno or node.lineno)
        break

check("DeviceManager 存在 connect_profile() 统一入口",
      _cp_range is not None,
      f"行号 {_cp_range}" if _cp_range else "未找到")

# 裸调用点（排除 connect_profile 内部的那一处 —— 那就是实现本身）
bare = []
for lineno, snippet in _bare_client_for_connect(mod_path):
    if _cp_range and _cp_range[0] <= lineno <= _cp_range[1]:
        continue          # connect_profile 内部的实现，不算漏网
    bare.append(f"modbus_client.py:{lineno}  {snippet}")

check("DeviceManager 内没有裸的 client_for + connect 调用",
      not bare,
      "; ".join(bare) if bare else
      "只有 connect_profile() 内部那一处（那是实现本身）")

# --- 1.2 server.py：API 端点必须走 connect_profile ---
#
# 【注意：这里只针对「从 client_for() 拿到的客户端」】
# server.py 里还有一处 `cli.connect()` —— 那是「临时直连」端点
# （手动输入 IP 试连），它**故意**不注册进 _clients、
# 用完就 disconnect()，本来就不存在「孤儿」问题。
# 扫描器按「client_for 的产物」判定，自动排除了这种情形。
srv_path = _SRV / "api" / "server.py"
srv_bare = [f"server.py:{ln}  {sn}"
            for ln, sn in _bare_client_for_connect(srv_path)]

check("API 层没有裸的 client_for + connect 调用",
      not srv_bare,
      "; ".join(srv_bare) if srv_bare else
      "所有端点都走 device_manager.connect_profile()"
      "（临时直连端点不适用 —— 它不注册进 _clients）")

# --- 1.2b 确认「临时直连」端点用的是独立客户端（不是 client_for 的产物）---
_tmp_src = srv_path.read_text(encoding="utf-8")
check("临时直连端点用的是独立 ModbusDeviceClient（不注册进 _clients，"
      "本来就不存在孤儿问题）",
      "tmp = DeviceProfile(" in _tmp_src
      and "cli = ModbusDeviceClient(tmp)" in _tmp_src,
      "确认 server.py 里存在「临时直连」的独立客户端路径")

# --- 1.3 静态扫描器本身有效（自检）---
# 【关键】如果扫描器漏掉了裸调用，它就是个摆设。
# 这里**用真实的扫描函数**去扫构造样例 —— 而不是重写一遍逻辑。
# （重写一遍等于测的是「我以为的扫描器」，不是真的那个。）
_self_src = '''
def f(dm, p):
    cli = dm.client_for(p)
    ok = cli.connect()
    return cli
'''
_self_hits = _scan_text(_self_src)
check("静态扫描器能识别裸调用形态（自检）",
      len(_self_hits) >= 1,
      f"扫描到 {len(_self_hits)} 处：{_self_hits}")

# --- 1.4 扫描器能识别「经过变量中转」的裸调用 ---
# 这一条更重要：真实代码常写成
#     cli = device_manager.client_for(p)
#     ok = cli.connect()
# 中间隔了一行，扫描器必须照样发现。
_self_src2 = '''
def f(dm, p):
    cli = dm.client_for(p)
    ok = cli.connect()
'''
_self_hits2 = _scan_text(_self_src2)
check("静态扫描器能识别「变量中转」的裸调用（自检）",
      len(_self_hits2) >= 1,
      f"扫描到 {len(_self_hits2)} 处：{_self_hits2}")

# --- 1.4b 扫描器不跨作用域串联同名变量（自检）---
# 这一条来自实测踩到的坑：server.py 里两个不同函数都用 `cli`，
# 其中一个来自 client_for、另一个不是 ——
# 按变量名全局匹配会**误报**。
_self_src2b = '''
def a(dm, p):
    cli = dm.client_for(p)
    cli.connect()

def b(tmp):
    cli = ModbusDeviceClient(tmp)
    cli.connect()
'''
_self_hits2b = _scan_text(_self_src2b)
check("扫描器不跨作用域串联同名变量（自检）",
      len(_self_hits2b) == 1,
      f"扫描到 {len(_self_hits2b)} 处（应为 1，只命中函数 a）：{_self_hits2b}")

# --- 1.5 扫描器不会误报「已经走 connect_profile 的地方」---
_self_src3 = '''
def f(dm, p):
    cli, ok, still = dm.connect_profile(p)
    return cli
'''
check("静态扫描器不误报 connect_profile 的正常用法（自检）",
      len(_scan_text(_self_src3)) == 0,
      f"扫描到 {len(_scan_text(_self_src3))} 处（应为 0）")


# ============================================================
# 2. 动态验证：真的模拟「建连期间档案被删」的竞态
# ============================================================
print("\n--- 2. 动态验证：建连期间档案被删 ⇒ 客户端被回收 ---")


class _SlowClient(mc.ModbusDeviceClient):
    """一个 connect() 很慢的客户端 —— 用来撑开竞态窗口。"""

    def __init__(self, profile):
        super().__init__(profile)
        self.connect_started = threading.Event()
        self.allow_connect = threading.Event()
        self.connect_called = 0
        self.disconnect_called = 0
        self.disconnect_at: list = []
        self.connect_done_at = 0.0

    def connect(self):
        self.connect_called += 1
        self.connect_started.set()
        # 模拟握手耗时：等主线程放行
        self.allow_connect.wait(timeout=5.0)
        r = super().connect()
        # 记录握手完成时刻 ——
        # connect_profile 的复查回收一定发生在**握手完成之后**；
        # remove_client 那次回收发生在握手**之前**（它先把客户端摘走）。
        self.connect_done_at = time.perf_counter()
        return r

    def disconnect(self):
        self.disconnect_called += 1
        # 记录时刻：用来区分「remove_client 回收的」与
        # 「connect_profile 复查后回收的」——
        # 只数次数会被前者的调用掩盖。
        self.disconnect_at.append(time.perf_counter())
        return super().disconnect()


def _make_profile(pid="p-orphan"):
    return mc.DeviceProfile(
        pid=pid, name="孤儿测试设备", role="plc",
        host="127.0.0.1", port=5020, slave_id=1, enabled=True,
    )


# --- 2.1 connect_profile 在档案被删时应放弃并回收 ---
dm = mc.DeviceManager()
prof = _make_profile()
slow = _SlowClient(prof)

# 把慢客户端塞进 _clients（绕过 client_for 的正常建连）
with dm._lock:
    dm._clients[prof.id] = slow

_ret_box = {}


def _run_connect():
    _ret_box["ret"] = dm.connect_profile(prof)


t = threading.Thread(target=_run_connect, daemon=True)
t.start()

# 等 connect() 真正开始（竞态窗口已撑开）
slow.connect_started.wait(timeout=3.0)

# 线程B：删档案 —— 把客户端移出 _clients
_removed_at = time.perf_counter()
removed = dm.remove_client(prof.id)

# 放行 connect()
slow.allow_connect.set()
t.join(timeout=5.0)

_ret = _ret_box.get("ret")
_cli_r, _ok_r, still_reg = (_ret if _ret else (None, None, None))

check("建连期间删档案 → remove_client 移除了客户端",
      removed is True,
      f"removed={removed}")

# 【关键断言】直接验证 connect_profile 返回的 still_registered
# —— 静态扫描器只能查「调用形态」，查不出「不变式本身失效」。
# 如果 connect_profile 内部不再做在册复查，
# 这条会立刻 FAIL（它会返回 True）。
check("connect_profile 返回 still_registered=False（客户端已被移出 _clients）",
      still_reg is False,
      f"still_registered={still_reg}")

# --- 2.2 关键行为断言：客户端已被 pop 出 _clients，且 socket 已断开 ---
check("删档案后客户端不在 _clients 里（没有孤儿留在册）",
      prof.id not in dm._clients,
      f"_clients keys={list(dm._clients.keys())}")

# 【精确判定】必须存在一次**在握手完成之后**的 disconnect ——
# 那才是 connect_profile 的「在册复查 → 回收」。
#
# 【为什么不能用更松的判据】
# · 只看总次数 >= 1：remove_client 自己也会调 disconnect ⇒ 抓不住
# · 只看「晚于 remove_client」：remove_client 的 disconnect 本身就在
#   remove_client 之后（它先 pop 再 disconnect）⇒ 同样抓不住
# · 唯一能区分的：**晚于握手完成** ——
#   remove_client 的回收发生在握手**之前**（那时还没连上，socket 也没建），
#   connect_profile 的回收发生在握手**之后**（socket 刚建好，必须回收）
_dis_after_handshake = [t for t in slow.disconnect_at
                        if t > slow.connect_done_at]
check("connect_profile 回收了刚连上的客户端（握手完成后主动 disconnect）",
      len(_dis_after_handshake) >= 1,
      f"disconnect 总数={slow.disconnect_called}，"
      f"其中握手完成之后的有 {len(_dis_after_handshake)} 次"
      f"（必须 >=1，否则说明 connect_profile 没回收 socket）")

check("客户端最终不是 connected 状态（socket 没留下）",
      not slow.connected,
      f"connected={slow.connected}")


# --- 2.3 connect_profile 在正常路径下不应误杀 ---
dm2 = mc.DeviceManager()
prof2 = _make_profile("p-normal")
normal = mc.ModbusDeviceClient(prof2)
with dm2._lock:
    dm2._clients[prof2.id] = normal

# 不删档案，直接调 connect_profile（connect 会失败 —— 没有从站在线）
# 关键是：客户端应**仍在册**，不应被误判为孤儿
cli2, ok2, still2 = dm2.connect_profile(prof2)
check("正常路径：客户端仍在册（不会被误判为孤儿）",
      still2 is True,
      f"still_registered={still2}")
check("正常路径：客户端仍在 _clients 里",
      prof2.id in dm2._clients,
      f"_clients keys={list(dm2._clients.keys())}")
check("正常路径：返回的 cli 就是册里那个（身份一致）",
      cli2 is normal,
      f"cli2={cli2!r}")


# --- 2.4 统一入口确实被各处调用（行为层验证）---
# 直接断言方法存在且签名一致 —— 防止有人改签名漏改调用点
import inspect  # noqa: E402

_sig = inspect.signature(dm.connect_profile)
check("connect_profile 签名为 (profile) → 返回三元组",
      list(_sig.parameters) == ["profile"]
      and len(_sig.return_annotation.__args__) == 3
      if hasattr(_sig.return_annotation, "__args__") else
      list(_sig.parameters) == ["profile"],
      f"签名={_sig}")


# ============================================================
# 3. 汇总
# ============================================================
print("\n" + "=" * 68)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 68)
sys.exit(0 if passed == total else 1)
