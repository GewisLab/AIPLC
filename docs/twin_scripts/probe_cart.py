# -*- coding: utf-8 -*-
r"""
探针 17：解决「后仰式运动」+ 找夹爪 + 找物料复位方法

【用户反馈（2026-10-27 21:34）】
  ① v15 的运动不合理，出现「后仰式」运动
     ⇒ 根因：关节空间插值 ⇒ TCP 走**弧线**而非直线
  ② 物料位置已经改变了（之前抓取后没放回原处）
  ③ 探针16 已跑完（结果见 probe_grip.txt）

【探针16 的关键结论】
  · `平口夹爪` / `弧口夹爪` 的 **FindPartByName 返回 None**
    ⇒ 它们是**场景树节点名**，不是 part 名 ⇒ 我 v15 的夹爪代码是空转
  · 工件 `Cuboid_1` 的 **Parent = 工作台**（已复位过）
  · `GetProperty(IsGrasp) = True`（属性可读）
  · 工件 ActionList **数量 = 0**（工件自己没有 Action）
  · `Sensor` 的 **Parent = Cuboid_1**（传感器挂在工件上！）
  · `SensorCuboid_Conveyor` / `_0` 挂在 Conveyor_1 / _2 上
  · 三个速度方法存在但**签名未知**（DLL 里查不到，动态生成）：
        calRobotTime / reduceJointsVel / getRobotJointInterp
  · 探针16 的 E 段（笛卡尔插值）**因为传 list 而不是 Array[float] 失败**
    ⇒ 本探针必须用 `mkarr` 造真正的 Double[]

【本探针做什么】
A. **反射**列出 ObjectSet / Part / RobotManager 的全部方法
   ⇒ 找到「遍历所有 part」的方法 ⇒ 才能找到真正的夹爪
B. **笛卡尔直线插值可行性**（每帧 TCP 插值 → IK 反解）
   ⇒ 这是消除「后仰」的关键
C. 三个速度方法的真实签名（试各种参数组合）
D. 找带 Grasp/夹爪动作的 part（遍历全场景）
E. **物料复位**：把工件挂回工作台 + 清 IsGrasp
F. 正运动学验证：关节角 → TCP 位置（验证 B 的结果）

【输出】
`D:\机器人大赛\probe_cart.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_cart.txt'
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
    rec('=== probe17: 笛卡尔直线插值 + 夹爪定位 + 物料复位 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    import System

    Common = Lab3dCore.Lab3dPart.Common
    RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil

    def mkarr(vals):
        """造真正的 System.Array[float]（IronPython 不自动转 list）。"""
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

    # ================= A. 反射 =================
    rec('')
    rec('=' * 68)
    rec('[A] 反射：ObjectSet / Part / RobotManager 的方法')
    rec('=' * 68)

    def dump_methods(obj, title, filt=None):
        rec('  -- %s --' % title)
        names = []
        try:
            for n in dir(obj):
                if n.startswith('_'):
                    continue
                try:
                    m = getattr(obj, n)
                except Exception:
                    continue
                if not callable(m):
                    continue
                if filt and filt not in n.lower():
                    continue
                doc = ''
                try:
                    d = getattr(m, '__doc__', None)
                    if d:
                        doc = ' '.join(str(d).split())[:150]
                except Exception:
                    pass
                names.append('    %-26s %s' % (n, doc))
        except Exception as e:
            rec('    反射失败: %s' % str(e)[:80])
        for x in names:
            rec(x)

    dump_methods(oset, 'ObjectSet（全部）')
    dump_methods(mgr, 'RobotManager（含 part/vel/time 关键词）',
                 filt=None)

    # ================= B. 笛卡尔直线插值可行性 =================
    rec('')
    rec('=' * 68)
    rec('[B] ★ 笛卡尔直线插值（每帧 TCP 插值 → IK 反解）')
    rec('=' * 68)
    cur_j = [float(x) for x in mgr.GetJointsValue()]
    rec('  当前关节角 = %s' % ['%.3f' % v for v in cur_j])
    cur_tcp = list(RobotUtil.GetTcpTargetFromJointsValue(
        mgr, mkarr(cur_j), None))
    rec('  当前 TCP(16) = %s' % ['%.2f' % float(x) for x in cur_tcp])

    # 目标：Z 抬 200mm（模拟垂直抬升 = LIN 段）
    tgt_tcp = list(cur_tcp)
    tgt_tcp[14] = float(cur_tcp[14]) + 200.0
    rec('  目标 TCP: Z+200mm（其余不变）')

    rec('')
    rec('  -- 逐帧插值 + IK 反解 --')
    ok_frames = 0
    for i in range(1, 6):
        frac = float(i) / 5.0
        mid = list(cur_tcp)
        for k in range(16):
            mid[k] = float(cur_tcp[k]) + (float(tgt_tcp[k]) - float(cur_tcp[k])) * frac
        try:
            j = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(mid), None)
            j = [float(x) for x in j]
            # 正运动学验证：算出的关节角反算 TCP，应回到 mid
            back = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j), None))
            err = max(abs(float(back[k]) - float(mid[k])) for k in range(16))
            rec('    frac=%.1f  关节=%s  正运动学误差=%.6f'
                % (frac, ['%.2f' % v for v in j[:3]], err))
            ok_frames += 1
        except Exception as e:
            rec('    frac=%.1f IK 失败: %s: %s'
                % (frac, type(e).__name__, str(e).split('\n')[0][:80]))
    rec('  ⇒ IK 反解成功 %d/5 帧' % ok_frames)

    # ================= C. 速度方法签名 =================
    rec('')
    rec('=' * 68)
    rec('[C] 速度相关方法的签名试探')
    rec('=' * 68)
    for mn in ('calRobotTime', 'reduceJointsVel', 'getRobotJointInterp'):
        rec('  -- mgr.%s --' % mn)
        try:
            m = getattr(mgr, mn)
        except Exception as e:
            rec('    取不到: %s' % str(e)[:60])
            continue
        try:
            rec('    __doc__ = %r' % (str(getattr(m, '__doc__', ''))[:200],))
        except Exception:
            pass
        # 试各种参数组合
        for args in ((), (1.0,), (10.0,), (1000.0,), (cur_j,), (mkarr(cur_j),)):
            try:
                v = m(*args)
                rec('    %s(%s) = %r'
                    % (mn, ', '.join(type(a).__name__ for a in args),
                       v if not isinstance(v, (list, tuple)) else v[:8]))
                break
            except Exception as e:
                msg = str(e).split('\n')[0][:80]
                rec('    %s(%d 参) err: %s'
                    % (mn, len(args), msg))

    # ================= D. 找夹爪 =================
    rec('')
    rec('=' * 68)
    rec('[D] 找带夹爪/抓取动作的 part（遍历场景）')
    rec('=' * 68)
    # 用 Part.GetAllNoPathChilds 或递归
    found = []

    def walk_part(p, depth=0):
        if p is None or depth > 4:
            return
        try:
            nm = getattr(p, 'PartName', '?')
        except Exception:
            return
        try:
            als = p.ActionList
            types = []
            for i in range(len(als)):
                a = als[i]
                at = str(getattr(a, 'ActionType', '') or '')
                an = str(getattr(a, 'ActionName', '') or '')
                types.append('%s/%s' % (an, at))
                if 'grasp' in at.lower() or 'grip' in at.lower() \
                        or 'claw' in at.lower():
                    found.append((nm, an, at))
            rec('  %s%s  actions=%s'
                % ('  ' * depth, nm, types if types else '(无)'))
        except Exception:
            pass
        try:
            cnt = p.GetChildCount() if hasattr(p, 'GetChildCount') else 0
        except Exception:
            cnt = 0
        for i in range(cnt):
            try:
                walk_part(p.GetChild(i), depth + 1)
            except Exception:
                pass

    try:
        walk_part(oset.FindPartByName('工作台'))
    except Exception as e:
        rec('  遍历工作台失败: %s' % str(e)[:80])
    rec('')
    rec('  ★ 带抓取/夹爪动作的 part: %s' % (found if found else '（没找到）'))

    # ================= E. 物料复位 =================
    rec('')
    rec('=' * 68)
    rec('[E] 物料复位（挂回工作台 + 清 IsGrasp）')
    rec('=' * 68)
    wp = None
    station = None
    try:
        wp = oset.FindPartByName('Cuboid_1')
        station = oset.FindPartByName('工作台')
    except Exception as e:
        rec('  查找失败: %s' % str(e)[:80])
    if wp is not None:
        rec('  工件当前 Parent = %r'
            % (getattr(wp.Parent, 'PartName', None),))
        rec('  IsGrasp = %r' % (wp.GetProperty('IsGrasp'),))
        try:
            wp.SetProperty('IsGrasp', False)
            rec('  已清 IsGrasp')
        except Exception as e:
            rec('  清 IsGrasp 失败: %s' % str(e)[:80])
        if station is not None:
            try:
                wp.SetParent(station)
                rec('  已挂回 工作台')
            except Exception as e:
                rec('  挂回失败: %s' % str(e)[:80])
        rec('  复位后 Parent = %r  IsGrasp = %r'
            % (getattr(wp.Parent, 'PartName', None),
               wp.GetProperty('IsGrasp')))

    # ================= F. 关节角 → TCP 位置（正运动学） =================
    rec('')
    rec('=' * 68)
    rec('[F] 关节空间插值 vs 笛卡尔插值 的 TCP 路径对比')
    rec('=' * 68)
    try:
        # 笛卡尔：Z 抬 200mm，每帧算 TCP
        rec('  [笛卡尔 LIN] TCP 路径（应为直线）:')
        for i in range(0, 6):
            frac = float(i) / 5.0
            mid = list(cur_tcp)
            mid[14] = float(cur_tcp[14]) + 200.0 * frac
            rec('    frac=%.1f  TCP = [%.1f, %.1f, %.1f]'
                % (frac, mid[12], mid[13], mid[14]))
        # 关节空间：TCP 路径（应为弧线）
        rec('')
        rec('  [关节 PTP] TCP 路径（应为弧线 = 后仰）:')
        for i in range(0, 6):
            frac = float(i) / 5.0
            jj = [float(cur_j[k]) + (float([-68.336, 83.615, -60.5, 0, 0, 0][k])
                                    - float(cur_j[k])) * frac
                  for k in range(6)]
            tp = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(jj), None))
            rec('    frac=%.1f  TCP = [%.1f, %.1f, %.1f]'
                % (frac, tp[12], tp[13], tp[14]))
    except Exception as e:
        rec('  对比失败: %s: %s' % (type(e).__name__, str(e)[:120]))

    rec('')
    rec('=== DONE ===')


main()
