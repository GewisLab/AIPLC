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
        return [1.0, 0, 0, 0,
                0, 1.0, 0, 0,
                0, 0, 1.0, 0,
                0.1, 0.2, 0.3, 1.0]

    @staticmethod
    def DragTcpFromDragFrame(frame, mgr, name, rel):
        _Common.calls.append("DragTcpFromDragFrame %s" % name)
        mgr.calls.append("DragTcpFromDragFrame %s" % name)

    @staticmethod
    def CalFromDragFrame(frame, p1, p2, p3):
        return [0.0] * 6


class _Simulation:
    IsSimulating = True
    HasStoped = False


def _install_mocks():
    import types

    clr_mod = types.ModuleType("clr")
    clr_mod.AddReferenceByPartialName = lambda name: None
    sys.modules["clr"] = clr_mod

    robot = _Part("IRB 2600-12/1.85", "IRB 2600-12/1.85")
    mgr = _RobotManager()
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

    lab3d = types.ModuleType("Lab3dCore")
    lab3d.Lab3dPart = _Lab3dPart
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

    from pymodbus.client import ModbusTcpClient

    cli = ModbusTcpClient("127.0.0.1", port=port, timeout=3)
    cli.connect()

    before_calls = len(scene["mgr"].calls) + len(_Common.calls)
    before_parent = scene["workpiece"].Parent.PartName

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
    logp = Path(r"C:\Users\hmhlo\AppData\Local\Temp\aiplc_test_log_%s.txt"
                % tag)
    if logp.exists():
        try:
            logp.unlink()
        except OSError:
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

    all_calls = scene["mgr"].calls + _Common.calls
    check("有驱动动作被调用", len(all_calls) > before_calls,
          "共 %d 次：%s" % (len(all_calls), "; ".join(all_calls[:8])))
    check("执行了「移到工件位」",
          any("DragTcpFromDragFrame" in c for c in all_calls))
    check("执行了「抓取」（工件父节点改成 Tool_1）",
          any("SetParent" in c for c in scene["workpiece"].calls),
          "; ".join(scene["workpiece"].calls))
    check("执行了「移到工位」",
          sum(1 for c in all_calls if "DragTcpFromDragFrame" in c) >= 2,
          "笛卡尔驱动 %d 次"
          % sum(1 for c in all_calls if "DragTcpFromDragFrame" in c))
    check("执行了「回原点」（关节驱动）",
          any("ReachJoints" in c or "MoveTo" in c for c in all_calls))

    after_parent = scene["workpiece"].Parent.PartName
    check("工件父节点已复原（放下成功）", after_parent == before_parent,
          "前=%s 后=%s" % (before_parent, after_parent))

    joints = scene["mgr"].GetJointsValue()
    check("回原点后关节角归零（目标本来就是零位）",
          all(abs(v) < 0.001 for v in joints),
          "A1~A6 = " + ", ".join("%.3f" % v for v in joints))

    # logp 已在启动脚本前定义并清理过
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
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        print("runner exec err: %s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    sys.exit(main())
