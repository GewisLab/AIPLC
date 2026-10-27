# -*- coding: utf-8 -*-
r"""
探针 7：驱动链最终验证 —— **解决 MoveTcpTarget 阻塞**

【现场发现（2026-10-27 14:29）】
v5 脚本真实跑起来了，日志走到：
```
>>> 收到命令码 4001
[motion] 移动到工件上方 目标(基座系)=[-387.141, 1354.016, 250.000]
  目标数组 = [0.000, 0.000, -1.000, ..., -387.141, 1354.016, 250.000, 1.000]
```
然后 **13 分钟没有下一行** ⇒ **`MoveTcpTarget` 阻塞住了**。
而 Sim IPT 状态栏显示「就绪！」⇒ GUI 线程空闲。

【为什么阻塞（推断）】
`MoveTcpTarget` 是**直线插值**运动，需要**仿真循环推进**才能走完。
但 Sim IPT 的仿真循环跑在 **GUI 消息循环**里 ——
而我们的脚本是在 GUI 线程上**同步执行**的 ⇒
脚本在等仿真推进，GUI 在等脚本返回 ⇒ **死等**。

【三种解法，逐个试】
A. **后台线程驱动** —— 在线程里调 MoveTcpTarget，
   主线程 time.sleep 让出消息循环 ⇒ 仿真能推进。
   ⚠️ 风险：.NET 对象跨线程访问（但 Lab3dCore 可能没问题）
B. **换 API** —— `MoveJointsWithTcpTarget`（关节插值），
   或 `MoveJoints`（纯关节驱动）⇒ 可能不需要仿真循环
C. **先开仿真再调用** —— `Simulation.Self.Simulate()`
   然后调 MoveTcpTarget ⇒ 仿真已在跑，可能就不阻塞

【本探针做什么】
依次尝试 A / B / C，每种都：
  · 记录调用前后的关节角
  · 用**独立线程 + 超时**保护，绝不无限等
  · 落盘每一步

【输出】
`D:\机器人大赛\probe_drive2.txt`（UTF-8）

【怎么用】
Sim IPT 里【文件】->【打开】-> 选本文件 ->【启动】
"""
import sys
import threading
import time

OUT = r'D:\机器人大赛\probe_drive2.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
STEP_MM = 60.0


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
        rec('  %-38s OK   %s' % (label, shown))
        return True, r
    except Exception as e:
        rec('  %-38s ERR  %s: %s'
            % (label, type(e).__name__, str(e).split('\n')[0][:120]))
        return False, None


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


def mkarr(vals):
    try:
        import System
        return System.Array[float]([float(x) for x in vals])
    except Exception:
        return [float(x) for x in vals]


def main():
    try:
        _body()
    except Exception as e:
        rec('')
        rec('!! PROBE ABORTED: %s: %s' % (type(e).__name__, str(e)[:250]))
    finally:
        _write()


def _body():
    rec('=== probe7: 驱动链最终验证（MoveTcpTarget 阻塞）===')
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

    S = None
    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        rec('仿真初始: IsSimulating=%s HasStoped=%s'
            % (S.IsSimulating, S.HasStoped))
    except Exception as e:
        rec('读仿真状态 err: %s' % str(e)[:100])

    ok, j0 = safe('mgr.GetJointsValue()', lambda: list(mgr.GetJointsValue()))
    if not ok or j0 is None:
        rec('!! 读不到关节角')
        return
    j0 = [float(x) for x in j0]
    rec('起始关节角 = %s' % fmt(j0))

    ok, tcp = safe('GetTcpTargetFromJointsValue',
                   lambda: list(RobotUtil.GetTcpTargetFromJointsValue(
                       mgr, mkarr(j0), None)))
    if not ok or tcp is None:
        rec('!! 取不到 TCP 目标')
        return
    tcp = [float(x) for x in tcp]
    rec('当前 TCP 目标(基座系 mm) = [%s, %s, %s]'
        % (fmt([tcp[12]]), fmt([tcp[13]]), fmt([tcp[14]])))

    # 目标：Z 往下 60mm
    target = list(tcp)
    target[14] = tcp[14] - STEP_MM
    rec('目标 TCP = [%s, %s, %s]（Z 往下 %.0f mm）'
        % (fmt([target[12]]), fmt([target[13]]), fmt([target[14]]), STEP_MM))
    rec('')

    # ================================================================ 方案 A
    rec('[A] 后台线程驱动 + 主线程让出消息循环')
    rec('-' * 74)
    res = {}

    def worker():
        try:
            rec('  [线程] 即将调用 MoveTcpTarget ...')
            _write()
            RobotUtil.MoveTcpTarget(mgr, mkarr(target), None)
            rec('  [线程] MoveTcpTarget 已返回')
        except Exception as e:
            rec('  [线程] 异常: %s: %s' % (type(e).__name__, str(e)[:100]))
        res['done'] = True
        _write()

    th = threading.Thread(target=worker)
    th.daemon = True
    th.start()
    rec('  主线程开始轮询（每次 sleep 0.2s，让出消息循环）')
    t0 = time.time()
    best = 0.0
    while time.time() - t0 < 25.0:
        time.sleep(0.2)
        try:
            jn = [float(x) for x in mgr.GetJointsValue()]
            d = max(abs(jn[k] - j0[k]) for k in range(len(j0)))
            if d > best:
                best = d
            if d > 0.05:
                rec('  ★ 关节角变化 %.4f 度（t=%.1fs）' % (d, time.time() - t0))
                _write()
                break
        except Exception:
            pass
        if res.get('done'):
            rec('  线程已结束')
            break
    rec('  方案A 结果：线程完成=%s  最大关节变化=%.4f 度  耗时=%.1fs'
        % (res.get('done'), best, time.time() - t0))
    rec('')

    # ================================================================ 方案 B
    if best <= 0.05:
        rec('[B] 换 MoveJointsWithTcpTarget（关节插值）')
        rec('-' * 74)
        res2 = {}

        def worker2():
            try:
                rec('  [线程] 即将调用 MoveJointsWithTcpTarget ...')
                _write()
                RobotUtil.MoveJointsWithTcpTarget(mgr, mkarr(target), None)
                rec('  [线程] MoveJointsWithTcpTarget 已返回')
            except Exception as e:
                rec('  [线程] 异常: %s: %s' % (type(e).__name__, str(e)[:100]))
            res2['done'] = True
            _write()

        th2 = threading.Thread(target=worker2)
        th2.daemon = True
        th2.start()
        t1 = time.time()
        best2 = 0.0
        while time.time() - t1 < 25.0:
            time.sleep(0.2)
            try:
                jn = [float(x) for x in mgr.GetJointsValue()]
                d = max(abs(jn[k] - j0[k]) for k in range(len(j0)))
                if d > best2:
                    best2 = d
                if d > 0.05:
                    rec('  ★ 关节角变化 %.4f 度（t=%.1fs）' % (d, time.time() - t1))
                    _write()
                    break
            except Exception:
                pass
            if res2.get('done'):
                break
        rec('  方案B 结果：线程完成=%s  最大关节变化=%.4f 度'
            % (res2.get('done'), best2))
        rec('')

    # ================================================================ 方案 C
    rec('[C] 先开仿真，再同步调用 MoveTcpTarget')
    rec('-' * 74)
    if S is not None:
        try:
            if (not S.IsSimulating) or S.HasStoped:
                rec('  调用 Simulate()')
                S.Simulate()
                time.sleep(2.0)
                rec('  之后: IsSimulating=%s HasStoped=%s'
                    % (S.IsSimulating, S.HasStoped))
            else:
                rec('  仿真已在跑')
        except Exception as e:
            rec('  Simulate() err: %s' % str(e)[:100])

    j1 = [float(x) for x in mgr.GetJointsValue()]
    rec('  开仿真后关节角 = %s' % fmt(j1))

    rec('  >>> 同步调用 MoveTcpTarget（最多等 20 秒）...')
    _write()
    done = {'ok': False}

    def worker3():
        try:
            RobotUtil.MoveTcpTarget(mgr, mkarr(target), None)
            done['ok'] = True
            rec('  [线程] 已返回')
        except Exception as e:
            rec('  [线程] 异常: %s' % str(e)[:100])
        _write()

    th3 = threading.Thread(target=worker3)
    th3.daemon = True
    th3.start()
    t2 = time.time()
    best3 = 0.0
    while time.time() - t2 < 20.0:
        time.sleep(0.2)
        try:
            jn = [float(x) for x in mgr.GetJointsValue()]
            d = max(abs(jn[k] - j1[k]) for k in range(len(j1)))
            if d > best3:
                best3 = d
            if d > 0.05:
                rec('  ★ 关节角变化 %.4f 度（t=%.1fs）' % (d, time.time() - t2))
                break
        except Exception:
            pass
        if done.get('ok'):
            break
    rec('  方案C 结果：已返回=%s  最大关节变化=%.4f 度'
        % (done.get('ok'), best3))

    # ================================================================ 汇总
    rec('')
    rec('=' * 74)
    rec('汇总')
    rec('=' * 74)
    rec('  方案A（线程+让出循环）   关节变化 = %.4f 度' % best)
    rec('  方案B（关节插值）       关节变化 = %.4f 度' % best2)
    rec('  方案C（先开仿真再调用） 关节变化 = %.4f 度' % best3)
    rec('')
    best_all = max(best, best2, best3)
    if best_all > 0.05:
        rec('  ★★ 有方案能让机器人动！最大变化 %.4f 度' % best_all)
        rec('     ⇒ 驱动链是通的，问题在「调用方式」，不是「API 不能用」')
    else:
        rec('  ✗ 三个方案都没让关节动')
        rec('     ⇒ 可能需要：① 界面点【开始/运行】让仿真跑起来')
        rec('                   ② 或换别的 API（MoveJoints / ReachJoints）')
    rec('')
    rec('  最终关节角 = %s' % fmt([float(x) for x in mgr.GetJointsValue()]))
    rec('')
    rec('=== DONE ===')


main()
