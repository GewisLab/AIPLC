# -*- coding: utf-8 -*-
r"""
探针 14：★ 直接目标 = **让机器人动起来**（三条路同时试）

【为什么写这个】
前面 6 个探针（9~14）都在摸命令总线的用法，
但目标只有一个：**机器人要动**。
⇒ 这一轮不再纠结「哪个 API 正确」，而是**把候选驱动方式全试一遍**，
   每种都有超时保护，谁先奏效用谁。

【三条路】
A. **Lab3dCore 场景 API**（我们一直用的）
   A1 `MoveJointsAsync`   ← 官方 XML 明确标「异步」，MoveTcpTarget 没标
   A2 `MoveJointsWithTcpTarget`
   A3 `MoveTcpTargetWithJoints`
   A4 `ReachJoints` / `ReachTcpTarget`（到位，无插值）
   A5 `RobotManager.MoveTo(RobotTarget)`
   A6 `RobotManager.ReachTarget(RobotTarget)`
   ★ 每种都在**后台线程**里调，主线程轮询关节角
   ★ 主线程 sleep 让出消息循环 ⇒ 仿真才有机会推进

B. **命令总线**（官方示例通道）
   B1 `AddClientNode` 先注册客户端节点（★ 新发现的关键接口）
   B2 然后试 `getcurrentjoint Joint` 等

C. **直接写关节角**（最原始，一定能动的路）
   C1 `RobotUtil.GetJointsValueFromTcpTarget` 反算关节角
   C2 `RobotManager.SetJointsValue(...)` 直接写
   C3 `RobotManager.MoveJoints(...)`

【怎么判定「动了」】
★ **不依赖从站回传**（那条链路虽通，但延迟大）：
   在 Sim IPT 进程内直接读 `mgr.GetJointsValue()`，
   变化 > 0.5 度 ⇒ 真的动了。

【安全】
· 目标只用**当前关节角 + 5 度**（A1 微调）—— 幅度极小
· 每种方式超时 12 秒，超了就换下一种
· 全程记录到文件

【输出】
`D:\机器人大赛\probe_drive3.txt`
"""
import sys
import threading
import time

OUT = r'D:\机器人大赛\probe_drive3.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
DELTA_DEG = 5.0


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
    rec('=== probe14: 直接目标 —— 让机器人动起来 ===')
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
    rec('RobotManager 就绪 (%s)' % getattr(mgr, 'ActionName', '?'))

    # 仿真状态
    S = None
    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        rec('仿真: IsSimulating=%s HasStoped=%s'
            % (S.IsSimulating, S.HasStoped))
    except Exception as e:
        rec('仿真状态读取失败: %s' % str(e)[:80])

    def joints():
        try:
            return [float(x) for x in mgr.GetJointsValue()]
        except Exception:
            return None

    j0 = joints()
    if not j0:
        rec('!! 读不到关节角')
        return
    rec('起始关节角 = %s' % fmt(j0))
    rec('')
    rec('目标：让 A1 变化 %.1f 度（幅度极小，安全）' % DELTA_DEG)
    rec('')

    def mkarr(vals):
        try:
            import System
            return System.Array[float]([float(x) for x in vals])
        except Exception:
            return [float(x) for x in vals]

    def try_drive(label, fn, timeout=12.0):
        """
        在后台线程调 fn，主线程轮询关节角。
        返回 (是否动了, 说明)
        """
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
            time.sleep(0.15)
            j = joints()
            if j:
                d = max(abs(j[k] - j0[k]) for k in range(len(j0)))
                if d > best:
                    best = d
                if d > 0.5:
                    rec('  ★★ %s：关节变化 %.3f 度（t=%.1fs）==> **动了！**'
                        % (label, d, time.time() - t0))
                    _write()
                    return True, 'moved %.3f deg' % d
            if state['done']:
                break
        if state['err']:
            rec('  [err] %s：%s' % (label, state['err']))
        else:
            rec('  [--] %s：%s，最大变化 %.3f 度'
                % (label, '已返回' if state['done'] else '超时未返回', best))
        _write()
        return False, 'no move (%.3f)' % best

    # 目标关节角：A1 + 5 度
    jt = list(j0)
    jt[0] = jt[0] + DELTA_DEG
    rec('目标关节角 = %s' % fmt(jt))
    rec('')

    # ================================================================ A
    rec('=' * 70)
    rec('[A] Lab3dCore 场景 API（后台线程 + 轮询）')
    rec('=' * 70)

    rec('')
    rec('  -- A1 MoveJointsAsync（官方 XML 标「异步」）--')
    ok, why = try_drive(
        'MoveJointsAsync',
        lambda: RobotUtil.MoveJointsAsync(mgr, mkarr(jt), None))
    if ok:
        rec('  ⇒ 用 MoveJointsAsync 成功')
    else:
        rec('  -- A2 MoveJointsWithTcpTarget（关节插值）--')
        # 用 TCP 目标反算关节角
        try:
            tcp = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(jt), None))
            rec('     反算 TCP 目标 = %s' % fmt(tcp[12:15]))
        except Exception as e:
            rec('     反算 TCP 目标失败: %s' % str(e)[:80])
            tcp = None

        def attempt(label, fn):
            ok, why = try_drive(label, fn)
            if ok:
                rec('  ==> 用 %s 成功' % label)
            return ok

        # A1 异步关节驱动（官方 XML 明确标「异步」，MoveTcpTarget 没标）
        if attempt('MoveJointsAsync',
                   lambda: RobotUtil.MoveJointsAsync(mgr, mkarr(jt), None)):
            pass
        # A2 关节插值（用 TCP 目标）
        elif tcp is not None and attempt(
                'MoveJointsWithTcpTarget',
                lambda: RobotUtil.MoveJointsWithTcpTarget(mgr, mkarr(tcp), None)):
            pass
        # A3 按关节值的直线运动
        elif tcp is not None and attempt(
                'MoveTcpTargetWithJoints',
                lambda: RobotUtil.MoveTcpTargetWithJoints(mgr, mkarr(tcp), None)):
            pass
        # A4 到位（无插值）
        elif attempt('ReachJoints',
                     lambda: RobotUtil.ReachJoints(mgr, mkarr(jt), None)):
            pass
        # A5 RobotManager 自带
        elif attempt('RobotManager.ReachJoints',
                     lambda: mgr.ReachJoints(mkarr(jt), None)):
            pass
        # A6 直接写关节角（最原始，一定能动）
        else:
            attempt('RobotManager.SetJointsValue',
                    lambda: mgr.SetJointsValue(mkarr(jt)))

    # ================================================================ B
    rec('')
    rec('=' * 70)
    rec('[B] 命令总线（先 AddClientNode 注册）')
    rec('=' * 70)
    try:
        import hcOLP
        nm = (hcOLP.hcJobCommunication
              .ConnectedNodeFactory.getManager())
        rec('  manager 类型 = %s' % nm.GetType())
        # 找 IhcConnectedNode 的实现
        rec('  -- 查 IhcConnectedNode 的可用实现 --')
        try:
            asm = hcOLP.GetType().Assembly
            found = []
            for t in asm.GetTypes():
                try:
                    ifaces = t.GetInterfaces()
                except Exception:
                    continue
                for it in ifaces:
                    try:
                        if it.Name == 'IhcConnectedNode':
                            found.append(t.FullName)
                    except Exception:
                        pass
            rec('     实现 IhcConnectedNode 的类型：%s'
                % (found if found else '（未找到）'))
        except Exception as e:
            rec('     查实现 err: %s' % str(e)[:90])

        # 试几种可能的注册方式
        for how in ('AddClientNode(self)', 'AddClientNode(None)'):
            try:
                rec('  -- nm.%s --' % how)
                nm.AddClientNode(None)
                rec('     返回 OK')
                r = nm.SendMessage('getcurrentjoint Joint')
                rec('     getcurrentjoint Joint -> %r' % (str(r)[:60]
                                                      if r else r))
            except Exception as e:
                rec('     err: %s: %s' % (type(e).__name__,
                                          str(e).split('\n')[0][:90]))
    except Exception as e:
        rec('  命令总线不可用: %s' % str(e)[:100])

    # ================================================================ 汇总
    rec('')
    rec('=' * 70)
    rec('[汇总]')
    rec('=' * 70)
    j1 = joints()
    rec('  最终关节角 = %s' % fmt(j1))
    if j1:
        d = max(abs(j1[k] - j0[k]) for k in range(len(j0)))
        rec('  总变化 = %.4f 度' % d)
        if d > 0.5:
            rec('  ⇒ ★★ **机器人动了！** 关节变化 %.3f 度' % d)
        else:
            rec('  ⇒ ✗ 机器人没动（所有方式都试过了）')
    rec('')
    rec('=== DONE ===')


main()
