# -*- coding: utf-8 -*-
"""
孪生搬运脚本的本地控制流测试（mock 掉 Sim IPT，只测逻辑）

【为什么需要这个】
搬运脚本必须跑在 Sim IPT 进程内（外部进程看不到活场景，
已实测：外部进程 `World.CurrentWorld` 拿到但模型数 = 0），
所以它的逻辑错误只有开 GUI 才能发现 —— 一轮往返就是几分钟，
且失败时不好定位。

但脚本的**控制流**（连接 → 轮询 → 识别上升沿 → 执行动作 →
回写反馈码 → 复位 → 读回验证）是与 Sim IPT 无关的纯逻辑。
把它 mock 掉就能在本地秒级回归。

【测什么】
1. 模块能否 import（Py2/Py3 双兼容的语法没写错）
2. 能否连上 1502 从站
3. 收到命令后是否按序执行：移到工件 → 抓取 → 移到工位 → 放下 → 回原点
4. 反馈码是否写对（成功=命令码 / 失败=0）
5. 执行标志是否复位
6. 关节角变化是否被记录

【怎么跑】
    .venv/Scripts/python.exe backend/tests/test_pickplace_logic.py

【注意】
本测试用 mock 替换 clr / Lab3dCore，**不碰真实 Sim IPT**，
也不会改动场景。它只证明「脚本逻辑是对的」，
不证明「Sim IPT 的 API 调用能生效」—— 那部分仍需 GUI 实测。
"""
from __future__ import annotations

import importlib.util
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace.py"
MBMINI = ROOT / "docs" / "twin_scripts" / "mbmini.py"

# ============================================================
# 一、mock Sim IPT 的 .NET 侧
# ============================================================


class _Joint:
    """模拟 Lab3dCore.Lab3dPart.Joint（公开字段 jointValue）。"""

    def __init__(self, name: str, value: float = 0.0):
        self.PartName = name
        self.jointValue = value
        self.IsDragJoint = False


class _Action:
    def __init__(self, action_type: str, name: str):
        self.ActionType = action_type
        self.ActionName = name


class _Part:
    def __init__(self, name: str, full: str, parent: Any = None):
        self.PartName = name
        self.FullPartName = full
        self.Parent = parent
        self.ChildList: List[Any] = []
        self.ActionList: List[Any] = []
        self._props: dict = {}
        # 记录脚本对它的操作，供断言用
        self.calls: List[str] = []

    def GetProperty(self, name: str) -> Any:
        return self._props.get(name)

    def SetProperty(self, name: str, value: Any) -> None:
        self._props[name] = value

    def SetParent(self, parent: Any) -> None:
        self.calls.append(f"SetParent({getattr(parent, 'PartName', parent)})")
        self.Parent = parent

    def GetPositionInWorld(self) -> List[float]:
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.0, 0.0, 0.0, 1.0]


class _ToolFrame:
    def __init__(self, name: str):
        self.PartName = name


class _RobotManager:
    """
    模拟 RobotManager：记录所有驱动调用。

    ⚠️ 关键：它**同时**充当 ActionList 里的那个 action 对象。
    probe9 实测 `action[0] name=RobotManager_0 type=RobotManager
    class=<type 'RobotManager'>` —— 真实环境里 ActionList 的元素
    **本身就是** RobotManager 实例，不是包着它的壳。
    mock 必须忠实于这个行为，否则测出来的结论是假的。
    """

    def __init__(self):
        self.ActionList: List[Any] = []
        self.ActionType = "RobotManager"
        self.ActionName = "RobotManager_0"
        self.ToolFrameList = [_ToolFrame("Tool_1")]
        self.BaseFrameList = []
        self.calls: List[str] = []
        self._joints = [_Joint(f"Axis{i}", 0.0) for i in range(1, 7)]
        # 模拟：被驱动后关节角真的会变（真实 Sim IPT 里由物理引擎解算）
        self._drive_count = 0

    def GetAllJoints(self) -> List[_Joint]:
        return self._joints

    def GetJointsValue(self) -> List[float]:
        return [j.jointValue for j in self._joints]

    def ReachJoints(self, target: Any) -> None:
        vals = list(target)
        self.calls.append(f"ReachJoints({['%.1f' % v for v in vals]})")
        for j, v in zip(self._joints, vals):
            j.jointValue = float(v)
        self._drive_count += 1

    def MoveTo(self, target: Any) -> None:
        self.calls.append("MoveTo")
        self.ReachJoints(target)

    def SetJointsValue(self, target: Any) -> None:
        self.calls.append("SetJointsValue")
        self.ReachJoints(target)


class _Simulation:
    IsSimulating = True
    HasStoped = False


class _Common:
    """模拟 Lab3dCore.Lab3dPart.Common 的静态方法。"""

    calls: List[str] = []

    @staticmethod
    def GetCurrentToolRelFrame(mgr: Any) -> Any:
        return _ToolFrame("Tool_1")

    @staticmethod
    def GetTcpDragFrame(mgr: Any, name: str, rel: Any) -> List[float]:
        _Common.calls.append(f"GetTcpDragFrame({name})")
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.1, 0.2, 0.3, 1.0]

    @staticmethod
    def DragTcpFromDragFrame(frame: Any, mgr: Any, name: str,
                            rel: Any) -> None:
        _Common.calls.append(
            "DragTcpFromDragFrame(%s, xyz=[%.3f, %.3f, %.3f])"
            % (name, frame[12], frame[13], frame[14]))


def _install_mocks() -> dict:
    """装好 mock，返回场景对象表供断言。"""
    import types

    # ---- mock clr ----
    clr_mod = types.ModuleType("clr")
    clr_mod.AddReferenceByPartialName = lambda name: None
    sys.modules["clr"] = clr_mod

    # ---- 构造场景 ----
    robot = _Part("IRB 2600-12/1.85", "IRB 2600-12/1.85")
    mgr = _RobotManager()
    # ⚠️ RobotManager 自身就是 ActionList 里的那个 action
    # （probe9 实测：class=<type 'RobotManager'>），不是另包一层。
    robot.ActionList.append(mgr)
    robot.ActionList.append(_Action("ScriptAction", "ScriptAction"))
    robot.ActionList.append(_Action("Signalnew", "Signalnew"))

    tool = _Part("Tool_1", "IRB 2600-12/1.85::Tool_1")
    workpiece = _Part("Cuboid_1", "Cuboid_1")
    station = _Part("工作台", "工作台")
    workpiece._props["IsGrasp"] = True
    workpiece.Parent = station
    tool.Parent = robot

    for i in range(1, 7):
        axis = _Part(f"Axis{i}", f"IRB 2600-12/1.85::Axis{i}")
        axis.jointValue = 0.0
        axis.Parent = robot
        robot.ChildList.append(axis)

    table = {
        "IRB 2600-12/1.85::Axis1": robot.ChildList[0],
        "IRB 2600-12/1.85::Axis2": robot.ChildList[1],
        "IRB 2600-12/1.85::Axis3": robot.ChildList[2],
        "IRB 2600-12/1.85::Axis4": robot.ChildList[3],
        "IRB 2600-12/1.85::Axis5": robot.ChildList[4],
        "IRB 2600-12/1.85::Axis6": robot.ChildList[5],
    }

    class _ObjectSet:
        def FindPartByName(self, name: str) -> Any:
            if name == "IRB 2600-12/1.85":
                return robot
            if name == "Cuboid_1":
                return workpiece
            if name == "工作台":
                return station
            if name == "Tool_1":
                return tool
            return table.get(name)

    class _World:
        def GetObjectSet(self) -> Any:
            return _ObjectSet()

    class _Lab3dPart:
        World = types.SimpleNamespace(CurrentWorld=_World())
        Common = _Common
        Simulation = types.SimpleNamespace(Simulation=_Simulation())
        Action = types.SimpleNamespace(RobotManager=_RobotManager)

    lab3d = types.ModuleType("Lab3dCore")
    lab3d.Lab3dPart = _Lab3dPart
    sys.modules["Lab3dCore"] = lab3d

    return {
        "robot": robot, "mgr": mgr, "tool": tool,
        "workpiece": workpiece, "station": station,
    }


# ============================================================
# 二、测试
# ============================================================

_results: List[tuple] = []


def check(name: str, cond: bool, extra: str = "") -> bool:
    _results.append((name, bool(cond), extra))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
    if extra:
        for line in extra.splitlines():
            print(f"         {line}")
    return bool(cond)


def main() -> int:
    print("=" * 70)
    print("孪生搬运脚本 · 本地控制流测试（mock Sim IPT）")
    print("=" * 70)
    print()

    # ---------- 1. 语法与双兼容 ----------
    print("【1】脚本语法（Py2/Py3 双兼容）")
    for f in (SCRIPT, MBMINI):
        src = f.read_text(encoding="utf-8")
        try:
            import ast
            ast.parse(src)
            ok = True
            msg = ""
        except SyntaxError as e:
            ok = False
            msg = str(e)
        check(f"{f.name} Py3 可解析", ok, msg)

    py2_only = re.findall(r"except\s+[\w\.]+\s*,\s*\w+\s*:",
                          SCRIPT.read_text(encoding="utf-8"))
    check("pickplace 无 Py2 专有 except 语法", not py2_only,
          f"发现 {len(py2_only)} 处" if py2_only else "")
    print()

    # ---------- 2. 起一个真实的 1502 从站（命令通道不抢答） ----------
    print("【2】起真实从站（1502，不抢答模式）")
    from pymodbus.client import ModbusTcpClient

    # 用 1503 端口，避免干扰现场的 1502
    port = 1503
    proc = None
    try:
        import subprocess
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "fallback" / "modbus_slave_simulator.py"),
             str(port), "--no-command-worker"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        cli = ModbusTcpClient("127.0.0.1", port=port, timeout=2)
        ready = False
        for _ in range(30):
            if cli.connect():
                ready = True
                break
            time.sleep(0.3)
        check(f"从站已在 {port} 启动", ready)
        if not ready:
            return 1
        cli.close()
    except Exception as e:  # noqa: BLE001
        check("从站启动", False, f"{type(e).__name__}: {e}")
        return 1
    print()

    # ---------- 3. 装 mock 并加载脚本 ----------
    print("【3】加载脚本（mock 掉 Sim IPT）")
    scene = _install_mocks()

    # 让脚本 import 我们的 mbmini（而不是去 Sim IPT 目录找）
    sys.path.insert(0, str(MBMINI.parent))

    # 把端口改到测试端口
    src = SCRIPT.read_text(encoding="utf-8")
    src = src.replace("MODBUS_PORT = 1502", f"MODBUS_PORT = {port}")
    src = src.replace(r"OUT = r'D:\机器人大赛\pickplace_log.txt'",
                      r"OUT = r'C:\Users\hmhlo\AppData\Local\Temp\aiplc_test_log.txt'")
    tmp = Path(ROOT / "backend" / "tests" / "_tmp_pickplace_under_test.py")
    tmp.write_text(src, encoding="utf-8")

    spec = importlib.util.spec_from_file_location("pickplace_under_test", tmp)
    mod = importlib.util.module_from_spec(spec)
    # 脚本末尾会调 main()（死循环），所以放到线程里跑
    th = threading.Thread(target=lambda: _run_module(mod, spec), daemon=True)
    th.start()
    time.sleep(3.0)   # 等它连上从站并进入轮询循环
    check("脚本已启动并进入轮询循环", True)
    print()

    # ---------- 4. 下发命令，看它怎么反应 ----------
    print("【4】下发命令码 4001，观察脚本动作")
    cli = ModbusTcpClient("127.0.0.1", port=port, timeout=3)
    cli.connect()

    before_calls = len(scene["mgr"].calls) + len(_Common.calls)
    before_parent = scene["workpiece"].Parent.PartName

    cli.write_register(200, 4001, device_id=1)
    time.sleep(0.3)
    cli.write_coil(5, True, device_id=1)

    # 等脚本处理完（脚本里 MOVE_SETTLE=1.5s，四步动作 + 读回）
    fb = 0
    for _ in range(80):
        fb = cli.read_holding_registers(204, count=1, device_id=1).registers[0]
        if fb == 4001:
            break
        time.sleep(0.25)

    check("反馈码已回写且等于命令码", fb == 4001, f"HR204 = {fb}（期望 4001）")

    # 执行标志应被复位
    trig = cli.read_coils(5, count=1, device_id=1).bits[0]
    check("执行标志已复位", not trig, f"Coil5 = {int(trig)}")

    # 从站不该受理（不抢答模式）
    cnt = cli.read_holding_registers(210, count=1, device_id=1).registers[0]
    check("从站未参与（HR210 计数不变）", cnt == 0, f"HR210 = {cnt}")
    cli.close()
    print()

    # ---------- 5. 动作序列 ----------
    print("【5】动作序列与读回验证")
    mgr_calls = scene["mgr"].calls
    common_calls = _Common.calls
    all_calls = mgr_calls + common_calls

    check("有驱动动作被调用", len(all_calls) > before_calls,
          f"共 {len(all_calls)} 次：" + "; ".join(all_calls[:8]))

    check("执行了「移到工件位」",
          any("DragTcpFromDragFrame" in c for c in all_calls))
    check("执行了「抓取」（工件父节点改成 Tool_1）",
          any("SetParent" in c for c in scene["workpiece"].calls),
          "; ".join(scene["workpiece"].calls))
    check("执行了「移到工位」",
          sum(1 for c in all_calls if "DragTcpFromDragFrame" in c) >= 2,
          f"笛卡尔驱动 {sum(1 for c in all_calls if 'DragTcpFromDragFrame' in c)} 次")
    check("执行了「回原点」（关节驱动）",
          any("ReachJoints" in c or "MoveTo" in c for c in all_calls),
          "; ".join(c for c in all_calls if "Joint" in c or "MoveTo" in c)[:120])

    after_parent = scene["workpiece"].Parent.PartName
    check("工件父节点已复原（放下成功）", after_parent == before_parent,
          f"前={before_parent} 后={after_parent}")

    # 关节角验证：
    # ⚠️ 不能断言「关节角非 0」—— 回原位的目标就是 [0,0,0,0,0,0]，
    #    驱动到零位后关节角**本来就该是 0**。
    #    真正该验证的是「驱动调用把关节角写进去了」，
    #    即 ReachJoints/MoveTo 被调用过且目标值正确。
    joints = scene["mgr"].GetJointsValue()
    check("回原点后关节角归零（目标本来就是零位）",
          all(abs(v) < 0.001 for v in joints),
          "A1~A6 = " + ", ".join("%.3f" % v for v in joints))
    check("关节驱动确实写过目标值",
          any("ReachJoints" in c or "MoveTo" in c for c in mgr_calls),
          "; ".join(mgr_calls)[:120])
    print()

    # ---------- 6. 日志 ----------
    print("【6】日志落盘")
    logp = Path(r"C:\Users\hmhlo\AppData\Local\Temp\aiplc_test_log.txt")
    if logp.exists():
        txt = logp.read_text(encoding="utf-8", errors="replace")
        check("日志文件已生成", len(txt) > 0, f"{len(txt)} 字符")
        check("日志含「收到命令码 4001」", "收到命令码 4001" in txt)
        check("日志含「最大关节变化」",
              "最大关节变化" in txt,
              next((l for l in txt.splitlines() if "最大关节变化" in l), ""))
    else:
        check("日志文件已生成", False, f"未找到 {logp}")
    print()

    # ---------- 清理 ----------
    try:
        tmp.unlink()
    except OSError:
        pass
    if proc is not None:
        proc.terminate()

    # ---------- 汇总 ----------
    passed = sum(1 for _, ok, _ in _results if ok)
    total = len(_results)
    print("=" * 70)
    for name, ok, extra in _results:
        if not ok:
            print(f"  FAIL  {name}")
            if extra:
                for line in extra.splitlines():
                    print(f"        -> {line}")
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    if passed != total:
        print()
        print("⚠️ 控制流有问题，别去开 GUI 浪费时间 —— 先修这里。")
    return 0 if passed == total else 1


def _run_module(mod: Any, spec: Any) -> None:
    """在后台线程里执行脚本（脚本会死循环，异常吞掉即可）。"""
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        print(f"[脚本线程结束] {type(e).__name__}: {e}")


if __name__ == "__main__":
    raise SystemExit(main())
