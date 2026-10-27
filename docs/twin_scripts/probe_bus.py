# -*- coding: utf-8 -*-
r"""
探针 9：**纯命令总线**驱动验证（不依赖 rj / HedraSim.dll）

【背景】
2026-10-27 14:29：`Lab3dCore.RobotUtil.MoveTcpTarget` 阻塞 13 分钟，机器人没动。
静态分析（docs/SimIPT能力清单.md）发现：
**官方示例走的是 `hcOLP` 命令总线**，而且
`settcpdiff.py` / `setjointdiff.py` **完全不用 rj**
（本机缺 HedraSim.dll ⇒ rj 整条路不可用）。

⇒ 本探针用**纯命令总线**验证能否驱动机器人：
  1. `getcurrentjoint robot`  读关节
  2. `getmatrix tcp Base`     读 TCP 矩阵
  3. `setcurrentjoint [...]`  **写关节**（写当前值 = 无害自检）
  4. `settcpposition FrameMode Base [...]` **写 TCP 位置**（Z 下 60mm）

【输出】
`D:\机器人大赛\probe_bus.txt`

【怎么用】
Sim IPT 里【文件】->【打开】-> 选本文件 ->【启动】
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_bus.txt'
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
    rec('=== probe9: 纯命令总线（hcOLP）驱动验证 ===')
    rec('')

    # ---------------- 装载命令总线 ----------------
    try:
        import clr
        clr.AddReferenceByPartialName('hcOLP')
        import hcOLP
        import hcOLP.hcMathBase.Linearity4f as Linearity4f
        mgr = (hcOLP.hcJobCommunication
               .ConnectedNodeFactory.getManager())
        Always = hcOLP.hcOLPConst.AlwaysFunction
        rec('命令总线装载成功 ✔')
    except Exception as e:
        rec('!! 命令总线装载失败: %s: %s'
            % (type(e).__name__, str(e)[:200]))
        rec('')
        rec('   ⇒ 本机连 hcOLP 都用不了 ⇒ 命令总线路线不通')
        return

    def send(cmd):
        try:
            r = mgr.SendMessage(cmd)
            rec('  → %-52s = %r' % (cmd, (str(r)[:70] if r is not None else r)))
            return r
        except Exception as e:
            rec('  → %-52s ERR %s' % (cmd, str(e).split('\n')[0][:100]))
            return None

    def to_arr(s):
        try:
            return [float(x) for x in Always.StringToDoubleArray(s)]
        except Exception as e:
            rec('    解析 err: %s' % str(e)[:80])
            return None

    # ---------------- [1] 读关节 ----------------
    rec('')
    rec('[1] getcurrentjoint robot')
    s = send('getcurrentjoint robot')
    j0 = to_arr(s) if s else None
    rec('  关节角 = %s' % (fmt(j0) if j0 else '解析失败'))

    # ---------------- [2] 读 TCP 矩阵 ----------------
    rec('')
    rec('[2] getmatrix tcp <mode>')
    mats = {}
    for mode in ('Base', 'Tcp', 'Root'):
        s = send('getmatrix tcp ' + mode)
        m = to_arr(s) if s else None
        if m and len(m) >= 16:
            mats[mode] = m
            rec('  %-6s 16元 = %s' % (mode, fmt(m)))
            rec('  %-6s 平移 = [%.3f, %.3f, %.3f]'
                % (mode, m[12], m[13], m[14]))
            try:
                mx = Linearity4f.LinearityObjectCreator.CreateMatrix4X4(m)
                v = [float(x) for x in mx.Matrix6Value]
                rec('  %-6s 6元  = %s' % (mode, fmt(v)))
            except Exception as e:
                rec('  %-6s Matrix6Value err: %s' % (mode, str(e)[:70]))

    # ---------------- [3] 写关节（写回当前值 = 无害）----------------
    rec('')
    rec('[3] setcurrentjoint（写回当前值 —— 无害自检，验证写入通道）')
    if j0:
        try:
            s2 = Always.DoubleArrayToString(j0)
            r = mgr.SendMessage('setcurrentjoint ' + s2)
            rec('  → setcurrentjoint = %r' % (str(r)[:80] if r is not None else r))
            time.sleep(0.5)
            s3 = mgr.SendMessage('getcurrentjoint robot')
            j1 = to_arr(s3) if s3 else None
            rec('  写后关节角 = %s' % (fmt(j1) if j1 else '?'))
            if j1 and j0:
                d = max(abs(j1[i] - j0[i]) for i in range(min(len(j0), len(j1))))
                rec('  写前写后最大差 = %.4f 度（写回同值 ⇒ 应≈0）' % d)
                rec('  ⇒ 写入通道 %s'
                    % ('通 ✔' if d < 0.5 else '有异常（但写的是同值，差大说明有别的因素）'))
        except Exception as e:
            rec('  err: %s' % str(e)[:150])
    else:
        rec('  跳过（读不到关节角）')

    # ---------------- [4] 写 TCP 位置（Z 下 60mm）----------------
    rec('')
    rec('[4] settcpposition FrameMode Base（Z 往下 %.0f mm）' % STEP_MM)
    mode = 'Base' if 'Base' in mats else (list(mats.keys())[0] if mats else None)
    if mode is None:
        rec('  跳过（读不到 TCP 矩阵）')
    else:
        try:
            mx = Linearity4f.LinearityObjectCreator.CreateMatrix4X4(mats[mode])
            cur6 = [float(x) for x in mx.Matrix6Value]
            rec('  当前 6元 = %s' % fmt(cur6))
            diff = [0.0, 0.0, -STEP_MM, 0.0, 0.0, 0.0]
            sd = Always.DoubleArrayToString(diff)
            r = mgr.SendMessage('settcpposition FrameMode ' + mode + ' ' + sd)
            rec('  → settcpposition = %r'
                % (str(r)[:80] if r is not None else r))
            time.sleep(1.5)
            s2 = mgr.SendMessage('getmatrix tcp ' + mode)
            m2 = to_arr(s2) if s2 else None
            if m2 and len(m2) >= 16:
                rec('  之后 16元 = %s' % fmt(m2))
                rec('  之后 平移 = [%.3f, %.3f, %.3f]'
                    % (m2[12], m2[13], m2[14]))
                d = abs(m2[14] - mats[mode][14])
                rec('  Z 变化 = %.3f mm（期望 ≈ %.0f）' % (d, STEP_MM))
                rec('  ⇒ %s' % ('★★ 命令总线**驱动成功**！'
                              if 5.0 < d < STEP_MM * 2
                              else '命令总线没让 TCP 动'))
            else:
                rec('  之后读不到矩阵')
        except Exception as e:
            rec('  err: %s' % str(e)[:150])

    # ---------------- [5] 其它命令探测 ----------------
    rec('')
    rec('[5] 其它命令探测（看命令总线的完整能力）')
    for c in ('selectedcount Point', 'selectedcount Path',
              'selectedcount Job',
              'getproperty %select:Single:JobList ModelName',
              'getproperty %select:Single:JobList'):
        send(c)

    rec('')
    rec('=== DONE ===')


main()
