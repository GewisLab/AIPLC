# -*- coding: utf-8 -*-
r"""
探针 20：**精确定位工件在基座系的坐标**（用 IK 扫描 + 世界系约束）

【探针19b 已确定的事实】
① 工位 (933.884, 0) 坐标**正确**：IK 往返误差 0.000 mm，腕角 1.8°（工具朝下）✔
② 工件 (-387.141, 1354.016) **完全错**：
   IK 往返误差 **129.9 mm**，腕角 **152.9°**（腕部翻跟头 ⇒ 就是截图那个怪姿态）✘
③ 扫描图显示：**沿 Y=0 这条线，X=800~1200 都能「工具朝下」**
   （X=0→腕角37°，X=200→24°，X=400→13°，X=600→5°，X=800→0°）
⇒ ⇒ **工件现在不在 (-387, 1354)**，很可能已被搬到 X≈800~1200 附近。

【探针18 已知】工件的世界系平移 = [50198.94, -51452.60, 0.0]
（探针19 读到的工件 Position 就是它）

【本探针思路：二维约束求解】
两个已知量：
  · 工件的**世界系**位置（50198.94, -51452.60）
  · 机器人的**基座系**原点在哪、基座系与世界系的**关系**
而机器人 TCP 原位在基座系 = (1030, 0, 1460)，
  ⇒ 机器人自身在世界系的位置可以由「TCP 原位世界坐标 - 基座系偏移」推出。

★ 更直接的办法：**用 IK 反解 + 正算校验做二维扫描**，
  对每个候选 (X, Y)：
    · IK 解出关节角
    · 正算回 TCP，看误差（误差≈0 ⇒ 该点可达且坐标自洽）
    · 看腕角（≈0 ⇒ 工具朝下，可用）
  再用**工件的世界系位置**做交叉验证。

【另加一招：直接读工件在基座系的相对位置】
`Part.GetRelativePosition`（官方 XML 里有！）—— 相对**父节点**的位置。
工件的父节点是「工作台」，而工作台在基座系的位置可由工位反推。

【输出】
`D:\机器人大赛\probe_part_pos.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_part_pos.txt'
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
    rec('=== probe20: 精确定位工件在基座系的坐标 ===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    import System
    from Lab3dCore.Lab3dPart.PartUtility import RobotUtil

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

    j0 = [float(x) for x in mgr.GetJointsValue()]
    tcp0 = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j0), None))
    POSE = [float(x) for x in tcp0]
    rec('TCP 原位（基座系）= [%.2f, %.2f, %.2f]' % (tcp0[12], tcp0[13], tcp0[14]))

    # ================= A. 读工件/工位的世界系与相对位置 =================
    rec('')
    rec('=' * 72)
    rec('[A] 工件 / 工位 / 机器人 的各种位置读数')
    rec('=' * 72)

    def dump_pos(nm):
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is None:
            rec('  %-14s 找不到' % nm)
            return None
        rec('  --- %s ---' % nm)
        # 世界系矩阵
        try:
            v = p.Position
            v = v() if callable(v) else v
            if v is not None:
                w = [float(x) for x in v]
                rec('    Position(16) 平移 = [%.2f, %.2f, %.2f]'
                    % (w[12], w[13], w[14]))
        except Exception as e:
            rec('    Position 失败: %s' % str(e)[:70])
        # 相对父节点
        try:
            rp = p.GetRelativePosition()
            rp = rp() if callable(rp) else rp
            if rp is not None:
                r2 = [float(x) for x in rp]
                rec('    GetRelativePosition 平移 = [%.2f, %.2f, %.2f]'
                    % (r2[12] if len(r2) > 14 else 0.0,
                       r2[13] if len(r2) > 14 else 0.0,
                       r2[14] if len(r2) > 14 else 0.0))
        except Exception as e:
            rec('    GetRelativePosition 失败: %s' % str(e)[:70])
        # 父节点
        try:
            par = p.Parent
            rec('    Parent = %r' % (getattr(par, 'PartName', None),))
        except Exception:
            pass
        return p

    wp = dump_pos(WORKPIECE)
    dump_pos(STATION)
    dump_pos(ROBOT)
    dump_pos('Conveyor_1')
    dump_pos('Conveyor_2')

    # ================= B. 机器人与世界系的关系 =================
    rec('')
    rec('=' * 72)
    rec('[B] 机器人基座系在世界系的位置（用「工件相对工作台」+「工作台相对机器人」推）')
    rec('=' * 72)

    def rel_trans(nm):
        """读某 part 相对其父节点的世界平移差。"""
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            return None
        if p is None:
            return None
        try:
            v = p.Position
            v = v() if callable(v) else v
            w = [float(x) for x in v]
            par = p.Parent
            if par is None:
                return (w[12], w[13], w[14], None)
            pv = par.Position
            pv = pv() if callable(pv) else pv
            pw = [float(x) for x in pv]
            return (w[12], w[13], w[14],
                    (getattr(par, 'PartName', '?'),
                     pw[12], pw[13], pw[14]))
        except Exception:
            return None

    for nm in (WORKPIECE, STATION, ROBOT):
        r = rel_trans(nm)
        if r:
            _pn = (r[3][0] if r[3] else '无')
            rec('  %-14s 世界平移 = [%.2f, %.2f, %.2f]   父=%s'
                % (nm, r[0], r[1], r[2], _pn))

    # ================= C. 高精度 IK 扫描：找「工具朝下 + 往返误差 0」的点 =================
    rec('')
    rec('=' * 72)
    rec('[C] ★ 高精度扫描（沿 Y=0 细扫，找腕角≈0 且往返误差≈0 的点）')
    rec('=' * 72)

    def check(x, y, z):
        t = list(POSE)
        t[12], t[13], t[14] = x, y, z
        try:
            j = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(t), None)
            j = [float(v) for v in j]
        except Exception:
            return None
        try:
            back = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j), None))
        except Exception:
            return None
        err = max(abs(back[12] - x), abs(back[13] - y), abs(back[14] - z))
        wrist = abs(j[4]) + abs(j[5])
        return (j, err, wrist, back)

    # 先沿 X 细扫（Y=0，Z=1430 抓取高度）
    rec('')
    rec('  Y=0, Z=1430, X 从 -600 到 1400 细扫：')
    rec('     X      往返误差mm   腕角°    关节角')
    for x in range(-600, 1401, 100):
        r = check(float(x), 0.0, 1430.0)
        if r is None:
            rec('  %6d   IK 不可解' % x)
        else:
            j, e, w, back = r
            rec('  %6d   %8.3f   %6.1f   %s'
                % (x, e, w, ['%.1f' % v for v in j]))

    # ================= D. 沿 Y 细扫（在最佳 X 上）=================
    rec('')
    rec('=' * 72)
    rec('[D] 沿 Y 细扫（Z=1430，找 Y 方向的可达带）')
    rec('=' * 72)
    for x in (0, 400, 800, 1000, 1200):
        rec('')
        rec('  X=%d, Z=1430:' % x)
        for y in range(-600, 1601, 200):
            r = check(float(x), float(y), 1430.0)
            if r is None:
                rec('    Y=%6d  IK 不可解' % y)
            else:
                j, e, w, back = r
                rec('    Y=%6d  误差=%7.3f  腕角=%6.1f  关节=%s'
                    % (y, e, w, ['%.1f' % v for v in j]))

    rec('')
    rec('=== DONE ===')


main()
