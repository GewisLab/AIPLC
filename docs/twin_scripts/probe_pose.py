# -*- coding: utf-8 -*-
r"""
探针 18：确定「抓取姿态」+ 用官方 API 消除腕部翻转

【问题根因（探针17 + v16 日志分析）】
`build_tcp_target` 的注释写着「**姿态沿用当前值**」——
  每次运动的目标姿态 = **上一次运动结束时的姿态**
⇒ **姿态逐段漂移**，反算出的关节角出现大幅腕部翻转：
```
工件上方: [-70.776, -116.287, -40.800,  82.269, 107.654,  65.885]
工位上方: [ -0.000,   47.544,  48.199,  -0.000, -95.743,   0.000]
                      ↑ A4/A5/A6 摆动 ±95~107 度 ⇒ **腕部翻跟头 = 后仰**
```
（探针17 F 段实测：PTP 时 TCP 的 X 摆动 1764mm ⇒ 视觉上大幅后仰）

【解法方向】
真实工业机器人抓取时，**工具姿态保持不变**（垂直向下），
只有位置在动 ⇒ 整个搬运过程腕部不翻转。

⇒ 需要确定：**抓取位的正确姿态矩阵**，
  然后全程用它作为目标姿态（而不是「沿用当前值」）。

【官方 API 可用】
· `GetClosestPTarget(initJoints, tcp, ex, config)` ——
  「获取距离初始关节值最近的点目标，会对旋转关节的角度进行修正」
  ⇒ 可以用它把解算出的关节角**修正到离初始位姿最近**（消除翻转）
· `calRobotTime(robotTarget) -> float` —— 官方算运动时间
· `getRobotJointInterp(robotTarget, Tf) -> ITrajectoryInterpolation`

【本探针做什么】
A. 打印**当前姿态**与几个候选抓取姿态
B. 反解「TCP 在工件正上方 + 工具垂直向下」的关节角 ⇒ 得到标准抓取姿态
C. 验证：用固定抓取姿态反算各目标位姿的关节角
   ⇒ 看 A4/A5/A6 是否**不再大幅翻转**
D. 试 `GetClosestPTarget` 能否修正翻转
E. 试 `calRobotTime` / `getRobotJointInterp`（用正确的 RobotTarget）

【输出】
`D:\机器人大赛\probe_pose.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_pose.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
WORKPIECE = 'Cuboid_1'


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
    rec('=== probe18: 抓取姿态标定 + 消除腕部翻转 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    import System

    Common = Lab3dCore.Lab3dPart.Common
    RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil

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
    rec('RobotManager = %r' % getattr(mgr, 'ActionName', '?'))

    j0 = [float(x) for x in mgr.GetJointsValue()]
    rec('当前关节角 = %s' % ['%.3f' % v for v in j0])
    tcp0 = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j0), None))
    rec('当前 TCP(16) = %s' % ['%.3f' % float(x) for x in tcp0])
    rec('当前姿态矩阵(3x3) =')
    for r in range(3):
        _row = [float(tcp0[r * 3 + c]) for c in range(3)]
        rec('   [%8.4f %8.4f %8.4f]' % (_row[0], _row[1], _row[2]))

    # ================= B. 找标准抓取姿态 =================
    rec('')
    rec('=' * 68)
    rec('[B] 反解「TCP 在工件正上方」的关节角 ⇒ 得到标准抓取姿态')
    rec('=' * 68)
    wp = None
    try:
        wp = oset.FindPartByName(WORKPIECE)
    except Exception:
        pass
    grasp_tcp = None
    if wp is not None:
        try:
            wp_pos = wp.GetProperty('Position')
            rec('工件 Position 属性 = %r' % (wp_pos,))
        except Exception:
            pass
        try:
            wp_pos = list(wp.Position)
            rec('工件 Position = %s' % ['%.2f' % float(x) for x in wp_pos])
        except Exception:
            pass
    # 用已知坐标构造：TCP 在工件正上方，Z=1460
    base_tcp = list(tcp0)
    grasp_tcp = list(base_tcp)
    grasp_tcp[12] = -387.1412
    grasp_tcp[13] = 1354.0158
    grasp_tcp[14] = 1460.0
    try:
        jg = list(RobotUtil.GetJointsValueFromTcpTarget(
            mgr, mkarr(grasp_tcp), None))
        rec('')
        rec('  抓取位反算关节角 = %s' % ['%.3f' % float(x) for x in jg])
        # 用这组关节角反算 TCP 校验
        back = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(jg), None))
        rec('  校验 TCP 平移 = [%.2f, %.2f, %.2f]'
            % (back[12], back[13], back[14]))
        rec('  该姿态矩阵 =')
        for r in range(3):
            _row = [float(back[r * 3 + c]) for c in range(3)]
            rec('     [%8.4f %8.4f %8.4f]' % (_row[0], _row[1], _row[2]))
        GRASP_POSE = [float(back[k]) for k in range(12)]
        rec('')
        rec('  ★ 标准抓取姿态（3x3 展开 12 元素）= %s'
            % ['%.4f' % v for v in GRASP_POSE])
    except Exception as e:
        rec('  反算失败: %s: %s' % (type(e).__name__, str(e)[:120]))
        GRASP_POSE = None

    # ================= C. 用固定姿态反算各目标 =================
    if GRASP_POSE is not None:
        rec('')
        rec('=' * 68)
        rec('[C] 用**固定抓取姿态**反算各目标位姿的关节角')
        rec('   （对比：v16 用「姿态沿用当前值」⇒ 腕部翻转 ±95~107 度）')
        rec('=' * 68)
        targets = [
            ('工件上方 (-387,1354,1210)', (-387.1412, 1354.0158, 1210.0)),
            ('抓取位 (-387,1354,1430)', (-387.1412, 1354.0158, 1430.0)),
            ('工位上方 (934,0,1210)', (933.8835, 0.0, 1210.0)),
            ('放置位 (934,0,1430)', (933.8835, 0.0, 1430.0)),
        ]
        for name, pos in targets:
            t = list(base_tcp)
            for k in range(12):
                t[k] = GRASP_POSE[k]
            t[12], t[13], t[14] = pos[0], pos[1], pos[2]
            try:
                j = list(RobotUtil.GetJointsValueFromTcpTarget(
                    mgr, mkarr(t), None))
                rec('  %-28s 关节 = %s'
                    % (name, ['%.2f' % float(x) for x in j]))
            except Exception as e:
                rec('  %-28s IK 失败: %s' % (name, str(e)[:80]))
        rec('')
        rec('  ★ 看 A4/A5/A6（后三个）：若不再有 ±95 度的大翻转 ⇒ 姿态固定生效')

        # ================= D. GetClosestPTarget =================
        rec('')
        rec('=' * 68)
        rec('[D] 官方 GetClosestPTarget（修正旋转关节到离初始最近）')
        rec('=' * 68)
        t = list(base_tcp)
        for k in range(12):
            t[k] = GRASP_POSE[k]
        t[12], t[13], t[14] = 933.8835, 0.0, 1210.0
        try:
            ptar = RobotUtil.GetClosestPTarget(
                mgr, mkarr(j0), mkarr(t), None, 8)
            rec('  GetClosestPTarget -> %r' % (ptar,))
            for pn in ('getJointsValue', 'getTarget', 'getMoveType'):
                try:
                    v = getattr(ptar, pn)
                    rec('    %s = %r' % (pn, v() if callable(v) else v))
                except Exception as e:
                    rec('    %s err: %s' % (pn, str(e)[:60]))
        except Exception as e:
            rec('  GetClosestPTarget err: %s: %s'
                % (type(e).__name__, str(e)[:120]))

        # ================= E. calRobotTime / getRobotJointInterp =================
        rec('')
        rec('=' * 68)
        rec('[E] 官方时间/插值 API（用正确的 RobotTarget）')
        rec('=' * 68)
        try:
            rt = RobotUtil.GetTcpTarget(mgr, mkarr(t), None)
            rec('  GetTcpTarget -> %r' % (rt,))
            try:
                tt = mgr.calRobotTime(rt)
                rec('  calRobotTime = %r' % (tt,))
            except Exception as e:
                rec('  calRobotTime err: %s' % str(e)[:90])
            try:
                itp = mgr.getRobotJointInterp(rt, 1.0)
                rec('  getRobotJointInterp -> %r' % (itp,))
                for pn in dir(itp):
                    if pn.startswith('_'):
                        continue
                    try:
                        m = getattr(itp, pn)
                        if callable(m):
                            rec('      %s()  doc=%r'
                                % (pn, str(getattr(m, '__doc__', ''))[:100]))
                    except Exception:
                        pass
            except Exception as e:
                rec('  getRobotJointInterp err: %s' % str(e)[:90])
        except Exception as e:
            rec('  GetTcpTarget err: %s: %s'
                % (type(e).__name__, str(e)[:120]))

    # ================= F. 速度限制 =================
    rec('')
    rec('=' * 68)
    rec('[F] GetJointsVelLimits（速度限制，用于定帧数）')
    rec('=' * 68)
    try:
        lim = mgr.GetJointsVelLimits()
        rec('  GetJointsVelLimits = %s'
            % (['%.2f' % float(x) for x in lim] if lim else lim))
    except Exception as e:
        rec('  err: %s' % str(e)[:90])
    try:
        mt = mgr.GetMotionType()
        rec('  GetMotionType = %s' % (mt,))
    except Exception as e:
        rec('  GetMotionType err: %s' % str(e)[:90])

    rec('')
    rec('=== DONE ===')


main()
