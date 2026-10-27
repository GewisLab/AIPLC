# -*- coding: utf-8 -*-
r"""
探针 8：**反射** Lab3dCore 的全部 API（不猜，看真实签名）

【为什么需要】
2026-10-27 14:29 的关键发现：
`MoveTcpTarget` 调用后**日志停了 13 分钟**，机器人没动。
⇒ 必须搞清楚「它到底在等什么」。

⚠️ REA（Ghidra）**不支持 .NET 程序集**（实测报 managed_target_unsupported），
   Hopper 只支持 macOS ⇒ **只能靠 .NET 反射**。
   而 Sim IPT 里跑的就是 IronPython ⇒ **反射脚本本身就是最可靠的探针**。

【输出】
`D:\机器人大赛\probe_api8.txt`

【关键问题（本探针要回答）】
Q1 `Simulation.Self` 有哪些方法？**哪个能真正让仿真跑起来**？
   （已知有 Simulate / SimulatePath / SimulateTest / RunAllSimulationFunction）
Q2 `RobotUtil` 的 `MoveTcpTarget` / `MoveJointsAsync` /
   `MoveJointsWithTcpTarget` / `ReachTcpTarget` 真实签名
Q3 `RobotManager` 上有没有「等运动结束」的方法（如 ReachTarget / IsMoving）
Q4 `Simulation.Self` 有哪些**属性**（IsSimulating / HasStoped / StepTime ...）
"""
import sys
import traceback

OUT = r'D:\机器人大赛\probe_api8.txt'
R = []


def rec(msg):
    R.append(str(msg))


def dump_type(t, title):
    rec('')
    rec('=' * 74)
    rec(title)
    rec('=' * 74)
    try:
        rec('  类型 = %s' % t.FullName)
    except Exception:
        pass
    # 方法
    try:
        ms = t.GetMethods()
    except Exception:
        ms = []
    names = []
    for m in ms:
        try:
            ps = ', '.join(['%s %s' % (p.ParameterType.Name, p.Name)
                            for p in m.GetParameters()])
            names.append('    %s(%s) -> %s' % (m.Name, ps, m.ReturnType.Name))
        except Exception:
            pass
    rec('  --- 方法 (%d) ---' % len(names))
    for n in sorted(set(names)):
        rec(n)
    # 属性
    try:
        ps = t.GetProperties()
    except Exception:
        ps = []
    pnames = []
    for p in ps:
        try:
            pnames.append('    %s : %s  (可读=%s 可写=%s)'
                          % (p.Name, p.PropertyType.Name,
                             p.CanRead, p.CanWrite))
        except Exception:
            pass
    rec('  --- 属性 (%d) ---' % len(pnames))
    for n in sorted(set(pnames)):
        rec(n)
    # 字段
    try:
        fs = t.GetFields()
    except Exception:
        fs = []
    fnames = []
    for f in fs:
        try:
            fnames.append('    %s : %s' % (f.Name, f.FieldType.Name))
        except Exception:
            pass
    rec('  --- 字段 (%d) ---' % len(fnames))
    for n in sorted(set(fnames)):
        rec(n)


def main():
    try:
        _body()
    except Exception as e:
        rec('')
        rec('!! ABORTED: %s: %s' % (type(e).__name__, str(e)[:250]))
        rec(traceback.format_exc()[-800:])
    finally:
        _write()


def _body():
    rec('=== probe8: Lab3dCore 全 API 反射 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore

    # ---- Q1/Q4: Simulation ----
    try:
        sim_ns = Lab3dCore.Lab3dSimulation
        rec('命名空间 Lab3dCore.Lab3dSimulation 的成员：')
        for n in dir(sim_ns):
            rec('    %s' % n)
        # 找 Simulation 类型
        for cand in ('Simulation',):
            t = getattr(sim_ns, cand, None)
            if t is not None:
                dump_type(t, 'Q1/Q4: Lab3dCore.Lab3dSimulation.Simulation')
        # Self 属性
        S = None
        try:
            S = sim_ns.Simulation.Self
            rec('')
            rec('  ★ Simulation.Self 实际类型 = %s' % S.GetType().FullName)
            rec('  ★ 当前属性值：')
            for pn in ('IsSimulating', 'HasStoped', 'IsPaused',
                       'Interval', 'IntervalEnable', 'StepTime'):
                try:
                    rec('      %-16s = %s' % (pn, getattr(S, pn)))
                except Exception as e:
                    rec('      %-16s ! %s' % (pn, str(e)[:60]))
        except Exception as e:
            rec('  取 Self 失败: %s' % str(e)[:120])
    except Exception as e:
        rec('Lab3dSimulation 反射失败: %s' % str(e)[:150])

    # ---- Q2: RobotUtil ----
    try:
        ru = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
        dump_type(ru, 'Q2: RobotUtil（全部方法）')
    except Exception as e:
        rec('RobotUtil 反射失败: %s' % str(e)[:150])

    # ---- Q3: RobotManager ----
    try:
        rm = Lab3dCore.Lab3dPart.Action.RobotManager
        dump_type(rm, 'Q3: RobotManager（找「等运动结束」的方法）')
    except Exception as e:
        rec('RobotManager 反射失败: %s' % str(e)[:150])

    rec('')
    rec('=== DONE ===')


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


main()
