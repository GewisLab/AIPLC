# -*- coding: utf-8 -*-
r"""
探针 15：找「**平滑且不阻塞**」的驱动方式

【探针14 的成果（2026-10-27 16:06）】
    ReachJoints             → ★★ 0.2 秒就动了（关节变化 5.000 度）✔✔✔
    MoveJointsAsync         → 已返回，但关节没动
    MoveJointsWithTcpTarget → 超时阻塞 ✘
    MoveTcpTargetWithJoints → 超时阻塞 ✘
    MoveTcpTarget           → 阻塞 13 分钟 ✘
⇒ **只有 Reach* 系列能用**。

【但 Reach* 的问题】
`ReachJoints` 是**直接设定**关节角（瞬时到位），不走插值
⇒ 机器人会「瞬移」，**没有运动过程**。
答辩要演示的是「机器人平滑搬运」，瞬移不好看。

【为什么 Move* 会阻塞（推测）】
Move* 要走**插值动画**，而插值需要**仿真循环推进**。
脚本在 Sim IPT 的 **GUI 线程**上同步执行
⇒ 脚本等仿真推进，GUI 等脚本返回 ⇒ **死等**。
★ 而探针14 里 Move* 是在**后台线程**调、主线程 sleep 让出消息循环
  —— 仍然阻塞 ⇒ 说明**光让出消息循环不够**，仿真循环本身没在跑。

【本探针要验的关键假设】
**如果仿真真的在跑，Move* 就不会阻塞。**
⇒ 所以第一步：**把仿真开起来**（`Simulation.Self.Simulate()`），
   然后再试 Move*。

【三条路】
A. 开仿真 → 试 Move* 系列（看是否还阻塞、是否平滑）
B. 不开仿真，用**自建插值**：分 N 步，每步调 ReachJoints
   （每步之间 sleep）⇒ 自己实现平滑运动，**不依赖仿真循环**
C. 试 `MoveJoints` 的其它重载 / `RobotManager.MoveTo(RobotTarget)`

【B 是最稳的路】
自建插值不依赖任何官方动画机制 ⇒ 一定不阻塞，而且运动过程可控可调。

【输出】
`D:\机器人大赛\probe_smooth.txt`
"""
import sys
import threading
import time

OUT = r'D:\机器人大赛\probe_smooth.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
TARGET_DEG = 20.0        # A1 转 20 度
STEPS = 20               # 分 20 步
STEP_SLEEP = 0.05        # 每步 50ms ⇒ 整段约 1 秒


def rec(msg):
    R.append(str(msg))


def fmt(v):
    try:
        return '[' + ', '.join(['%.3f' % float(x) for x in v]) + ']'
    except Exception:
        return str(v)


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
    rec('=== probe15: 平滑且不阻塞的驱动方式 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore

    RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()
    robot = oset.FindPartByName(ROBOT)
    mgr = None
    for i in range(len(robot.ActionList)):
        a = robot.ActionList[i]
        try:
            if a.ActionType == 'RobotManager':
                mgr = a
        except Exception:
            pass
    if mgr is None:
        rec('!! 找不到 RobotManager')
        return

    S = None
    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        rec('仿真(初始): IsSimulating=%s HasStoped=%s'
            % (S.IsSimulating, S.HasStoped))
    except Exception as e:
        rec('仿真状态读取失败: %s' % str(e)[:80])

    def joints():
        try:
            return [float(x) for x in mgr.GetJointsValue()]
        except Exception:
            return None

    def mkarr(vals):
        try:
            import System
            return System.Array[float]([float(x) for x in vals])
        except Exception:
            return [float(x) for x in vals]

    j0 = joints()
    if not j0:
        rec('!! 读不到关节角')
        return
    rec('起始关节角 = %s' % fmt(j0))
    jt = list(j0)
    jt[0] = jt[0] + TARGET_DEG
    rec('目标关节角 = %s（A1 + %.0f 度）' % (fmt(jt), TARGET_DEG))
    rec('')

    def try_drive(label, fn, timeout=15.0):
        state = {'done': False, 'err': None}

        def worker():
            try:
                fn()
            except Exception as e:
                state['err'] = '%s: %s' % (type(e).__name__,
                                          str(e).split('\n')[0][:90])
            state['done'] = True

        th = threading.Thread(target=worker)
        th.daemon = True
        th.start()
        t0 = time.time()
        best = 0.0
        while time.time() - t0 < timeout:
            time.sleep(0.1)
            j = joints()
            if j:
                d = max(abs(j[k] - j0[k]) for k in range(len(j0)))
                if d > best:
                    best = d
                if d > 0.5:
                    rec('  ★★ %s：变化 %.3f 度（t=%.1fs）'
                        % (label, d, time.time() - t0))
                    _write()
                    return True, d, time.time() - t0
            if state['done']:
                break
        if state['err']:
            rec('  [err] %s：%s' % (label, state['err']))
        else:
            rec('  [--] %s：%s，变化 %.3f 度'
                % (label, '已返回' if state['done'] else '超时', best))
        _write()
        return False, best, time.time() - t0

    # ================================================================ B
    rec('=' * 70)
    rec('[B] 自建插值（分 %d 步，每步 ReachJoints）—— 不依赖仿真循环' % STEPS)
    rec('=' * 70)
    steps = []
    for i in range(STEPS + 1):
        frac = float(i) / STEPS
        cur = list(j0)
        cur[0] = j0[0] + (jt[0] - j0[0]) * frac
        try:
            RobotUtil.ReachJoints(mgr, mkarr(cur), None)
            steps.append(cur[0])
            time.sleep(STEP_SLEEP)
        except Exception as e:
            rec('  第 %d 步 err: %s' % (i, str(e)[:70]))
            break
    j1 = joints()
    rec('  插值完成 %d 步' % len(steps))
    rec('  关节角轨迹 = %s' % fmt(['%.1f' % v for v in steps[::4]]))
    rec('  最终关节角 = %s' % fmt(j1))
    if j1:
        d = max(abs(j1[k] - j0[k]) for k in range(len(j0)))
        rec('  总变化 = %.4f 度' % d)
        rec('  ⇒ %s' % ('★★ **自建插值成功！机器人平滑走完了全程**'
                      if d > 1.0 else '插值未生效'))

    # ================================================================ A
    rec('')
    rec('=' * 70)
    rec('[A] 开仿真后再试 Move* 系列（验证「阻塞」是不是因为仿真没跑）')
    rec('=' * 70)
    if S is not None:
        try:
            if (not S.IsSimulating) or S.HasStoped:
                rec('  调用 Simulate()')
                S.Simulate()
                time.sleep(1.5)
                rec('  之后: IsSimulating=%s HasStoped=%s'
                    % (S.IsSimulating, S.HasStoped))
            else:
                rec('  仿真已在跑')
        except Exception as e:
            rec('  Simulate() err: %s' % str(e)[:90])

    # 回零后再试 Move*（用绝对目标，便于对比）
    try:
        RobotUtil.ReachJoints(mgr, mkarr(j0), None)
        time.sleep(0.3)
        rec('  已用 ReachJoints 回到起始姿态: %s' % fmt(joints()))
    except Exception as e:
        rec('  回零 err: %s' % str(e)[:70])

    for label, fn in (
            ('MoveTcpTarget', lambda: RobotUtil.MoveTcpTarget(mgr, mkarr(tcp_target), None)),
            ('MoveJoints', lambda: RobotUtil.MoveJoints(mgr, mkarr(jt), None)),
            ('MoveJointsAsync', lambda: RobotUtil.MoveJointsAsync(mgr, mkarr(jt), None)),
    ):
        try:
            tcp_target = list(RobotUtil.GetTcpTargetFromJointsValue(
                mgr, mkarr(jt), None))
        except Exception:
            tcp_target = None
        if label == 'MoveTcpTarget' and tcp_target is None:
            continue
        rec('')
        rec('  -- %s（仿真已开）--' % label)
        try_drive(label, fn, timeout=12.0)

    # ================================================================ C
    rec('')
    rec('=' * 70)
    rec('[C] RobotManager.MoveTo(RobotTarget) / ReachTarget')
    rec('=' * 70)
    try:
        rt = RobotUtil.GetJointTarget(mgr, mkarr(jt), mkarr([0.0] * 6))
        rec('  RobotTarget = %r' % (rt,))
        try_drive('RobotManager.MoveTo(RobotTarget)',
                  lambda: mgr.MoveTo(rt), timeout=12.0)
    except Exception as e:
        rec('  err: %s: %s' % (type(e).__name__, str(e)[:110]))

    rec('')
    rec('=== DONE ===')


main()
