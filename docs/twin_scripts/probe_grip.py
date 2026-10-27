# -*- coding: utf-8 -*-
r"""
探针 16：摸清**夹爪与抓取**的真实结构 + **轨迹优化**的可行性

【为什么做这个】
2026-10-27 21:14 用户要求：
  ① 优化运动轨迹
  ② 机器人要能**只抓取物料**（不只是搬运）

【当前实现的两个不足】
① 轨迹：`reach_joints_interp` 是**关节空间同步线性插值**
   —— 所有关节按同比例走（A1 转 109° 与 A3 转 11° 同样帧数），
      路径难看、速度不合理（快的关节等慢的关节）。
② 抓取：`grab()` 只是 `wp.SetParent(mount)`，
   —— **没有夹爪开合、没有 IsGrasp 状态置位、没有检测**。

【本探针要查清】
A. 场景里的**夹爪**是什么结构（平口夹爪 / 弧口夹爪）
   - ActionList 有哪些 Action？ActionType 是什么？
   - 有没有可调的属性（开合度 / 抓取标志）
B. `IsGrasp` 属性怎么读写（`setmodelisgrasp` / `getmodelisgrasp`）
C. 工件上有哪些 Action（能不能直接调它的 grasp 动作）
D. **传感器**：`ContactSensor` / `SensorCuboid_Conveyor` 怎么读
E. 轨迹优化所需：
   - `RobotManager` 有没有速度/加速度参数（`calRobotTime` / `reduceJointsVel` / `getRobotJointInterp`）
   - `Common.SetJointValueBy16` 能不能一次写多个关节
   - `RobotUtil.GetJointsValueFromTcpTarget` 能否做笛卡尔插值（每帧反解 IK）

【输出】
`D:\机器人大赛\probe_grip.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_grip.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'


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
    rec('=== probe16: 夹爪 / 抓取 / 传感器 / 轨迹优化能力 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore

    Common = Lab3dCore.Lab3dPart.Common
    RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil

    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()

    # ================= A. 夹爪结构 =================
    rec('=' * 68)
    rec('[A] 场景里的夹爪（平口夹爪 / 弧口夹爪）')
    rec('=' * 68)
    for name in ('平口夹爪', '弧口夹爪'):
        p = None
        try:
            p = oset.FindPartByName(name)
        except Exception as e:
            rec('  查找 %s 异常: %s' % (name, str(e)[:60]))
        if p is None:
            rec('  %s：FindPartByName 返回 None' % name)
            continue
        rec('')
        rec('  ★ %s（PartName=%r）' % (name, getattr(p, 'PartName', '?')))
        try:
            als = p.ActionList
            rec('    ActionList 数量 = %d' % len(als))
            for i in range(len(als)):
                a = als[i]
                an = getattr(a, 'ActionName', '?')
                at = getattr(a, 'ActionType', '?')
                rec('    action[%d] %-24s type=%s' % (i, an, at))
                # 列出可读属性
                props = []
                for pn in ('IsGrasp', 'Grasp', 'Open', 'Close', 'Grip',
                           'Width', 'Claw', 'Value', 'Enable', 'State'):
                    try:
                        v = a.GetProperty(pn)
                        if v is not None:
                            props.append('%s=%r' % (pn, v))
                    except Exception:
                        pass
                if props:
                    rec('        属性: %s' % ', '.join(props))
        except Exception as e:
            rec('    ActionList 读取异常: %s' % str(e)[:90])

    # ================= B. 工件与 IsGrasp =================
    rec('')
    rec('=' * 68)
    rec('[B] 工件 Cuboid_1 的 Action 与 IsGrasp')
    rec('=' * 68)
    wp = None
    try:
        wp = oset.FindPartByName('Cuboid_1')
    except Exception:
        pass
    if wp is None:
        rec('  找不到工件 Cuboid_1')
    else:
        rec('  工件 = %r  Parent=%r'
            % (getattr(wp, 'PartName', '?'),
               getattr(wp.Parent, 'PartName', None)))
        for pn in ('IsGrasp', 'Grasp'):
            try:
                rec('  GetProperty(%s) = %r' % (pn, wp.GetProperty(pn)))
            except Exception as e:
                rec('  GetProperty(%s) err: %s' % (pn, str(e)[:70]))
        try:
            als = wp.ActionList
            rec('  工件 ActionList 数量 = %d' % len(als))
            for i in range(len(als)):
                a = als[i]
                rec('    action[%d] %-24s type=%s'
                    % (i, getattr(a, 'ActionName', '?'),
                       getattr(a, 'ActionType', '?')))
        except Exception as e:
            rec('  工件 ActionList err: %s' % str(e)[:90])

    # ================= C. 场景里所有 part 的类型汇总 =================
    rec('')
    rec('=' * 68)
    rec('[C] 场景 part 清单（找传感器 / 传送带）')
    rec('=' * 68)
    try:
        # 遍历 part 集合
        names = []
        try:
            cnt = oset.Count
            rec('  ObjectSet.Count = %s' % cnt)
        except Exception:
            pass
        for nm in ('工作台', 'Conveyor_1', 'Conveyor_2', 'Sensor',
                   'SensorCuboid_Conveyor', 'SensorCuboid_Conveyor_0'):
            try:
                p = oset.FindPartByName(nm)
            except Exception:
                p = None
            if p is None:
                rec('  %-26s 未找到' % nm)
                continue
            rec('  %-26s 找到，Parent=%r'
                % (nm, getattr(p.Parent, 'PartName', None)))
            try:
                als = p.ActionList
                for i in range(len(als)):
                    a = als[i]
                    rec('      action %-20s type=%s'
                        % (getattr(a, 'ActionName', '?'),
                           getattr(a, 'ActionType', '?')))
                    # 传感器读值
                    for mn in ('IsHit', 'Hit', 'Value', 'Result',
                               'IsTriggered', 'Signal'):
                        try:
                            v = a.GetProperty(mn)
                            if v is not None:
                                rec('           %s = %r' % (mn, v))
                        except Exception:
                            pass
            except Exception as e:
                rec('      ActionList err: %s' % str(e)[:70])
    except Exception as e:
        rec('  part 清单异常: %s' % str(e)[:90])

    # ================= D. 轨迹优化所需能力 =================
    rec('')
    rec('=' * 68)
    rec('[D] 轨迹优化能力探测')
    rec('=' * 68)
    robot = None
    try:
        robot = oset.FindPartByName(ROBOT)
    except Exception:
        pass
    mgr = None
    if robot is not None:
        try:
            for i in range(len(robot.ActionList)):
                a = robot.ActionList[i]
                if getattr(a, 'ActionType', '') == 'RobotManager':
                    mgr = a
        except Exception:
            pass
    if mgr is None:
        rec('  找不到 RobotManager')
    else:
        rec('  RobotManager = %r' % getattr(mgr, 'ActionName', '?'))
        # 速度/加速度相关属性
        for pn in ('calRobotTime', 'reduceJointsVel', 'getRobotJointInterp',
                   'Speed', 'Vel', 'Acc', 'JointVel', 'MaxVel',
                   'jointVelPercent', 'toolVelocity'):
            try:
                v = getattr(mgr, pn)
                rec('    mgr.%-22s = %r' % (pn, v if not callable(v) else '<callable>'))
            except Exception:
                pass
        # 方法
        for mn in ('calRobotTime', 'reduceJointsVel', 'getRobotJointInterp',
                   'GetAllJoints', 'get_Joint', 'getJoint'):
            try:
                m = getattr(mgr, mn)
                rec('    mgr.%-22s 方法存在' % mn)
            except Exception:
                pass

    # Common 里的批量写 / 速度设置
    rec('')
    rec('  -- Common 的相关静态方法 --')
    for mn in ('SetJointValueBy16', 'GetFormerJoint', 'AddASendSignal',
               'AddARecieveSignal', 'Event_SetSignalValue',
               'GetSignalValue', 'IsSensorSignal'):
        try:
            getattr(Common, mn)
            rec('    Common.%-22s 存在' % mn)
        except Exception:
            pass

    # RobotUtil 的 IK 能力（做笛卡尔插值要靠它）
    rec('')
    rec('  -- RobotUtil 的 IK 能力 --')
    for mn in ('GetJointsValueFromTcpTarget', 'GetTcpTargetFromJointsValue',
               'GetClosestPTarget', 'GetJointTarget', 'GetTcpTarget'):
        try:
            getattr(RobotUtil, mn)
            rec('    RobotUtil.%-30s 存在' % mn)
        except Exception:
            pass

    # ================= E. 实测：笛卡尔插值可行性 =================
    rec('')
    rec('=' * 68)
    rec('[E] 实测：笛卡尔直线插值是否可行（每帧反解 IK）')
    rec('=' * 68)
    if mgr is not None:
        try:
            cur = [float(x) for x in mgr.GetJointsValue()]
            rec('  当前关节角 = %s' % cur)
            cur_tcp = RobotUtil.GetTcpTargetFromJointsValue(mgr, cur, None)
            rec('  当前 TCP(16) = %s'
                % ['%.2f' % float(x) for x in cur_tcp])
            # 目标：Z 抬高 100mm
            tgt = list(cur_tcp)
            tgt[14] = float(tgt[14]) + 100.0
            rec('  目标 TCP: Z+100mm')
            # 中间取 3 个点试反解
            for frac in (0.33, 0.66, 1.0):
                mid = list(cur_tcp)
                mid[14] = float(cur_tcp[14]) + 100.0 * frac
                try:
                    j = RobotUtil.GetJointsValueFromTcpTarget(mgr, mid, None)
                    rec('    frac=%.2f → 关节 %s'
                        % (frac, ['%.2f' % float(x) for x in j]))
                except Exception as e:
                    rec('    frac=%.2f IK 失败: %s' % (frac, str(e)[:90]))
        except Exception as e:
            rec('  实测异常: %s: %s' % (type(e).__name__, str(e)[:150]))

    rec('')
    rec('=== DONE ===')


main()
