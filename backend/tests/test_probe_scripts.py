# -*- coding: utf-8 -*-
"""
探针脚本的**本地自测** —— 在送进 Sim IPT 之前先跑一遍。

【为什么需要】
2026-10-27 出了一次事故：`probe_api.py`（657 行）重写时**漏写了
`def main()`**，只在末尾留了 `main()` 调用
⇒ 运行时 `NameError: name 'main' is not defined`
⇒ 657 行探针**一行信息都没产出**，用户在 GUI 里白等一趟。

这类错误**在本地 3 秒就能查出来**，为什么要留到 GUI？
⇒ 本测试用 mock 替换 clr / Lab3dCore / System，
   把探针当普通模块跑一遍，检查：
     1. 能不能跑完不抛异常
     2. **输出文件有没有真的生成**（探针的价值全在这）
     3. 输出里有没有关键段落（Q1/Q4/Q7）
     4. 每一段是否都被独立保护（一段崩了其它段照样跑）

【怎么跑】
    .venv/Scripts/python.exe backend/tests/test_probe_scripts.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parents[2]
TWIN = ROOT / "docs" / "twin_scripts"

# ★ 探针脚本放在 `probes/` 子目录（explore/probes 分支）或主目录都兼容
def _resolve(name):
    for d in (TWIN, TWIN / "probes"):
        p = d / name
        if p.exists():
            return p
    return None


PROBES = [q for q in (
    (_resolve(n), k) for n, k in (
        ("probe_api.py", "probe_api"),
        ("probe_coordinates.py", "probe_coordinates"),
    )) if q[0] is not None]

# 探针的真实输出路径（Sim IPT 里就是这个路径）
REAL_OUT = {
    "probe_api": Path(r"D:\机器人大赛\probe_api.txt"),
    "probe_coordinates": Path(r"D:\机器人大赛\probe_coord.txt"),
}


# ============================================================
# mock：Sim IPT 的 .NET 侧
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


class _Part:
    def __init__(self, part_name, full_name):
        self.PartName = part_name
        self.FullName = full_name
        self.ActionList = []
        self.ChildList = []
        self.Parent = None
        self._props = {"JointValue": 0.0}

    def GetProperty(self, name):
        return self._props.get(name)

    def SetParent(self, p):
        self.Parent = p

    def GetPositionInWorld(self):
        # 16 元矩阵，平移在 [12][13][14]（毫米）
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0,
                678.5034, -266.5836, 1460.0, 1.0]

    def GetChildCount(self):
        return len(self.ChildList)

    def GetChild(self, i):
        return self.ChildList[i]

    def GetAllChilds(self, lst):
        # 真实 API 要 System.Collections.Generic.List[Part]
        raise TypeError("expected List[Part], got list")

    def __repr__(self):
        return "<Part %s>" % self.PartName


class _RobotManager:
    def __init__(self):
        self.ActionType = "RobotManager"
        self.ActionName = "RobotManager_0"
        self.ToolFrameList = []
        self.BaseFrameList = []
        self._joints = [_Joint("Axis%d" % i, 0.0) for i in range(1, 7)]

    def GetAllJoints(self):
        return self._joints

    def GetJointsValue(self):
        return [j.jointValue for j in self._joints]

    def GetConfig(self):
        return 0


class _Common:
    @staticmethod
    def GetCurrentToolRelFrame(mgr):
        return mgr.ToolFrameList[0] if mgr.ToolFrameList else None

    @staticmethod
    def GetTcpDragFrame(mgr, name, rel):
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0,
                994.9036, -266.5836, 1460.0, 1.0]

    @staticmethod
    def DragTcpFromDragFrame(frame, mgr, name, rel):
        pass

    @staticmethod
    def CalFromDragFrame(frame, p1, p2, p3):
        return [0.0] * 6


class _RobotUtil:
    @staticmethod
    def GetTcpTargetFromJointsValue(mgr, joints, ex):
        return [994.9036, -266.5836, 1460.0, 0.0, 0.0, 0.0]

    @staticmethod
    def GetJointsValueFromTcpTarget(mgr, tcp, ex):
        base = [994.9036, -266.5836, 1460.0, 0.0, 0.0, 0.0]
        d = [float(tcp[i]) - base[i] for i in range(3)]
        return [d[0] * 0.05, d[1] * 0.05, d[2] * 0.05, 0.0, 0.0, 0.0]

    @staticmethod
    def GetCurrentBase(mgr):
        return mgr.BaseFrameList[0] if mgr.BaseFrameList else None

    @staticmethod
    def GetCurrentTool(mgr):
        return mgr.ToolFrameList[0] if mgr.ToolFrameList else None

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
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]

    @staticmethod
    def GetBaseToRootPos(mgr, name):
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]

    @staticmethod
    def GetJointTarget(mgr, joints, ex):
        return object()

    @staticmethod
    def GetTcpTarget(mgr, tcp, ex):
        return object()


class _Simulation:
    IsSimulating = False
    HasStoped = True
    IsPaused = False
    Interval = 0.05


def _install_mocks():
    clr_mod = types.ModuleType("clr")
    clr_mod.AddReferenceByPartialName = lambda name: None
    sys.modules["clr"] = clr_mod

    system_mod = types.ModuleType("System")

    class _DoubleArray(list):
        def __init__(self, vals):
            list.__init__(self, [float(v) for v in vals])

    class _ArrayGeneric(object):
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

    base = _Part("Base_1", "IRB 2600-12/1.85::Base_1")
    tool = _Part("Tool_1", "IRB 2600-12/1.85::Tool_1")
    mgr.ToolFrameList = [base, tool]
    mgr.BaseFrameList = [base]

    workpiece = _Part("Cuboid_1", "Cuboid_1")
    workpiece._props["IsGrasp"] = True
    station = _Part("工作台", "工作台")
    workpiece.Parent = station

    for i in range(1, 7):
        axis = _Part("Axis%d" % i, "IRB 2600-12/1.85::Axis%d" % i)
        axis.jointValue = 0.0
        axis.Parent = robot
        robot.ChildList.append(axis)

    table = {
        "IRB 2600-12/1.85": robot,
        "Cuboid_1": workpiece,
        "工作台": station,
        "Base_1": base,
        "Tool_1": tool,
    }
    for i in range(1, 7):
        table["IRB 2600-12/1.85::Axis%d" % i] = robot.ChildList[i - 1]

    class _ObjectSet:
        def FindPartByName(self, name):
            return table.get(name)

    class _World:
        def GetObjectSet(self):
            return _ObjectSet()

    class _Lab3dPart:
        World = types.SimpleNamespace(CurrentWorld=_World())
        Common = _Common
        Action = types.SimpleNamespace(RobotManager=_RobotManager)
        PartUtility = types.SimpleNamespace(RobotUtil=_RobotUtil)

    class _Lab3dSimulation:
        Simulation = types.SimpleNamespace(Self=_Simulation())

    lab3d = types.ModuleType("Lab3dCore")
    lab3d.Lab3dPart = _Lab3dPart
    lab3d.Lab3dSimulation = _Lab3dSimulation
    sys.modules["Lab3dCore"] = lab3d


# ============================================================
# 测试
# ============================================================


def run_probe(script: Path, tag: str) -> List:
    """跑一个探针，返回 [(名称, 是否通过, 说明)]。"""
    results: List = []

    def check(name, cond, extra=""):
        results.append((name, bool(cond), str(extra)))

    out_path = REAL_OUT.get(tag)
    backup = None
    if out_path is not None and out_path.exists():
        # ⚠️ 别把真结果覆盖了 —— 备份后还原
        backup = out_path.read_bytes()
        try:
            out_path.unlink()
        except OSError:
            backup = None

    _install_mocks()
    err = None
    try:
        spec = importlib.util.spec_from_file_location("probe_under_test_%s" % tag,
                                                      script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        err = "%s: %s" % (type(e).__name__, str(e)[:200])

    check("模块能加载并执行完（无未捕获异常）", err is None, err or "")

    if out_path is not None:
        exists = out_path.exists()
        check("输出文件已生成", exists, str(out_path))
        if exists:
            raw = out_path.read_bytes()
            txt = raw.decode("utf-8", errors="replace")
            check("输出非空（>200 字节）", len(raw) > 200,
                  "%d 字节" % len(raw))
            check("输出含 'PROBE' 或 '===' 标记", "===" in txt)
            check("输出无 (encode-fail) 占位",
                  "(encode-fail)" not in txt,
                  "出现 %d 处" % txt.count("(encode-fail)"))
            check("输出无未捕获异常痕迹",
                  "NameError" not in txt and "Traceback" not in txt,
                  "含异常名 = 脚本内部有未捕获问题")
            if tag == "probe_api":
                for seg in ("[Q1]", "[Q4]", "[Q7]", "=== DONE"):
                    check("含段落 %s" % seg, seg in txt,
                          "缺失 —— 该段可能被跳过或崩了")
                check("Q1 段有结论（rj 存在与否）",
                      "rj" in txt and "全局对象" in txt,
                      "Q1 段没输出结论")
            if tag == "probe_coordinates":
                for seg in ("[1]", "[5]", "=== DONE"):
                    check("含段落 %s" % seg, seg in txt,
                          "缺失 —— 该段可能被跳过或崩了")

            # ⚠️【2026-10-27】**输出必须是可读的中文**，不是 \\uXXXX 转义。
            #   原来探针把所有非 ASCII 转成 \\uXXXX ⇒ 现场根本没法读
            #   （「工作台」变成 ??? 或 \u5de5\u4f5c\u53f0）。
            #   ⇒ 断言文件里能直接看到中文。
            #   注意：探针3 的**标签**是英文（设计如此），
            #   但它打印的**对象名**（工作台 / 工件）必须是可读中文。
            if tag == "probe_api":
                check("输出含可直接阅读的中文（非 \\u 转义）",
                      "全局对象" in txt, "中文被转义了 —— 现场读不了")
            else:
                check("输出含可直接阅读的中文对象名（工作台/工件）",
                      "工作台" in txt or "工件" in txt,
                      "中文对象名不可读 —— 现场分不清谁是谁")
            check("输出无 \\uXXXX 转义序列",
                  "\\u5" not in txt and "\\u4" not in txt,
                  "出现 %d 处转义"
                  % (txt.count("\\u5") + txt.count("\\u4")))
            check("对象名不是问号（ASCII 降级导致）",
                  "工作台" not in txt or "???" not in txt,
                  "出现 '???' —— 名字被 ASCII 降级了")

    # 还原真结果
    if backup is not None and out_path is not None:
        try:
            out_path.write_bytes(backup)
        except OSError:
            pass

    return results


def main() -> int:
    print("=" * 70)
    print("探针脚本本地自测（mock Sim IPT）")
    print("=" * 70)

    total = passed = 0
    for script, tag in PROBES:
        if not script.exists():
            print("  [SKIP] %s 不存在" % script.name)
            continue
        print("\n[%s]" % script.name)
        try:
            res = run_probe(script, tag)
        except Exception as e:  # noqa: BLE001
            print("  !! 测试自身崩溃: %s: %s" % (type(e).__name__, e))
            total += 1
            continue
        for name, ok, extra in res:
            total += 1
            if ok:
                passed += 1
            print("  [%s] %s%s"
                  % ("PASS" if ok else "FAIL", name,
                     ("  -> " + extra) if (extra and not ok) else ""))

    print("\n" + "=" * 70)
    print("结果：%d/%d 通过" % (passed, total))
    print("=" * 70)

    # ⚠️⚠️【2026-10-29 修假通过】
    # 探针脚本在 2026-10-25 被移到 `explore/probes` 分支（主分支只留成品），
    # 于是 `PROBES` 变成空列表 ⇒ 循环一次都没跑 ⇒ `total = 0` ⇒
    # `passed < total` 为 False（0 < 0 不成立）⇒ **打印「✅ 可跑通」并返回 0**。
    #
    # 这是典型的假守护：**一个断言都没执行，却宣告成功**。
    # 危害：以后有人真把探针加回来、但探针本身是坏的，会误以为「本地已验过」。
    # ⇒ 有探针却没跑满要报错；**一个探针都没找到时，明确说「未检查」，且不宣称通过**。
    if total == 0:
        print("⚠️ 未找到任何探针脚本（probe_api.py / probe_coordinates.py）。")
        print("   探针已移到 explore/probes 分支 —— 本测试这次**什么都没有验证**。")
        print("   如需回归探针，请先 git checkout explore/probes -- docs/twin_scripts/probes/")
        # 返回非 0：让 CI/pytest 知道「这条守护实际没生效」，而不是假装绿。
        return 2

    if passed < total:
        print("⚠️ 有探针在本地就跑不通 —— 别送进 GUI，先修这里。")
        return 1
    print("✅ 探针本地可跑通，可以送进 Sim IPT")
    return 0


if __name__ == "__main__":
    sys.exit(main())
