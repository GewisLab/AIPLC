# -*- coding: utf-8 -*-
r"""
探针 19b：**靠机器人自己的运动学**实测工件/工位的基座系坐标

【为什么要改（原探针19 失败）】
原探针想读 part 的世界矩阵再换算到基座系，但：
  · `Part.GetMatrix` 之类方法**不存在**（探针19 第一版全部读不到）
  · `Position` 虽是动态属性，但读出来是**世界系**（工件 50198.94 mm），
    而缺一个可靠的「世界→基座」换算
⇒ 换思路：**不问坐标系，直接问机器人**。

【新思路：用 IK 反推】
机器人有 `GetJointsValueFromTcpTarget(tcp, ex)` —— 给它一个**基座系**的 TCP 目标，
它解出关节角；再用 `GetTcpTargetFromJointsValue(joints)` 正算回来。
⇒ 如果正算回来的 TCP ≈ 我给的目标 ⇒ 这个目标**可达**且坐标正确。

★ 更妙的是：**扫描**。
  沿着某个方向扫一遍 TCP 目标，看哪些点 IK 能解出来、
  且解出来的关节角是「合理姿态」（比如 A4/A5/A6 接近 0 = 工具朝下）。
  ⇒ 就能**反推出工件上方的真实基座系坐标**。

【本探针做什么（纯读取，不产生任何运动）】
A. 读当前 TCP（基座系）
B. 验证 IK 往返一致性（给目标 → 解关节 → 正算回来）
C. ★ **扫描**：在 XY 平面上扫一圈，找出「工具朝下（A5≈0）且 IK 可解」的区域
D. 对每个候选点，看它离哪个 part 最近（用 part 的世界坐标做粗筛）
E. 给出结论：抓取点/放置点该填什么

【输出】
`D:\机器人大赛\probe_scene_layout2.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_scene_layout2.txt'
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
    rec('=== probe19b: 靠运动学实测工件/工位基座系坐标 ===')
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
    rec('当前关节角 = %s' % ['%.2f' % v for v in j0])
    rec('当前 TCP(16) = %s' % ['%.2f' % float(x) for x in tcp0])
    rec('当前 TCP 平移 = [%.2f, %.2f, %.2f]' % (tcp0[12], tcp0[13], tcp0[14]))
    rec('')
    rec('★ 机器人基座原点的 TCP 高度 = %.2f（= TCP_HOME_Z）' % tcp0[14])

    # ================= B. IK 往返验证 =================
    rec('')
    rec('=' * 72)
    rec('[B] IK 往返一致性验证（给基座系目标 → 解关节 → 正算回来）')
    rec('=' * 72)
    # ★ 必须是**完整 16 元素**（旋转 12 + 平移 3 + 齐次 1）
    #   之前截成 12 个 ⇒ t[12] 越界 ⇒ IndexError（22:34 实测）
    POSE = [float(x) for x in tcp0]           # 沿用当前完整矩阵

    if len(POSE) < 16:
        rec('!! TCP 矩阵只有 %d 个元素（应为 16）⇒ 无法继续' % len(POSE))
        return

    def roundtrip(x, y, z):
        t = list(POSE)
        t[12], t[13], t[14] = x, y, z
        try:
            j = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(t), None)
            j = [float(v) for v in j]
        except Exception as e:
            return None, str(e).split('\n')[0][:50]
        try:
            back = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j), None))
        except Exception as e:
            return None, 'fk fail'
        err = max(abs(back[12] - x), abs(back[13] - y), abs(back[14] - z))
        return (j, back, err), None

    for (x, y, z) in ((-387.141, 1354.016, 1430.0),
                       (933.884, 0.0, 1430.0),
                       (0.0, 0.0, 1000.0)):
        r, err = roundtrip(x, y, z)
        if r is None:
            rec('  目标 [%8.1f %8.1f %8.1f] → **IK 失败**: %s' % (x, y, z, err))
        else:
            j, back, e = r
            rec('  目标 [%8.1f %8.1f %8.1f] → 关节 %s'
                % (x, y, z, ['%.1f' % v for v in j]))
            rec('        正算回来 = [%.2f, %.2f, %.2f]  误差 = %.4f mm'
                % (back[12], back[13], back[14], e))

    # ================= C. 扫描：找「工具朝下」的可达区 =================
    rec('')
    rec('=' * 72)
    rec('[C] ★ 扫描 XY 平面：找「工具朝下（A5≈0）且 IK 可解」的点')
    rec('=' * 72)
    rec('  （判据：IK 解出的 A4/A5/A6 接近 0 ⇒ 工具朝下 ⇒ 可用于抓取）')
    rec('')

    # 以当前 TCP 高度为基准，扫一个网格
    z0 = tcp0[14]
    best = []
    for x in range(-1200, 1400, 200):
        row = []
        for y in range(-800, 1900, 200):
            r, err = roundtrip(float(x), float(y), z0 - 30.0)
            if r is None:
                row.append('   x  ')
                continue
            j, back, e = r
            # 腕部角度小 ⇒ 工具接近朝下
            wrist = abs(j[4]) + abs(j[5])
            if wrist < 45.0 and e < 1.0:
                row.append(' %4d ' % int(wrist))
                best.append((wrist, x, y, j, e))
            else:
                row.append('  %4d ' % int(wrist))
        rec('  X=%6d : %s' % (x, ' '.join(row)))
    rec('')
    rec('  图例：数值 = |A5|+|A6| 角度（越小越接近工具朝下）；x = IK 不可解')
    rec('  Y 轴刻度：' + ' '.join('%d' % y for y in range(-800, 1900, 200)))

    if best:
        best.sort()
        rec('')
        rec('  ★ 工具朝下的候选点（按腕部角度排序，前 8 个）:')
        for w, x, y, j, e in best[:8]:
            rec('     X=%6d Y=%6d  腕角=%5.1f°  关节=%s'
                % (x, y, w, ['%.1f' % v for v in j]))
    else:
        rec('  ★ 没扫到「工具朝下」的点 ⇒ 说明当前姿态的 Z 或参照系不对')

    # ================= D. 找 part 的可达性 =================
    rec('')
    rec('=' * 72)
    rec('[D] 已知候选坐标的可达性与姿态')
    rec('=' * 72)
    for nm, (x, y) in (('工件(旧硬编码)', (-387.141, 1354.016)),
                       ('工位(旧硬编码)', (933.884, 0.0))):
        for z in (z0 - 30.0, z0 - 250.0, z0):
            r, err = roundtrip(float(x), float(y), float(z))
            if r is None:
                rec('  %-18s Z=%7.1f → IK 失败 (%s)' % (nm, z, err))
            else:
                j, back, e = r
                rec('  %-18s Z=%7.1f → 关节 %s  腕角=%.1f°  误差=%.3f'
                    % (nm, z, ['%.1f' % v for v in j],
                       abs(j[4]) + abs(j[5]), e))

    rec('')
    rec('=== DONE ===')


main()
