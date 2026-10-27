# -*- coding: utf-8 -*-
r"""
探针 21：用**正确的方法**读 part 位置（探针20 A 段失败于方法名）

【探针20 已确定的事实（重要）】
① 整个 X 轴上 IK 往返误差 = 0.000 mm ⇒ **坐标系是对的**，IK 精确
② **只有 Y=0 这条线上，工具才能朝下**（其它 Y 值腕角 90~180°）：
```
X=800:  Y=-600→腕角133°  Y=-400→122°  Y=-200→107°  Y=0→★0°★  Y=200→104°
```
⇒ **工件必然在 Y=0 线上**，且 X ≈ 800~1200
⇒ 工位 (933.884, 0) 正在此线上 ⇒ **工位坐标确认正确** ✔
③ **工具朝下的最优 X**：
```
X= 800 → 腕角 0.0°   ← 最优
X= 900 → 1.5°
X=1000 → 2.1°
X=1200 → 1.0°
```

【探针20 A 段失败原因】
用了 `wp.Position` ⇒ `'Model' object has no attribute 'Position'`
★ 探针18 实际成功的是 **`wp.GetProperty('Position')`**（我漏抄了这一条）

【本探针做什么】
A. 用 `GetProperty('Position')` 读工件/工位/传送带/Sensor 的位置
B. ★ **读 Sensor 的位置**（探针17 实测：Sensor 的 Parent = Cuboid_1
   ⇒ Sensor 挂在工件上 ⇒ 它的位置 ≈ 工件位置）
C. 读传送带 Start/End 的位置 ⇒ 工件来源
D. ★ **最终定位**：把世界系位置换算到基座系
   （用「机器人在世界系的位置」做基准 —— 由 TCP 原位世界坐标反推）
E. 与 IK 扫描结果交叉验证

【输出】
`D:\机器人大赛\probe_part_pos2.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_part_pos2.txt'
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
    rec('=== probe21: 用正确方法读 part 位置 ===')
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
    rec('TCP 原位（基座系）= [%.2f, %.2f, %.2f]'
        % (tcp0[12], tcp0[13], tcp0[14]))

    # ================= A. GetProperty('Position') =================
    rec('')
    rec('=' * 72)
    rec('[A] 用 GetProperty("Position") 读世界系位置')
    rec('=' * 72)

    def world_pos(nm):
        """读 part 的世界系 4x4（GetProperty('Position')）。"""
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            return None, None
        if p is None:
            return None, None
        try:
            v = p.GetProperty('Position')
            if v is None:
                return p, None
            w = [float(x) for x in v]
            if len(w) >= 16:
                return p, w
        except Exception as e:
            rec('    %s GetProperty(Position) err: %s' % (nm, str(e)[:60]))
        return p, None

    info = {}
    for nm in (WORKPIECE, 'Sensor', STATION, 'Table', ROBOT,
               'Conveyor_1', 'Conveyor_2', 'Start', 'End'):
        p, w = world_pos(nm)
        if w is None:
            if p is not None:
                rec('  %-16s 读不到位置' % nm)
            continue
        info[nm] = w
        rec('  %-16s 世界平移 = [%12.3f, %12.3f, %12.3f]'
            % (nm, w[12], w[13], w[14]))

    # ================= B. 机器人在世界系的位置 =================
    rec('')
    rec('=' * 72)
    rec('[B] ★ 机器人基座原点在世界系的位置')
    rec('=' * 72)
    # 机器人自身的世界矩阵
    rob_w = info.get(ROBOT)
    if rob_w is not None:
        rec('  机器人世界平移 = [%.3f, %.3f, %.3f]'
            % (rob_w[12], rob_w[13], rob_w[14]))
        # 机器人的 Base_1（基座系原点在机器人体内的位置）—— 从关节树里找
        try:
            # Root 的子 part 里找 Base
            for i in range(len(robot.ChildList)):
                ch = robot.ChildList[i]
                if getattr(ch, 'PartName', '') == 'Base':
                    for j in range(len(ch.ChildList)):
                        b1 = ch.ChildList[j]
                        if getattr(b1, 'PartName', '') == 'Base_1':
                            try:
                                v = b1.GetProperty('Position')
                                w = [float(x) for x in v]
                                rec('  Base_1 世界平移 = [%.3f, %.3f, %.3f]'
                                    % (w[12], w[13], w[14]))
                                rec('  Base_1 与机器人原点的差 = [%.3f, %.3f, %.3f]'
                                    % (w[12] - rob_w[12], w[13] - rob_w[13],
                                       w[14] - rob_w[14]))
                                # ★ 基座系原点的世界坐标
                                base_world = (w[12], w[13], w[14])
                            except Exception as e:
                                rec('  Base_1 读位置失败: %s' % str(e)[:60])
                            break
                    break
        except Exception as e:
            rec('  遍历 Base 失败: %s' % str(e)[:70])
    else:
        base_world = None

    # ================= C. 换算：世界 → 基座系 =================
    rec('')
    rec('=' * 72)
    rec('[C] ★★ 世界系 → 基座系 换算')
    rec('=' * 72)

    def to_base(w):
        """世界坐标 → 基座系（用 Base_1 的旋转与平移做逆变换）。"""
        if w is None or base_world is None:
            return None
        # 需要 Base_1 的旋转矩阵
        return None

    # 用更稳的办法：基座系 = 世界系 - 基座系原点的世界平移（忽略旋转，
    # 因为机器人基座通常与世界系平行）
    if base_world is not None:
        rec('  ★ 假设基座系与世界系**平行**（仅平移差）：')
        rec('  part 名              世界平移                    基座系平移（估）')
        for nm, w in sorted(info.items()):
            b = (w[12] - base_world[0], w[13] - base_world[1],
                 w[14] - base_world[2])
            rec('  %-18s [%11.1f,%11.1f,%8.1f]   [%11.1f,%11.1f,%8.1f]'
                % (nm, w[12], w[13], w[14], b[0], b[1], b[2]))
    else:
        rec('  (拿不到基座系原点世界坐标，无法换算)')

    # ================= D. 与 IK 扫描交叉验证 =================
    rec('')
    rec('=' * 72)
    rec('[D] ★ 交叉验证：候选点是否「工具朝下且可达」')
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
        return (j, err, abs(j[4]) + abs(j[5]))

    # 候选：工件的世界系平移减去基座原点
    cands = []
    if base_world is not None:
        for nm in (WORKPIECE, 'Sensor', STATION):
            if nm in info:
                w = info[nm]
                cands.append((nm, w[12] - base_world[0], w[13] - base_world[1],
                              w[14] - base_world[2]))
    for nm, x, y, z in cands:
        rec('')
        rec('  候选 %s（基座系估）= [%.1f, %.1f, %.1f]' % (nm, x, y, z))
        for dz in (0.0, -30.0, -250.0):
            zz = 1430.0 + dz
            r = check(x, y, zz)
            if r is None:
                rec('      Z=%7.1f  IK 不可解' % zz)
            else:
                j, e, w = r
                rec('      Z=%7.1f  误差=%7.3f  腕角=%6.1f  关节=%s'
                    % (zz, e, w, ['%.1f' % v for v in j]))

    # ================= E. 沿 Y=0 细扫找工具朝下区 =================
    rec('')
    rec('=' * 72)
    rec('[E] ★ 沿 Y=0 细扫（Z=1430），找腕角最小点')
    rec('=' * 72)
    best = []
    for x in range(600, 1301, 20):
        r = check(float(x), 0.0, 1430.0)
        if r is None:
            continue
        j, e, w = r
        best.append((w, x, j, e))
    best.sort()
    rec('')
    rec('  腕角最小的 10 个点（Y=0, Z=1430）:')
    for w, x, j, e in best[:10]:
        rec('     X=%6d  腕角=%5.1f°  误差=%.3f  关节=%s'
            % (x, w, e, ['%.1f' % v for v in j]))

    rec('')
    rec('=== DONE ===')


main()
