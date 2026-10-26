# -*- coding: utf-8 -*-
r"""
探针 3：一次性读出搬运脚本需要的全部坐标与状态（只读，不改场景）

【为什么需要这个】
场景里模型摆好了、六轴信号也绑好了，但**抓取位姿还没确定** ——
脚本里现在写的是 probe7/8 实测的**世界坐标**
（工件 -703.54,1354.02,0 / 工位 617.5,0,0），
而 `Common.DragTcpFromDragFrame` 要的是**基座系拖拽帧**，
两者差一个变换，不确认就驱动不准。

⇒ 与其在 GUI 里手工示教摆姿态（慢且不可复现），
不如**用脚本把坐标读出来**：读一次、写进脚本、永久复用。

【读什么】
1. 机器人基座的世界坐标与拖拽帧（求基座→世界的变换）
2. 工件 Cuboid_1 的世界坐标 + 相对基座的坐标
3. 工位「工作台」的世界坐标 + 相对基座的坐标
4. 当前 TCP 拖拽帧（Tool_1）—— 这是脚本真正写入的那个坐标系
5. 各轴的 jointValue、机器人父子结构、工具坐标系的挂载点
6. 仿真状态（IsSimulating / HasStoped）
7. 尝试用官方 `CalFromDragFrame` 把笛卡尔矩阵反解成关节角，
   看这条路通不通（通了就能完全免标定）

【输出】
`D:\机器人大赛\probe_coord.txt` —— **纯 ASCII**（保证一定可读），
坐标数值原样输出。

【怎么用】
在 Sim IPT 里打开本文件 → 【启动】→ 读 probe_coord.txt
"""
import clr
import sys

OUT = r'D:\机器人大赛\probe_coord.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
WORKPIECE = 'Cuboid_1'
STATION = '工作台'


def rec(msg):
    R.append(str(msg))


def fmt(v):
    try:
        return '[' + ', '.join(['%.4f' % float(x) for x in v]) + ']'
    except Exception:
        return str(v)


def safe(label, fn):
    """执行 fn，失败就记录错误而不中断整个探针。"""
    try:
        r = fn()
        rec('  %-34s %s' % (label, r))
        return r
    except Exception as e:
        msg = str(e).split('\n')[0][:110]
        rec('  %-34s ERR %s: %s' % (label, type(e).__name__, msg))
        return None


def main():
    rec('=== probe3: coordinates for pick-place ===')
    rec('')

    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    Common = Lab3dCore.Lab3dPart.Common
    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()

    rec('[1] scene objects')
    rec('  model count = %d' % len(W.GetAllModelName()))

    robot = oset.FindPartByName(ROBOT)
    rec('  robot %s found = %s' % (ROBOT, robot is not None))
    if robot is None:
        rec('  !! robot not found')
        _write()
        return

    # ---- 1. 机器人基座 ----
    rec('')
    rec('[2] robot base')
    safe('robot.GetPositionInWorld()',
         lambda: fmt(robot.GetPositionInWorld()))
    safe('robot.GetDragFrame()',
         lambda: fmt(robot.GetDragFrame()))
    safe('robot parent',
         lambda: robot.Parent.PartName if robot.Parent else 'None')

    # ---- 2. 工具坐标系 ----
    rec('')
    rec('[3] tool frames')
    mgr = None
    for i in range(len(robot.ActionList)):
        a = robot.ActionList[i]
        try:
            rec('  action[%d] name=%-18s type=%-14s' % (i, a.ActionName,
                                                       a.ActionType))
        except Exception:
            pass
        if getattr(a, 'ActionType', None) == 'RobotManager':
            mgr = a
    rec('  mgr = %s' % type(mgr).__name__ if mgr else '  mgr = None')

    if mgr is not None:
        try:
            lst = mgr.ToolFrameList
            for i in range(len(lst)):
                tf = lst[i]
                nm = tf.PartName if hasattr(tf, 'PartName') else str(tf)
                rec('  ToolFrameList[%d] = %s' % (i, nm))
                safe('    %s.GetPositionInWorld()' % nm,
                     lambda t=tf: fmt(t.GetPositionInWorld()))
        except Exception as e:
            rec('  ToolFrameList err: %s' % str(e)[:90])

        safe('Common.GetCurrentToolRelFrame(mgr)',
             lambda: (lambda t: t.PartName if t is not None else 'None')(
                 Common.GetCurrentToolRelFrame(mgr)))

        # ★ 关键：脚本真正写入的那个坐标系
        safe('Common.GetTcpDragFrame(mgr,Tool_1,None)',
             lambda: fmt(Common.GetTcpDragFrame(mgr, 'Tool_1', None)))
        safe('Common.GetTcpDragFrame(mgr,Tool_1,tool)',
             lambda: fmt(Common.GetTcpDragFrame(
                 mgr, 'Tool_1',
                 Common.GetCurrentToolRelFrame(mgr))))

        # ---- 3. 关节角 ----
        rec('')
        rec('[4] joint values')
        safe('mgr.GetJointsValue()',
             lambda: fmt(mgr.GetJointsValue()))
        try:
            js = mgr.GetAllJoints()
            rec('  GetAllJoints count = %d' % len(js))
            for i in range(len(js)):
                j = js[i]
                rec('    [%d] %-12s jointValue=%.4f min=%.2f max=%.2f'
                    % (i, j.PartName, float(j.jointValue),
                       float(j.minJointLimit), float(j.maxJointLimit)))
        except Exception as e:
            rec('  GetAllJoints err: %s' % str(e)[:90])

    # ---- 4. 工件与工位 ----
    rec('')
    rec('[5] workpiece & station (world coords)')
    for nm in (WORKPIECE, STATION):
        p = oset.FindPartByName(nm)
        rec('  --- %s ---' % nm)
        if p is None:
            rec('    NOT FOUND')
            continue
        safe('    GetPositionInWorld()',
             lambda q=p: fmt(q.GetPositionInWorld()))
        safe('    GetDragFrame()',
             lambda q=p: fmt(q.GetDragFrame()))
        safe('    parent',
             lambda q=p: q.Parent.PartName if q.Parent else 'None')
        safe('    GetProperty(IsGrasp)',
             lambda q=p: str(q.GetProperty('IsGrasp')))
        safe('    GetProperty(JointValue)',
             lambda q=p: str(q.GetProperty('JointValue')))

    # ---- 5. 相对基座的偏移（手工算，脚本里要用）----
    rec('')
    rec('[6] relative to robot base (world - base)')
    try:
        base = robot.GetPositionInWorld()
        for nm in (WORKPIECE, STATION):
            p = oset.FindPartByName(nm)
            if p is None:
                continue
            w = p.GetPositionInWorld()
            rel = [float(w[i]) - float(base[i]) for i in range(3)]
            rec('  %-12s world=%s  base=%s  rel=%s'
                % (nm, fmt(w), fmt(base), fmt(rel)))
    except Exception as e:
        rec('  ERR: %s' % str(e)[:90])

    # ---- 6. 仿真状态 ----
    rec('')
    rec('[7] simulation state')
    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        rec('  IsSimulating = %s' % S.IsSimulating)
        rec('  HasStoped    = %s' % S.HasStoped)
        rec('  IsPaused     = %s' % S.IsPaused)
        rec('  Interval     = %s' % S.Interval)
    except Exception as e:
        rec('  ERR: %s' % str(e)[:90])

    # ---- 7. 能否用官方 API 反解关节角（免标定的关键）----
    rec('')
    rec('[8] can CalFromDragFrame solve joints? (免标定验证)')
    try:
        p = oset.FindPartByName(WORKPIECE)
        w = p.GetPositionInWorld()
        # 构造一个平移矩阵：只改平移，姿态沿用当前 TCP
        tcp = Common.GetTcpDragFrame(mgr, 'Tool_1', None)
        test = list(tcp)
        test[12] = float(w[0]) / 1000.0
        test[13] = float(w[1]) / 1000.0
        test[14] = float(w[2]) / 1000.0
        rec('  built matrix for workpiece world %s' % fmt(w))
        rec('  matrix translation = [%s, %s, %s]'
            % (fmt(test[12]), fmt(test[13]), fmt(test[14])))
        joints = Common.CalFromDragFrame(test, robot, None, None)
        rec('  CalFromDragFrame -> %s' % fmt(joints))
        rec('  ==> 免标定可行！把上面的结果写进脚本即可')
    except Exception as e:
        rec('  ERR %s: %s' % (type(e).__name__, str(e)[:100]))
        rec('  ==> 这条路不通，只能用世界坐标+基座偏移近似')

    rec('')
    rec('=== DONE ===')
    _write()


def _write():
    """写纯 ASCII 报告（保证任何工具都能读）。"""
    try:
        f = open(OUT, 'wb')
        for line in R:
            try:
                f.write(line.encode('ascii', 'replace') + b'\n')
            except Exception:
                f.write(b'(encode-fail)\n')
        f.close()
    except Exception:
        pass


main()
