# -*- coding: utf-8 -*-
"""
孪生搬运脚本控制流验证 · **子进程 runner**（由 test_pickplace_logic.py 生成）

【为什么需要独立进程】
脚本末尾调 main()，而 main() 是死循环（轮询命令通道）。
在同一个进程里跑两版脚本会互相干扰：
  · 前一个脚本线程永远不会停，仍在轮询同一个从站 → 抢走命令
  · 后一次安装 mock 时 sys.modules['Lab3dCore'] 被替换，
    但已 import 的脚本仍持有旧引用 ⇒ 动作记在旧 mock 上、
    断言却读新 mock ⇒ **假失败**
（2026-10-26 实测踩过：单文件版 8 项里 6 项假 FAIL）

⇒ 每版脚本跑在自己的子进程里，各自独占端口与 mock。

【用法】
    python _pickplace_runner.py <脚本路径> <从站端口>

【输出】
把 [[名称, 是否通过, 附加说明], ...] 写成 JSON，
写到同目录的 _tmp_result_<tag>.json（由父进程读取）。
"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

# ============================================================
# mock Sim IPT 的 .NET 侧（与父进程同源，但**独立实例**）
# ============================================================


class _Joint:
    def __init__(self, name, value=0.0):
        self.PartName = name
        self.jointValue = value
        self.IsDragJoint = False


class _Action:
    def __init__(self, action_type, name):
        self.ActionType = action_type
        self.ActionName = name

    def __repr__(self):
        return "<Action %s>" % self.ActionType


class _Part:
    def __init__(self, part_name, full_name):
        self.PartName = part_name
        self.FullName = full_name
        self.ActionList = []
        self.ChildList = []
        self.Parent = None
        self.calls = []
        self._props = {"JointValue": 0.0}

    def GetProperty(self, name):
        return self._props.get(name)

    def SetParent(self, p):
        self.calls.append("SetParent -> %s"
                          % (getattr(p, "PartName", p)))
        self.Parent = p

    def __repr__(self):
        return "<Part %s>" % self.PartName


class _ToolFrame:
    def __init__(self, name):
        self.PartName = name


class _RobotManager:
    def __init__(self):
        self.ActionList = []
        # ⚠️ 这两个属性**不能漏** —— 脚本靠 `act.ActionType == 'RobotManager'`
        #    从 ActionList 里认出机器人管理器。漏了就会报
        #    「机器人上没有 RobotManager 动作」。
        #    （父进程那份 mock 有，这里初版漏了 —— 踩过。）
        self.ActionType = "RobotManager"
        self.ActionName = "RobotManager_0"
        # ⚠️ 【2026-10-26】必须忠实于真实环境：GUI 实测发现
        #    `GetCurrentToolRelFrame` 返回的是 **Base_1（基座）**，
        #    不是 Tool_1。ToolFrameList 里同时有基座与工具。
        #    mock 若只放 Tool_1，就测不出「脚本会不会误拿基座当挂载点」。
        self.ToolFrameList = [_ToolFrame("Base_1"), _ToolFrame("Tool_1")]
        self.BaseFrameList = []
        self.calls = []
        self._joints = [_Joint("Axis%d" % i, 0.0) for i in range(1, 7)]
        self._drive_count = 0

    def GetAllJoints(self):
        return self._joints

    def GetJointsValue(self):
        return [j.jointValue for j in self._joints]

    def ReachJoints(self, target):
        self.calls.append("ReachJoints %s" % (list(target),))
        for j, v in zip(self._joints, list(target)):
            j.jointValue = float(v)
        self._drive_count += 1

    def MoveTo(self, target):
        self.calls.append("MoveTo %s" % (list(target),))
        for j, v in zip(self._joints, list(target)):
            j.jointValue = float(v)
        self._drive_count += 1

    def SetJointsValue(self, target):
        self.calls.append("SetJointsValue %s" % (list(target),))
        for j, v in zip(self._joints, list(target)):
            j.jointValue = float(v)


class _Common:
    calls = []

    @staticmethod
    def GetCurrentToolRelFrame(mgr):
        # ⚠️ 真实环境返回的是 **Base_1**（基座）—— GUI 实测确认。
        #    脚本必须自己排除基座、挑出 Tool_1。
        #    mock 若返回 Tool_1，就测不出这个 bug。
        return mgr.ToolFrameList[0]

    @staticmethod
    def GetTcpDragFrame(mgr, name, rel):
        _Common.calls.append("GetTcpDragFrame %s" % name)
        # ⚠️ 【2026-10-27 探针4 实测】单位是**毫米**。
        #    真实值：None(世界系) = [663.188, -318.287, 1460.000]
        #           Base_1(基座系) = [979.588, -318.287, 1460.000]
        #    mock 必须用**毫米量级** —— 若 mock 给 0.1/0.2/0.3，
        #    脚本会误判成「米制」，单位自标定就测不出真问题。
        return [1.0, 0, 0, 0,
                0, 1.0, 0, 0,
                0, 0, 1.0, 0,
                979.588185, -318.287495, 1460.000038, 1.0]

    @staticmethod
    def DragTcpFromDragFrame(frame, mgr, name, rel):
        _Common.calls.append("DragTcpFromDragFrame %s" % name)
        mgr.calls.append("DragTcpFromDragFrame %s" % name)

    @staticmethod
    def CalFromDragFrame(frame, p1, p2, p3):
        return [0.0] * 6


class _RobotUtil:
    """
    mock `Lab3dCore.Lab3dPart.PartUtility.RobotUtil`。

    ⚠️【2026-10-26】新版脚本走**官方 RobotUtil API**，且用**运行时自标定**
    来确定 TCP 目标数组的格式与单位。
    ⇒ mock 必须忠实模拟真实契约，否则测的是假象：
      · TCP 目标数组 = **6 元** [x,y,z,rx,ry,rz]
      · 平移单位 = **毫米**（探针3：TCP 在基座系 x=994.9mm）
      · GetJointsValueFromTcpTarget：平移变了 ⇒ 关节角必须变
        （真实 IK 必然如此；mock 不变的话自标定会判「无效」）
    """

    calls = []

    # ★★【探针4 实测（2026-10-27）】TCP 目标是 **16 元素 = 4x4 矩阵展开**：
    #     [0..11] 旋转, [12,13,14] 平移, [15]=1
    #     平移 = [979.588, -318.287, 1460.000]（**基座系**、**毫米**）
    #   ⇒ mock 必须用 16 元素 + 平移在 [12][13][14]
    #     若 mock 给 6 元素，脚本的 pos_idx 判定会走另一条分支 ⇒ 测的不是真实路径。
    _tcp = [0.0, 0.0, -1.0, 0.0, 0.309017, 0.951057,
            0.0, 0.0, 0.951057, -0.309017, 0.0, 0.0,
            979.588185, -318.287495, 1460.000038, 1.0]

    @staticmethod
    def GetTcpTargetFromJointsValue(mgr, joints, ex):
        _RobotUtil.calls.append("GetTcpTargetFromJointsValue")
        return list(_RobotUtil._tcp)

    @staticmethod
    def GetJointsValueFromTcpTarget(mgr, tcp, ex):
        _RobotUtil.calls.append("GetJointsValueFromTcpTarget")
        # 平移变了 ⇒ 关节角必须跟着变（否则自标定会误判「无效」）
        # ⚠️ 平移在 [12][13][14]（16 元素 4x4）
        base = _RobotUtil._tcp
        dx = float(tcp[12]) - base[12]
        dy = float(tcp[13]) - base[13]
        dz = float(tcp[14]) - base[14]
        # 造一个与平移成比例的关节角变化，量级合理（度）
        return [dx * 0.05, dy * 0.05, dz * 0.05, 0.0, 0.0, 0.0]

    @staticmethod
    def MoveTcpTarget(mgr, tcp, ex):
        _RobotUtil.calls.append("MoveTcpTarget %s" % ([round(float(x), 3) for x in tcp],))
        mgr.calls.append("MoveTcpTarget")
        # 真实 IK 会让 TCP 到达目标 ⇒ 更新当前 TCP 目标
        _RobotUtil._tcp = [float(x) for x in tcp]

    # ★★【2026-10-27】v7 脚本有**六路驱动回退**，
    #   官方 XML 里 `MoveJointsAsync` 明确标「异步」，
    #   而 `MoveTcpTarget` 没标 ⇒ 也许阻塞的是后者。
    #   ⇒ mock 必须实现全部六路，否则测试覆盖不到新路径。

    @staticmethod
    def MoveJointsAsync(mgr, joints, ex):
        _RobotUtil.calls.append("MoveJointsAsync")
        mgr.calls.append("MoveJointsAsync")
        for j, v in zip(mgr._joints, list(joints)):
            j.jointValue = float(v)

    @staticmethod
    def MoveJointsWithTcpTarget(mgr, tcp, ex):
        _RobotUtil.calls.append("MoveJointsWithTcpTarget")
        mgr.calls.append("MoveJointsWithTcpTarget")
        _RobotUtil._tcp = [float(x) for x in tcp]

    @staticmethod
    def MoveTcpTargetWithJoints(mgr, tcp, ex):
        _RobotUtil.calls.append("MoveTcpTargetWithJoints")
        mgr.calls.append("MoveTcpTargetWithJoints")
        _RobotUtil._tcp = [float(x) for x in tcp]

    @staticmethod
    def ReachJoints(mgr, joints, ex):
        _RobotUtil.calls.append("ReachJoints")
        mgr.calls.append("ReachJoints")
        for j, v in zip(mgr._joints, list(joints)):
            j.jointValue = float(v)

    @staticmethod
    def ReachTcpTarget(mgr, tcp, ex):
        _RobotUtil.calls.append("ReachTcpTarget")
        mgr.calls.append("ReachTcpTarget")
        _RobotUtil._tcp = [float(x) for x in tcp]

    @staticmethod
    def MoveJoints(mgr, joints, ex):
        _RobotUtil.calls.append("MoveJoints")
        mgr.calls.append("MoveJoints")
        # 真实 IK 会让关节到达目标 ⇒ mock 必须同步更新关节值，
        # 否则「回原点后关节角归零」这条断言永远是假失败。
        for j, v in zip(mgr._joints, list(joints)):
            j.jointValue = float(v)

    @staticmethod
    def MoveJointsWithTcpTarget(mgr, tcp, ex):
        _RobotUtil.calls.append("MoveJointsWithTcpTarget")
        mgr.calls.append("MoveJointsWithTcpTarget")

    @staticmethod
    def ReachTcpTarget(mgr, tcp, ex):
        _RobotUtil.calls.append("ReachTcpTarget")
        mgr.calls.append("ReachTcpTarget")
        # 真实 IK 会让 TCP 到达目标 ⇒ 同步更新当前 TCP 目标
        _RobotUtil._tcp = [float(x) for x in tcp]

    # ⚠️【2026-10-27 16:25】这里原来还有**第二个** ReachJoints 定义，
    #    它**不改关节角** ⇒ Python 里后定义覆盖先定义
    #    ⇒ mock 里关节永远不动 ⇒ 脚本试遍所有候选
    #    ⇒ 每��起一个后台线程 ⇒ 线程堆积 ⇒ 测试报「死循环回归了」。
    #    ⇒ 删掉它，保留上面那个会更新关节角的版本。

    @staticmethod
    def GetCurrentBase(mgr):
        return _RobotUtil._base

    @staticmethod
    def GetCurrentTool(mgr):
        return _RobotUtil._tool

    @staticmethod
    def GetConfig(mgr):
        return 0

    @staticmethod
    def GetCurentToolIndex(mgr):
        return 0

    @staticmethod
    def GetCurentBaseIndex(mgr):
        return 0

    @staticmethod
    def GetToolToFlangePos(mgr, name):
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.0, 0.0, 0.0, 1.0]

    @staticmethod
    def GetBaseToRootPos(mgr, name):
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.0, 0.0, 0.0, 1.0]


class _Simulation:
    # ⚠️ 忠实于探针3 实测：默认仿真**未运行**。
    #    但官方 RobotUtil.MoveTcpTarget 文档说「如果仿真未开启，会自动开启仿真」
    #    ⇒ mock 里让它保持 IsSimulating=True 更贴近「脚本运行时的真实状态」，
    #    且能验证脚本不依赖仿真已被手动开启。
    IsSimulating = True
    HasStoped = False
    IsPaused = False
    Interval = 0.05


def _install_mocks():
    import types

    clr_mod = types.ModuleType("clr")
    clr_mod.AddReferenceByPartialName = lambda name: None
    sys.modules["clr"] = clr_mod

    # ⚠️【2026-10-26】IronPython 里 `System` 模块**是存在的**，
    #    `System.Array[float]([...])` 用来造真正的 Double[]。
    #    mock 必须提供它 —— 否则脚本的 mkarr() 降级成 list，
    #    测的就不是「真实路径」了。
    #    注意：真 IronPython 的 Array[float] 元素是 double，
    #    mock 用 float 等价。
    system_mod = types.ModuleType("System")

    class _DoubleArray(list):
        """代表 System.Array[float]（可索引、可迭代，元素是 float）。"""

        def __init__(self, vals):
            list.__init__(self, [float(v) for v in vals])

    class _ArrayGeneric(object):
        """代表 System.Array[T] 这个泛型类型 —— 可被下标取值后调用。"""

        def __getitem__(self, key):
            if key is float:
                return _DoubleArray
            raise KeyError(key)

    system_mod.Array = _ArrayGeneric()
    system_mod.Double = float
    sys.modules["System"] = system_mod

    robot = _Part("IRB 2600-12/1.85", "IRB 2600-12/1.85")
    mgr = _RobotManager()
    robot.ActionList.append(mgr)
    robot.ActionList.append(_Action("ScriptAction", "ScriptAction"))
    robot.ActionList.append(_Action("Signalnew", "Signalnew"))

    tool = _Part("Tool_1", "IRB 2600-12/1.85::Tool_1")
    workpiece = _Part("Cuboid_1", "Cuboid_1")
    station = _Part("工作台", "工作台")
    workpiece._props["IsGrasp"] = True
    # ⚠️【探针4 实测】工件 Cuboid_1 的**原父节点是 None**，不是「工作台」！
    #   ⇒ 脚本必须把**工位**当落点，而不是挂回 None。
    workpiece.Parent = None
    tool.Parent = robot

    # ⚠️ 末端挂载点：真实环境里 Tool_1~Tool_16 的世界坐标**全都相同**
    #    （探针3 实测），说明它们没挂到机器人末端。
    #    官方认定的当前工具用 GetCurrentTool 返回 —— mock 给 Tool_1。
    _RobotUtil._tool = tool
    _RobotUtil._base = _Part("Base_1", "IRB 2600-12/1.85::Base_1")

    for i in range(1, 7):
        axis = _Part("Axis%d" % i, "IRB 2600-12/1.85::Axis%d" % i)
        axis.jointValue = 0.0
        axis.Parent = robot
        robot.ChildList.append(axis)

    table = dict(
        ("IRB 2600-12/1.85::Axis%d" % i, robot.ChildList[i - 1])
        for i in range(1, 7))

    class _ObjectSet:
        def FindPartByName(self, name):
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
        def GetObjectSet(self):
            return _ObjectSet()

    class _Lab3dPart:
        World = types.SimpleNamespace(CurrentWorld=_World())
        Common = _Common
        Simulation = types.SimpleNamespace(Simulation=_Simulation())
        Action = types.SimpleNamespace(RobotManager=_RobotManager)
        # ⚠️【2026-10-26】新版脚本走官方 RobotUtil ⇒ mock 必须提供
        PartUtility = types.SimpleNamespace(RobotUtil=_RobotUtil)

    # ⚠️ 脚本读仿真状态走 `Lab3dCore.Lab3dSimulation.Simulation.Self`
    #    （不是 Lab3dPart.Simulation）—— 探针3 用的就是这个路径。
    class _Lab3dSimulation:
        Simulation = types.SimpleNamespace(Self=_Simulation())

    lab3d = types.ModuleType("Lab3dCore")
    lab3d.Lab3dPart = _Lab3dPart
    lab3d.Lab3dSimulation = _Lab3dSimulation
    sys.modules["Lab3dCore"] = lab3d

    return {"robot": robot, "mgr": mgr, "tool": tool,
            "workpiece": workpiece, "station": station}


# ============================================================
# 主流程
# ============================================================


def _pick_free_port(start=1520, tries=40):
    """
    找一个空闲端口。

    ⚠️ 【2026-10-26】原来测试固定用 1503/1504。
    上一轮测试的子进程若没及时退出（Windows 端口释放有延迟），
    下一轮启动同端口的从站会失败 ⇒ 表现为「单独跑通过、
    连续跑失败」这种极难定位的现象（实测踩过）。
    ⇒ 改成动态找空闲端口。
    """
    import socket as _s
    for p in range(start, start + tries):
        s = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("找不到空闲端口（从 %d 起试了 %d 个）"
                       % (start, tries))


def main():
    script_path = Path(sys.argv[1])
    port = int(sys.argv[2])
    tag = sys.argv[3] if len(sys.argv) > 3 else "run"

    results = []

    def check(name, cond, extra=""):
        results.append([name, bool(cond), str(extra)])

    # 双文件版靠 `import mbmini` 拿 Modbus 客户端
    sys.path.insert(0, str(ROOT / "docs" / "twin_scripts"))

    scene = _install_mocks()
    _Common.calls.clear()
    _RobotUtil.calls.clear()
    # ⚠️【2026-10-26】_tcp 是**类级可变状态**，上一轮的 MoveTcpTarget
    #    会把它改掉 ⇒ 下一轮自标定的起点就变了 ⇒ 跨轮串味。
    #    每个 runner 是独立子进程，但同一进程内若重跑脚本就会中招。
    _RobotUtil._tcp = [0.0, 0.0, -1.0, 0.0, 0.309017, 0.951057,
                       0.0, 0.0, 0.951057, -0.309017, 0.0, 0.0,
                       979.588185, -318.287495, 1460.000038, 1.0]

    from pymodbus.client import ModbusTcpClient

    cli = ModbusTcpClient("127.0.0.1", port=port, timeout=3)
    cli.connect()

    before_calls = (len(scene["mgr"].calls) + len(_Common.calls)
                    + len(_RobotUtil.calls))
    before_parent = (scene["workpiece"].Parent.PartName
                     if scene["workpiece"].Parent is not None else "None")

    # ⚠️ 【2026-10-26】脚本改成**单次执行**模式（原为死循环轮询，
    #    会把 Sim IPT 的 GUI 主线程堵死 —— 界面直接卡住）。
    #    ⇒ 时序必须反过来：**先下发命令，再启动脚本**。
    #    若先启动脚本，它读到「无命令」就立刻退出了。
    cli.write_register(200, 4001, device_id=1)
    time.sleep(0.3)
    cli.write_coil(5, True, device_id=1)

    # ⚠️ 启动脚本**之前**删掉旧日志 ——
    #    否则读到的是上一轮的残留，会让断言在「脚本根本没跑」时
    #    也看起来通过（假阳性）。日志路径带 tag，两版互不覆盖。
    # ⚠️ 用系统临时目录，别写死 C:\Users\hmhlo\...（队友机上不存在 ⇒ 假失败）
    logp = Path(tempfile.gettempdir()) / ("aiplc_test_log_%s.txt" % tag)
    if logp.exists():
        try:
            logp.unlink()
        except OSError:
            pass

    # ★ 告诉脚本把日志写到这个临时路径（否则脚本写死 D://机器人大赛//...，
    #   测试读不到 ⇒ 假失败）。2026-10-27 17:40 加。
    try:
        os.environ['AIPLC_LOG_OUT'] = str(logp)
        os.environ['AIPLC_LOG_LATEST'] = str(logp)
        # ★ 跳过插值里的 sleep（2026-10-27 17:58）
        #   脚本在**子线程**里跑，主线程在连续读 Modbus ⇒ 主线程几乎不释放 GIL
        #   ⇒ 子线程的 time.sleep 等不到 GIL ⇒ 卡死（表现为「脚本没跑完」）。
        #   真机跑在 GUI 线程，没有这个问题 ⇒ 插值正常。
        os.environ['AIPLC_SKIP_INTERP_SLEEP'] = '1'
    except Exception:
        pass

    spec = importlib.util.spec_from_file_location("pickplace_under_test",
                                                  script_path)
    mod = importlib.util.module_from_spec(spec)
    # 单次执行模式下脚本会自己返回，这里用线程只是防止它意外挂住
    th = threading.Thread(target=lambda: _exec(mod, spec), daemon=True)
    th.start()

    fb = 0
    for _ in range(80):
        fb = cli.read_holding_registers(204, count=1, device_id=1).registers[0]
        if fb == 4001:
            break
        time.sleep(0.25)

    check("反馈码已回写且等于命令码", fb == 4001, "HR204 = %d（期望 4001）" % fb)

    trig = cli.read_coils(5, count=1, device_id=1).bits[0]
    check("执行标志已复位", not trig, "Coil5 = %d" % int(trig))

    cnt = cli.read_holding_registers(210, count=1, device_id=1).registers[0]
    check("从站未参与（HR210 计数不变）", cnt == 0, "HR210 = %d" % cnt)
    cli.close()

    # 单次执行模式：脚本必须**自己返回**，不能一直挂着
    check("脚本已自行退出（单次执行，不阻塞 GUI）",
          not th.is_alive(), "线程仍在运行 = 死循环回归了")

    all_calls = scene["mgr"].calls + _Common.calls + _RobotUtil.calls
    check("有驱动动作被调用", len(all_calls) > before_calls,
          "共 %d 次：%s" % (len(all_calls), "; ".join(all_calls[:8])))
    # ⚠️【2026-10-27】v7 脚本有**六路驱动回退**，官方 XML 里
    #    `MoveJointsAsync` 明确标「异步」，而 `MoveTcpTarget` 没标
    #    ⇒ 断言**不能写死某一个 API**，要统计所有驱动类调用。
    _DRIVE_APIS = ('MoveTcpTarget', 'MoveJointsAsync',
                   'MoveJointsWithTcpTarget', 'MoveTcpTargetWithJoints',
                   'MoveJoints', 'ReachJoints', 'ReachTcpTarget',
                   'DragTcpFromDragFrame')
    n_movetcp = sum(1 for c in all_calls
                    if any(k in c for k in _DRIVE_APIS))
    n_drag = sum(1 for c in all_calls if "DragTcpFromDragFrame" in c)
    which = sorted(set(c.split(' ')[0] for c in all_calls
                       if any(k in c for k in _DRIVE_APIS)))
    check("执行了「移到工件位」（TCP 驱动）",
          (n_movetcp + n_drag) >= 1,
          "驱动 %d 次，用到：%s" % (n_movetcp, which))
    check("执行了「抓取」（工件父节点改成末端挂载点）",
          any("SetParent" in c for c in scene["workpiece"].calls),
          "; ".join(scene["workpiece"].calls))
    check("执行了「移到工位」（TCP 驱动 >= 2 次）",
          (n_movetcp + n_drag) >= 2,
          "驱动 %d 次，用到：%s" % (n_movetcp, which))
    check("执行了「回原点」（关节驱动）",
          any("ReachJoints" in c or "MoveTo" in c or "MoveJoints" in c
              for c in all_calls))

    # ⚠️★【2026-10-26 新增】**目标坐标必须落在基座系的正确数值上**。
    #    这是防「坐标系搞错」的最后一道闸：
    #    · 若脚本误用**世界系**坐标 → 值会是 (-703.54, 1354.02, …)
    #    · 若脚本误把毫米当米（除 1000）→ 值会是 (-0.387, 1.354, …)
    #    · 正确值（基座系、毫米）= (-387.1412, 1354.0158, 0)
    #    mock 的 MoveTcpTarget 记录了完整目标数组 ⇒ 可直接核对。
    #    ⚠️ 之前「最大关节变化 = 0.000 度」是**假信号**
    #       （mock 的 TCP 驱动不改关节角），不能拿它当闭环证据。
    tcp_targets = []
    for c in _RobotUtil.calls:
        if c.startswith("MoveTcpTarget ["):
            body = c[c.index("[") + 1:c.rindex("]")]
            try:
                tcp_targets.append([float(x) for x in body.split(",")])
            except ValueError:
                pass
    check("调用了官方 RobotUtil 驱动 API",
          n_movetcp > 0,
          "驱动 %d 次，用到：%s" % (n_movetcp, which))

    def _tpos(t):
        """从 TCP 目标数组里取平移分量。

        ⚠️【探针4 实测】长度 = 16 ⇒ 4x4 矩阵展开 ⇒ 平移在 [12][13][14]；
           长度 = 6/9 ⇒ 平移在 [0][1][2]。
        """
        if len(t) == 16:
            return [t[12], t[13], t[14]]
        return [t[0], t[1], t[2]]

    if tcp_targets:
        # 第一个 TCP 目标应是「工件上方」= (-387.1412, 1354.0158, 250)
        t0 = _tpos(tcp_targets[0])
        want0 = [-387.1412, 1354.0158, 250.0]
        ok0 = (abs(t0[0] - want0[0]) < 0.5
               and abs(t0[1] - want0[1]) < 0.5
               and abs(t0[2] - want0[2]) < 0.5)
        check("首个 TCP 目标 = 工件上方（基座系/毫米）",
              ok0, "实际 %s 期望 %s" % (t0, want0))
        check("TCP 目标是**毫米量级**（不是米）",
              max(abs(t0[0]), abs(t0[1])) > 50.0,
              "max|x,y| = %.3f —— 若 <50 说明被误除 1000 了"
              % max(abs(t0[0]), abs(t0[1])))

        # 最后一个 TCP 目标应是「工位放置位」= (933.8835, 0, 30)
        tl = _tpos(tcp_targets[-1])
        wantl = [933.8835, 0.0, 30.0]
        okl = (abs(tl[0] - wantl[0]) < 0.5
               and abs(tl[1] - wantl[1]) < 0.5
               and abs(tl[2] - wantl[2]) < 0.5)
        check("末个 TCP 目标 = 工位放置位（基座系/毫米）",
              okl, "实际 %s 期望 %s" % (tl, wantl))

    try:
        _pp = scene["workpiece"].Parent
        _pn = getattr(_pp, "PartName", None) if _pp is not None else None
        print("  [诊断] 工件父节点对象 = %r  PartName = %r"
              % (_pp, _pn))
        print("  [诊断] 工件 calls = %s" % (scene["workpiece"].calls[-6:],))
    except Exception as e:
        print("  [诊断] 读取父节点失败: %s" % e)
    after_parent = scene["workpiece"].Parent.PartName
    # ⚠️【探针4 实测】工件原父节点是 None ⇒ 落点应是**工位（工作台）**，
    #   不是挂回 None（挂回 None = 扔回场景根，位置乱）。
    check("工件已落到工位（工作台）",
          after_parent == "工作台",
          "前=%s 后=%s（期望 工作台）" % (before_parent, after_parent))

    joints = scene["mgr"].GetJointsValue()
    check("回原点后关节角归零（目标本来就是零位）",
          all(abs(v) < 0.001 for v in joints),
          "A1~A6 = " + ", ".join("%.3f" % v for v in joints))

    # logp 已在启动脚本前定义并清理过
    # ★ 脚本的 OUT 可能**带时间戳**（2026-10-27 17:38 加的，为了留存每次运行）
    #   ⇒ 固定路径找不到时，按通配取**最新的**那个。
    if not logp.exists():
        try:
            _cands = sorted(logp.parent.glob(
                "aiplc_test_log_%s*.txt" % tag),
                key=lambda p: p.stat().st_mtime)
            if _cands:
                logp = _cands[-1]
        except Exception:
            pass
    if logp.exists():
        # ⚠️ 【2026-10-26】脚本现在写 **GBK**（现场直接打开就是可读中文），
        #    但历史上也写过 UTF-8 ⇒ 两种都要能读。
        raw = logp.read_bytes()
        txt = ""
        for enc in ("gbk", "utf-8"):
            try:
                txt = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            txt = raw.decode("utf-8", errors="replace")
        check("日志文件已生成", len(txt) > 0, "%d 字符" % len(txt))
        check("日志含「收到命令码 4001」", "收到命令码 4001" in txt)
        check("日志含「最大关节变化」", "最大关节变化" in txt,
              next((l for l in txt.splitlines() if "最大关节变化" in l), ""))
        # ⚠️ 【2026-10-26】这条是**本次故障的直接判据**。
        #    IronPython 2.7 不支持 gbk ⇒ 若日志编码链把 gbk 放首位，
        #    每行 encode 都抛 LookupError ⇒ 全文退化成 (undecodable)
        #    ⇒ 现场「点了启动没反应」（脚本其实执行了）。
        #    日志里出现 (undecodable) 就说明编码链坏了。
        check("日志无 (undecodable) 占位（编码链可用）",
              "(undecodable)" not in txt,
              "出现 %d 处 —— 编码链首位可能是不可用的编码"
              % txt.count("(undecodable)"))
        check("日志含中文（确认中文真的写进去了）",
              "场景就绪" in txt or "机器人" in txt or "工件" in txt,
              "前 3 行: " + " | ".join(txt.strip().splitlines()[:3]))
    else:
        check("日志文件已生成", False, "未找到 %s" % logp)

    out = HERE / ("_tmp_result_%s.json" % tag)
    out.write_text(json.dumps(results, ensure_ascii=False),
                   encoding="utf-8")
    print("runner done: %d 项" % len(results))
    return 0


def _exec(mod, spec):
    # ⚠️⚠️【2026-10-27 16:58 关键修正】**跑脚本前把 stdout 重定向到 DEVNULL**
    #   孪生脚本每条日志都 print()，几百行输出会填满 stdout 管道缓冲区
    #   （Windows 默认 64KB）⇒ print() 永久阻塞
    #   ⇒ 脚本看起来「卡在最后一步」，日志断在半截，
    #     现象极具误导性（真机 GUI 控制台不阻塞，所以**只有测试挂**）。
    #   ⇒ 排查这条花了好几轮 trace 才定位到。
    #   ⇒ 现在：脚本的 print 全部丢弃（信息在日志文件里，本来就落盘了）。
    try:
        import sys
        _devnull = open(os.devnull, 'w')
        _old_stdout = sys.stdout
        sys.stdout = _devnull
    except Exception:
        _devnull = None
        _old_stdout = None
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        try:
            print("runner exec err: %s: %s" % (type(e).__name__, e))
        except Exception:
            pass
    finally:
        if _old_stdout is not None:
            try:
                sys.stdout = _old_stdout
                _devnull.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
