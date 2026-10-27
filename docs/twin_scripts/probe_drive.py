# -*- coding: utf-8 -*-
r"""
探针 6：驱动链诊断 —— **单独验证「机器人到底能不能动」**

【为什么单独做一个探针】
到 2026-10-27 为止，**驱动链一次都没跑通**。
前面修的全是前置问题（坐标、单位、IronPython 语义、代码同步），
真正的驱动调用 `RobotUtil.MoveTcpTarget` **一次都没执行到**
（每次都死在读 Modbus 命令通道那一步）。

⇒ 必须把「驱动行不行」这个问题**从通信链路里剥离出来**单独验。
本探针**完全不碰 Modbus**，只验三件事：

  Q1. **仿真能不能开？**
      现场日志反复显示 `仿真 IsSimulating=False HasStoped=True`
      ⇒ 仿真默认是停的。机器人不动，**可能就是仿真没跑**，
         而不是驱动 API 有问题。
      本探针尝试 `Simulation.Self.Simulate()` 开启，并读回状态。

  Q2. **`RobotUtil.MoveTcpTarget` 能不能驱动机器人？**
      用**当前 TCP 位置 + 小偏移**做目标（不是绝对坐标）
      ⇒ 目标一定在可达范围内，不会因为目标不可达而无解，
         这样测出来的就是「驱动 API 本身行不行」。

  Q3. **动了之后关节角变没变？**
      这是**物理闭环判据**：调用成功但关节不动 = 没驱动起来；
      关节变了 = 真的驱动了。

【目标偏移量】
只挪 60mm（Z 往下），幅度小、可逆、不碰工件。
⇒ 即使没开仿真，最坏情况也就是手臂轻微下沉，不会撞到东西。

【输出】
`D:\机器人大赛\probe_drive.txt`（UTF-8）

【怎么用】
Sim IPT 里【文件】→【打开】→ 选本文件 →【启动】
★ 建议先在 Sim IPT 界面点【开始/运行】让仿真跑起来，
  但本探针也会自己尝试开启，两种情况都能测。
"""
import sys

# ⚠️ `import clr` 必须在函数里
OUT = r'D:\机器人大赛\probe_drive.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
STEP_MM = 60.0        # 目标偏移（毫米）


def rec(msg):
    R.append(str(msg))


def fmt(v):
    try:
        return '[' + ', '.join(['%.3f' % float(x) for x in v]) + ']'
    except Exception:
        return str(v)


def safe(label, fn):
    try:
        r = fn()
        shown = r if not isinstance(r, (list, tuple)) else fmt(r)
        rec('  %-40s OK   %s' % (label, shown))
        return True, r
    except Exception as e:
        rec('  %-40s ERR  %s: %s'
            % (label, type(e).__name__, str(e).split('\n')[0][:130]))
        return False, None


def main():
    try:
        _body()
    except Exception as e:
        rec('')
        rec('!! PROBE ABORTED: %s: %s' % (type(e).__name__, str(e)[:250]))
        rec('!! 上面已收集到的内容仍然有效。')
    finally:
        _write()


def _body():
    rec('=== probe6: 驱动链诊断（会动一下！）===')
    rec('robot = %s' % ROBOT)
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore

    Common = Lab3dCore.Lab3dPart.Common
    RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil

    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()
    robot = oset.FindPartByName(ROBOT)
    if robot is None:
        rec('!! 找不到机器人')
        return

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
    rec('RobotManager 就绪')

    # ---------------------------------------------------------------- Q1 仿真
    rec('')
    rec('[Q1] 仿真状态：机器人不动是不是因为仿真没跑？')
    rec('-' * 74)
    S = None
    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        rec('  初始: IsSimulating=%s HasStoped=%s IsPaused=%s'
            % (S.IsSimulating, S.HasStoped, S.IsPaused))
    except Exception as e:
        rec('  读仿真状态 err: %s' % str(e)[:110])

    if S is not None:
        try:
            if (not S.IsSimulating) or S.HasStoped:
                rec('  尝试开启仿真: Simulate()')
                S.Simulate()
                rec('    已调用 Simulate()')
                import time
                time.sleep(1.5)
                rec('  之后: IsSimulating=%s HasStoped=%s'
                    % (S.IsSimulating, S.HasStoped))
            else:
                rec('  仿真已在运行，跳过开启')
        except Exception as e:
            rec('  Simulate() err: %s: %s' % (type(e).__name__, str(e)[:110]))

    # ---------------------------------------------------------------- Q2/Q3 驱动
    rec('')
    rec('[Q2/Q3] MoveTcpTarget 能不能驱动机器人')
    rec('-' * 74)

    # 当前关节角
    ok, j0 = safe('mgr.GetJointsValue()', lambda: list(mgr.GetJointsValue()))
    if not ok or j0 is None:
        rec('  !! 读不到关节角，无法判定')
        return
    j0 = [float(x) for x in j0]
    rec('  驱动前关节角 = %s' % fmt(j0))

    # 当前 TCP 目标（16 元素 4x4，基座系，毫米 —— 探针4 实测）
    ok, tcp = safe('GetTcpTargetFromJointsValue(mgr, Array, None)',
                   lambda: list(RobotUtil.GetTcpTargetFromJointsValue(
                       mgr, mkarr(j0), None)))
    if not ok or tcp is None:
        rec('  !! 取不到 TCP 目标，无法判定')
        return
    tcp = [float(x) for x in tcp]
    rec('  当前 TCP 目标(基座系 mm) = [%s, %s, %s]'
        % (fmt([tcp[12]]), fmt([tcp[13]]), fmt([tcp[14]])))

    # 目标 = 当前 + Z 往下 60mm
    target = list(tcp)
    target[14] = tcp[14] - STEP_MM
    rec('  目标 TCP = [%s, %s, %s]  （Z 往下 %.0f mm）'
        % (fmt([target[12]]), fmt([target[13]]), fmt([target[14]]), STEP_MM))

    # ★ 关键：先落盘「即将调用」，这样即使它卡死也知道卡在哪
    rec('  >>> 即将调用 RobotUtil.MoveTcpTarget ...')
    _write()

    err = None
    try:
        RobotUtil.MoveTcpTarget(mgr, mkarr(target), None)
        rec('  >>> MoveTcpTarget 已返回（没有异常）')
    except Exception as e:
        err = '%s: %s' % (type(e).__name__, str(e).split('\n')[0][:160])
        rec('  !!! MoveTcpTarget 抛异常: %s' % err)
    _write()

    # 等运动完成
    import time
    for i in range(10):
        time.sleep(0.5)
        try:
            jn = list(mgr.GetJointsValue())
            d = 0.0
            for k in range(min(len(j0), len(jn))):
                dd = abs(j0[k] - float(jn[k]))
                if dd > d:
                    d = dd
            if d > 0.01:
                rec('  运动中... %.1fs 后关节角最大变化 %.4f 度' % ((i + 1) * 0.5, d))
                if d > 0.05:
                    break
        except Exception:
            pass
    _write()

    # 读回
    rec('')
    rec('  -- 结果判定 --')
    ok, j1 = safe('驱动后 mgr.GetJointsValue()', lambda: list(mgr.GetJointsValue()))
    if ok and j1 is not None:
        j1 = [float(x) for x in j1]
        rec('  驱动后关节角 = %s' % fmt(j1))
        d = 0.0
        for k in range(min(len(j0), len(j1))):
            dd = abs(j0[k] - j1[k])
            if dd > d:
                d = dd
        rec('  最大关节变化 = %.4f 度' % d)
        if d > 0.05:
            rec('  ★★ 关节**变了** ⇒ **驱动链是通的！**')
            rec('     机器人确实动了。接下来只需把 Modbus 命令通道接上。')
        elif d > 0.005:
            rec('  △ 关节有微小变化（%.4f 度）⇒ 可能是刚开始动就被读回' % d)
            rec('     再跑一次或等久一点再读。')
        else:
            rec('  ✗ 关节**完全没变** ⇒ 调用返回了但机器人没动')
            rec('     可能原因：① 仿真没真正跑起来（看 Q1）')
            rec('                 ② MoveTcpTarget 需要别的参数/前置条件')
            rec('                 ③ 目标不可达（但本次用的是当前位置+60mm，理应可达）')
    else:
        rec('  !! 读回关节角失败')

    # 读回 TCP 拖拽帧（独立判据）
    rec('')
    safe('驱动后 GetTcpDragFrame(mgr,Tool_1,Base_1)',
         lambda: fmt(list(Common.GetTcpDragFrame(
             mgr, 'Tool_1', Common.GetCurrentToolRelFrame(mgr)))))

    # 仿真状态复查
    if S is not None:
        try:
            rec('')
            rec('  最终仿真状态: IsSimulating=%s HasStoped=%s'
                % (S.IsSimulating, S.HasStoped))
        except Exception:
            pass

    # ---------------------------------------------------------------- 判读摘要
    rec('')
    rec('=' * 74)
    rec('判读摘要')
    rec('=' * 74)
    rec('  ★ 本探针在 Sim IPT **进程内**读关节角（mgr.GetJointsValue()），')
    rec('    **不依赖从站回传** ⇒ 读数一定可信。')
    rec('    （对比：从站 HR0~11 恒为 0，因为 Sim IPT 面板还没连上 1502，')
    rec('      那条链路是断的，不能用来判断机器人动没动。）')
    rec('')
    rec('  结论看上面 [Q2/Q3] 段的「最大关节变化」：')
    rec('    > 0.05 度 ⇒ 驱动链是通的，机器人真的动了')
    rec('    ≈ 0      ⇒ 没驱动起来，按提示换 MoveJoints / ReachJoints 路线')
    rec('')
    rec('=== DONE ===')


def mkarr(vals):
    """造 System.Array[float]（IronPython 不会自动转）。"""
    try:
        import System
        return System.Array[float]([float(x) for x in vals])
    except Exception:
        return [float(x) for x in vals]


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
            try:
                f.write(b)
            except Exception:
                pass
        f.close()
    except Exception:
        pass


main()
