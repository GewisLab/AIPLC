# -*- coding: utf-8 -*-
r"""
探针 22：**用多种方式**读工件位置（含几何原点、包围盒、相对位置）

【为什么换思路】
探针21 已确定：
  · Base_1 世界平移 = (0,0,0) ⇒ **基座系原点 = 世界系原点**（无需换算！）
  · 工作台 世界平移 = (617.483, 0, 0) ⇒ 工位在基座系 (617.5, 0, 0)
  · 机器人 世界平移 = (-316.400, 0, 0)
  · Conveyor_1 = (-470.7, +1301.2, 0)   Conveyor_2 = (-484.1, -1320.4, 0)
  · 工件 Cuboid_1 的 Position 读出 [65824.8, -67051.4, 427.7] ⇒ **数值荒谬**，
    说明这个 Position 是**相对某个深层父节点的累积量**，不是世界坐标
    （探针18 读到 50198.94，探针21 读到 65824.78 ⇒ 两次还不一样 ⇒ 确实不可信）

⇒ 结论：**`GetProperty('Position')` 对工件不可靠**，得换读法。

【探针17 场景树（已知）】
    工作台
      Table
      Conveyor_1 → ConveyorShape / Start / End / SensorCuboid_Conveyor
      Conveyor_2 → ConveyorShape / Start / End / SensorCuboid_Conveyor_0
      Cuboid_1   ← **工件是「工作台」的子节点**
        Cuboid_1  ← 同名的几何体子节点
        Sensor    ← ContactSensor（也在工件下面）
          Cylinder
  ⇒ 工件在**工作台上**，基座系 X ≈ 617（工作台位置）

【本探针做什么（纯读取）】
A. 读工件**几何体子节点**（`Cuboid_1` 的子 `Cuboid_1`）的 Position
B. 读 `Start` / `End`（传送带端点）位置 ⇒ 工件来源
C. 试 `GetRelativePosition` 的各种参数组合
D. ★ **IK 可达性验证**：对工作台位置 (617.5, 0) 及周边做可达性+姿态检查
   ⇒ 找出「工具朝下且误差 0」的**精确抓取 X**
E. 读 Sensor（工件子节点）的其它属性（如 IsGrasp、ContactSensor 的触发状态）
F. 汇总成结论：PICK_XYZ / PLACE_XYZ 该填什么

【输出】
`D:\机器人大赛\probe_part_pos3.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_part_pos3.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
WORKPIECE = 'Cuboid_1'
STATION = '工作台'


def rec(msg):
    R.append(str(msg))


def _write():
    try:
        f = open(OUT, 'wb')
        for line in R:
            try:
                b = str(line).encode('utf-8')
            except Exception:
                b = b'(encode-fail)'
            if not b.endswith(b'\n'):
                b = b + b'\n'
            f.write(b)
        f.close()
    except Exception:
        pass


def main():
    try:
        _body()
    except Exception as e:
        rec('')
        rec('!! ABORTED: %s: %s' % (type(e).__name__, str(e)[:250]))
    finally:
        _write()


def _body():
    rec('=== probe22: 多方式读工件位置 + IK 可达性定抓取点 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    import System
    from Lab3dCore.Lab3dPart.PartUtility import RobotUtil

    def mkarr(vals):
        return System.Array[float]([float(x) for x in vals])

    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()
    robot = oset.FindPartByName(ROBOT)
    mgr = None
    for i in range(len(robot.ActionList)):
        a = robot.ActionList[i]
        if getattr(a, 'ActionType', '') == 'RobotManager':
            mgr = a

    j0 = [float(x) for x in mgr.GetJointsValue()]
    tcp0 = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j0), None))
    POSE = [float(x) for x in tcp0]
    rec('TCP 原位（基座系）= [%.2f, %.2f, %.2f]'
        % (tcp0[12], tcp0[13], tcp0[14]))
    rec('★ 已确认：基座系原点 = 世界系原点（Base_1 世界平移 = 0,0,0）')
    rec('')

    def pos_of(p):
        try:
            v = p.GetProperty('Position')
            if v is None:
                return None
            w = [float(x) for x in v]
            return w if len(w) >= 16 else None
        except Exception:
            return None

    # ================= A. 工件的子节点位置 =================
    rec('=' * 72)
    rec('[A] 工件的子节点（几何原点可能是真的）')
    rec('=' * 72)
    wp = None
    try:
        wp = oset.FindPartByName(WORKPIECE)
    except Exception:
        pass
    if wp is None:
        rec('  找不到工件')
    else:
        rec('  工件 Parent = %r' % (getattr(wp.Parent, 'PartName', None),))
        try:
            for i in range(len(wp.ChildList)):
                ch = wp.ChildList[i]
                cn = getattr(ch, 'PartName', '?')
                w = pos_of(ch)
                ws = ('[%11.3f, %11.3f, %8.3f]' % (w[12], w[13], w[14])) \
                    if w else '(读不到)'
                rec('    子节点 %-16s 世界平移 = %s' % (cn, ws))
        except Exception as e:
            rec('  遍历子节点失败: %s' % str(e)[:70])

    # ================= B. 传送带端点 =================
    rec('')
    rec('=' * 72)
    rec('[B] 传送带端点（工件从哪来）')
    rec('=' * 72)
    for cn in ('Conveyor_1', 'Conveyor_2'):
        try:
            p = oset.FindPartByName(cn)
        except Exception:
            p = None
        if p is None:
            continue
        rec('  --- %s ---' % cn)
        try:
            for i in range(len(p.ChildList)):
                ch = p.ChildList[i]
                nm = getattr(ch, 'PartName', '?')
                w = pos_of(ch)
                ws = ('[%11.3f, %11.3f, %8.3f]' % (w[12], w[13], w[14])) \
                    if w else '(读不到)'
                rec('    %-26s %s' % (nm, ws))
        except Exception as e:
            rec('    遍历失败: %s' % str(e)[:70])

    # ================= C. GetRelativePosition 各种参数 =================
    rec('')
    rec('=' * 72)
    rec('[C] GetRelativePosition 的各种调用方式')
    rec('=' * 72)
    if wp is not None:
        try:
            rp = wp.GetRelativePosition
            rec('  __doc__ = %r' % (str(getattr(rp, '__doc__', ''))[:220],))
        except Exception as e:
            rec('  取不到方法: %s' % str(e)[:60])
        for args in ((), (wp,), (None,), (wp, wp), (wp, None)):
            try:
                v = wp.GetRelativePosition(*args)
                vv = [float(x) for x in v] if v is not None else None
                rec('  GetRelativePosition%r → %s'
                    % (len(args),
                       ('[%11.3f, %11.3f, %8.3f]' % (vv[12], vv[13], vv[14]))
                       if vv and len(vv) >= 16 else str(vv)[:60]))
            except Exception as e:
                rec('  GetRelativePosition%r err: %s'
                    % (len(args), str(e).split('\n')[0][:70]))

    # ================= D. IK 可达性：精确定位抓取 X =================
    rec('')
    rec('=' * 72)
    rec('[D] ★★ IK 可达性 + 工具朝下 ⇒ 精确抓取点（Y=0 细扫）')
    rec('=' * 72)

    def check(x, y, z):
        t = list(POSE)
        t[12], t[13], t[14] = x, y, z
        try:
            j = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(t), None)
            j = [float(v) for v in j]
        except Exception:
            return None
        try:
            back = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j), None))
        except Exception:
            return None
        err = max(abs(back[12] - x), abs(back[13] - y), abs(back[14] - z))
        return (j, err, abs(j[4]) + abs(j[5]))

    # 工作台位置附近细扫
    rec('')
    rec('  工作台 X=617.5 附近（Z=1430 抓取高度）：')
    rec('     X       误差mm   腕角°   关节角')
    for x in range(500, 801, 20):
        r = check(float(x), 0.0, 1430.0)
        if r is None:
            rec('  %5d   IK 不可解' % x)
        else:
            j, e, w = r
            rec('  %5d   %7.3f  %6.1f   %s'
                % (x, e, w, ['%.1f' % v for v in j]))

    # ================= E. 传感器状态 =================
    rec('')
    rec('=' * 72)
    rec('[E] 工件 / 传感器的属性')
    rec('=' * 72)
    for nm in (WORKPIECE, 'Sensor', 'SensorCuboid_Conveyor',
               'SensorCuboid_Conveyor_0'):
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is None:
            rec('  %-26s 找不到' % nm)
            continue
        rec('  --- %s ---' % nm)
        for pn in ('IsGrasp', 'Grasp', 'Position', 'IsHit', 'Hit',
                   'Value', 'Result', 'Enabled', 'Name', 'Id'):
            try:
                v = p.GetProperty(pn)
                if v is not None:
                    if pn == 'Position':
                        w = [float(x) for x in v]
                        if len(w) >= 16:
                            rec('      %-10s 平移 = [%11.3f, %11.3f, %8.3f]'
                                % (pn, w[12], w[13], w[14]))
                            continue
                    rec('      %-10s = %r' % (pn, v))
            except Exception:
                pass

    # ================= F. 结论 =================
    rec('')
    rec('=' * 72)
    rec('[F] ★ 结论候选')
    rec('=' * 72)
    rec('  已知：')
    rec('    · 工作台（基座系）= (617.483, 0, 0)  ← 工件是它的子节点')
    rec('    · 机器人（基座系）= (-316.400, 0, 0)')
    rec('    · TCP 原位 = (1030, 0, 1460)')
    rec('    · 工具朝下 ⇒ TCP 必须在 Y=0 平面')
    rec('    · 工位 PLACE_XYZ = (933.884, 0) 已被 IK 验证（误差 0.000，腕角 1.8°）')
    rec('')
    rec('  ⇒ 若工件确实在工作台上，则 PICK_XYZ 的 X 应在 617 附近。')
    rec('    上面的 IK 扫描表给出了「误差 0 且腕角小」的 X 区间。')

    rec('')
    rec('=== DONE ===')


main()
