# -*- coding: utf-8 -*-
r"""
复位脚本：把工件放回工作台，清掉抓取标志

【为什么需要】
2026-10-27 21:34 用户反馈「物料的位置已经改变了」——
之前跑的搬运把工件挂到了末端（Tool_1）或放到了工位，
场景状态不再干净 ⇒ 后续演示的起点不对。

【做什么】
1. 工件 `Cuboid_1` 挂回 `工作台`
2. 清掉工件的 `IsGrasp` 标志
3. 机器人回原点（关节全 0）
4. 报告复位后的状态

【用法】
Sim IPT 里【文件】->【打开】-> 选本文件 ->【启动】

【输出】
`D:\机器人大赛\reset_state.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\reset_state.txt'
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
    rec('=== 场景状态复位 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    import System

    def mkarr(vals):
        return System.Array[float]([float(x) for x in vals])

    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()

    # ---------- 1. 工件复位 ----------
    wp = None
    station = None
    try:
        wp = oset.FindPartByName(WORKPIECE)
        station = oset.FindPartByName(STATION)
    except Exception as e:
        rec('查找失败: %s' % str(e)[:90])

    if wp is not None:
        rec('工件 %s' % WORKPIECE)
        rec('  复位前 Parent = %r'
            % (getattr(wp.Parent, 'PartName', None),))
        try:
            rec('  复位前 IsGrasp = %r' % (wp.GetProperty('IsGrasp'),))
        except Exception as e:
            rec('  读 IsGrasp 失败: %s' % str(e)[:70])

        # 清抓取标志
        for pn in ('IsGrasp', 'Grasp'):
            try:
                wp.SetProperty(pn, False)
                rec('  已清 %s = False' % pn)
                break
            except Exception:
                continue

        # 挂回工作台
        if station is not None:
            try:
                wp.SetParent(station)
                rec('  已挂回 %s' % STATION)
            except Exception as e:
                rec('  挂回失败: %s' % str(e)[:90])
        rec('  复位后 Parent = %r'
            % (getattr(wp.Parent, 'PartName', None),))
        try:
            rec('  复位后 IsGrasp = %r' % (wp.GetProperty('IsGrasp'),))
        except Exception:
            pass
    else:
        rec('!! 找不到工件 %s' % WORKPIECE)

    # ---------- 2. 机器人回原点 ----------
    robot = None
    try:
        robot = oset.FindPartByName(ROBOT)
    except Exception:
        pass
    if robot is not None:
        mgr = None
        try:
            for i in range(len(robot.ActionList)):
                a = robot.ActionList[i]
                if getattr(a, 'ActionType', '') == 'RobotManager':
                    mgr = a
        except Exception:
            pass
        if mgr is not None:
            try:
                cur = [float(x) for x in mgr.GetJointsValue()]
                rec('')
                rec('机器人 %s' % ROBOT)
                rec('  复位前关节角 = %s'
                    % ['%.3f' % v for v in cur])
                home = [0.0] * len(cur)
                RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
                # 用插值回原点（看得见过程）
                frames = []
                n = 12
                for i in range(1, n + 1):
                    t = float(i) / n
                    s = t * t * (3.0 - 2.0 * t)
                    frames.append([cur[k] + (home[k] - cur[k]) * s
                                   for k in range(len(cur))])
                for idx, fr in enumerate(frames):
                    Lab3dCore.Lab3dPart.PartUtility.RobotUtil.ReachJoints(
                        mgr, mkarr(fr), None)
                    time.sleep(0.055)
                rec('  复位后关节角 = %s'
                    % ['%.3f' % float(x)
                       for x in mgr.GetJointsValue()])
            except Exception as e:
                rec('  机器人复位失败: %s: %s'
                    % (type(e).__name__, str(e).split('\n')[0][:90]))
    else:
        rec('!! 找不到机器人 %s' % ROBOT)

    rec('')
    rec('=== DONE ===')


main()
