# -*- coding: utf-8 -*-
r"""
探针 19：**实测场景布局** —— 在写任何运动脚本之前必须做这件事

【用户反馈（2026-10-27 22:21）】
「现在是这样子，我觉得你应该先读取一次场景的各个位置再写测试脚本」
（附截图：机械臂**水平伸出去**，明显不对）

【为什么必须先勘察】
我一直在用**硬编码坐标**（来自早期探针的局部测量）猜：
    PICK_XYZ = (-387.1412, 1354.0158, 0.0)   # 工件「基座系」坐标
    PLACE_XYZ = (933.8835, 0.0, 0.0)          # 工位
    TCP_HOME_Z = 1460.0                        # TCP 原位高度
这些数字的**参照系**我从未验证过（是基座系？世界系？模型系？），
而且 v18 虽然把 Z 修正了，机器人姿态**仍然不对**
⇒ 说明 **X/Y 坐标也可能错**（或者参照系选错了）。

【本探针做什么：纯读取，不产生任何运动】
A. 读每个 part 的 **世界矩阵**（4x4）⇒ 得到每个部件的**真实位置**
B. 读机器人基座坐标系（Base_1）、工具坐标系（Tool_1）的矩阵
C. 把世界坐标**换算到基座系** ⇒ 得到「工件在基座系里的真实坐标」
D. 读传送带起点/终点、工件、工作台的真实位置
E. 读当前 TCP 在**基座系**里的位置
F. 反推：要让 TCP 到达工件正上方，基座系坐标应该是多少

【输出的关键量】
  · 工件在**基座系**的坐标（这才是 PICK_XYZ 该填的）
  · 工位（工作台）在**基座系**的坐标（PLACE_XYZ 该填的）
  · TCP 原位在基座系的坐标与高度（TCP_HOME_Z 该填的）
  · 工件相对 TCP 原位的高度差（决定抓取位的 Z）

【输出】
`D:\机器人大赛\probe_scene_layout.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_scene_layout.txt'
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
    rec('=== probe19: 场景布局实测（纯读取，不产生运动）===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    import System

    def mkarr(vals):
        return System.Array[float]([float(x) for x in vals])

    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()

    # ---------- 通用：读 part 的世界矩阵 ----------
    def part_matrix(p):
        """
        读 part 的 4x4 矩阵（16 元素）。

        ★ 探针19 第一版用 `GetMatrix` 等方法名全部读不到（返回 None），
          但探针18 实测 `part.Position` **能读到 16 元素矩阵** ⇒ 用它。
        ★ 语义：`Position` 是**世界系**矩阵（工件实测平移 = 50198.94 mm，
          是世界系的大数值，不是基座系的 -387）。
        """
        for mn in ('Position', 'GetPosition', 'Matrix', 'GetMatrix'):
            try:
                v = getattr(p, mn)
                v = v() if callable(v) else v
                if v is not None:
                    out = [float(x) for x in v]
                    if len(out) >= 16:
                        return out
            except Exception:
                continue
        return None

    def mat4_rows(m, label=''):
        if not m or len(m) < 16:
            return
        rec('    %s' % (label or ''))
        for r in range(4):
            rec('      [%10.3f %10.3f %10.3f %10.3f]'
                % (m[r * 4 + 0], m[r * 4 + 1], m[r * 4 + 2], m[r * 4 + 3]))

    def trans_of(m):
        """从 4x4 取平移（按行主序 [12,13,14] / 列主序 [12,13,14] 都试）。"""
        if not m or len(m) < 16:
            return None
        return (m[12], m[13], m[14])

    # ================= A. 遍历场景，读所有 part 的位置 =================
    rec('=' * 72)
    rec('[A] 场景所有 part 的世界矩阵（递归）')
    rec('=' * 72)

    all_parts = []

    def walk(p, depth=0, path=''):
        if p is None or depth > 5:
            return
        try:
            nm = getattr(p, 'PartName', '?')
        except Exception:
            return
        full = path + '/' + nm
        try:
            m = part_matrix(p)
        except Exception:
            m = None
        rec('  %s%s' % ('  ' * depth, nm))
        if m:
            t = trans_of(m)
            rec('      平移 = [%10.3f, %10.3f, %10.3f]' % (t[0], t[1], t[2]))
            all_parts.append((full.strip('/'), nm, m, t))
        try:
            cnt = p.GetChildCount() if hasattr(p, 'GetChildCount') else 0
        except Exception:
            cnt = 0
        for i in range(cnt):
            try:
                walk(p.GetChild(i), depth + 1, full)
            except Exception:
                pass

    # 从场景根开始遍历：ObjectSet 只能按名找 ⇒ 先遍历已知根
    # 用工作台当根（探针17 实测工作台是顶层）
    roots = []
    for nm in (STATION, 'Conveyor_1', 'Conveyor_2', WORKPIECE, ROBOT):
        try:
            p = oset.FindPartByName(nm)
            if p is not None:
                roots.append(p)
        except Exception:
            pass
    seen = set()
    for r in roots:
        try:
            key = getattr(r, 'PartName', '?')
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        walk(r)

    # ================= B. 机器人基座/工具坐标系 =================
    rec('')
    rec('=' * 72)
    rec('[B] 机器人基座系 / 工具系 / 当前 TCP')
    rec('=' * 72)
    robot = None
    try:
        robot = oset.FindPartByName(ROBOT)
    except Exception:
        pass
    mgr = None
    base_mat = None
    tool_mat = None
    if robot is not None:
        try:
            for i in range(len(robot.ActionList)):
                a = robot.ActionList[i]
                if getattr(a, 'ActionType', '') == 'RobotManager':
                    mgr = a
        except Exception:
            pass
    if mgr is not None:
        rec('  RobotManager = %r' % getattr(mgr, 'ActionName', '?'))
        # 基座系
        for idx, label in ((0, 'Base_1'), (1, 'Base_2')):
            try:
                fr = mgr.GetRobotFrame('Base', idx)
                if fr is not None:
                    m = part_matrix(fr)
                    rec('  基座系 %s: PartName=%r' % (label, getattr(fr, 'PartName', '?')))
                    if m:
                        _t = trans_of(m)
                        rec('    平移 = [%10.3f, %10.3f, %10.3f]'
                            % (_t[0], _t[1], _t[2]))
                        mat4_rows(m)
                        if base_mat is None:
                            base_mat = m
            except Exception as e:
                rec('  GetRobotFrame(Base,%d) err: %s' % (idx, str(e)[:70]))
        # 工具系
        for idx in (0, 1):
            try:
                fr = mgr.GetRobotFrame('Tool', idx)
                if fr is not None:
                    m = part_matrix(fr)
                    rec('  工具系 Tool_%d: PartName=%r'
                        % (idx, getattr(fr, 'PartName', '?')))
                    if m:
                        _t = trans_of(m)
                        rec('    平移 = [%10.3f, %10.3f, %10.3f]'
                            % (_t[0], _t[1], _t[2]))
                        mat4_rows(m)
                        if tool_mat is None:
                            tool_mat = m
            except Exception as e:
                rec('  GetRobotFrame(Tool,%d) err: %s' % (idx, str(e)[:70]))

        # 当前 TCP
        try:
            j = [float(x) for x in mgr.GetJointsValue()]
            rec('  当前关节角 = %s' % ['%.3f' % v for v in j])
            from Lab3dCore.Lab3dPart.PartUtility import RobotUtil
            tcp = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j), None))
            rec('  当前 TCP(16) = %s' % ['%.3f' % float(x) for x in tcp])
            rec('  当前 TCP 平移 = [%.3f, %.3f, %.3f]' % (tcp[12], tcp[13], tcp[14]))
            TCP_CUR = tcp
        except Exception as e:
            rec('  读 TCP 失败: %s' % str(e)[:90])
            TCP_CUR = None
    else:
        rec('  !! 找不到 RobotManager')
        TCP_CUR = None

    # ================= C. 基座系与世界系的关系 =================
    rec('')
    rec('=' * 72)
    rec('[C] ★ 换算：世界坐标 → 基座系')
    rec('=' * 72)

    def to_base(m):
        """用基座系的逆变换把世界矩阵换算到基座系。"""
        if not m or not base_mat or len(m) < 16 or len(base_mat) < 16:
            return None
        # 基座系矩阵的逆（刚体变换：R^T, -R^T t）
        R = [[base_mat[r * 4 + c] for c in range(3)] for r in range(3)]
        t = [base_mat[12], base_mat[13], base_mat[14]]
        # R^T * (p - t)
        p = [m[12], m[13], m[14]]
        d = [p[i] - t[i] for i in range(3)]
        out = []
        for r in range(3):
            out.append(sum(R[c][r] * d[c] for c in range(3)))
        return out

    if base_mat is not None:
        rec('  基座系平移 = [%.3f, %.3f, %.3f]'
            % (base_mat[12], base_mat[13], base_mat[14]))
        mat4_rows(base_mat, '基座系 4x4:')
    rec('')
    rec('  part 名                 世界平移                       基座系平移')
    for full, nm, m, t in all_parts:
        b = to_base(m)
        bs = ('[%10.3f, %10.3f, %10.3f]' % (b[0], b[1], b[2])) \
            if b else '(算不出)'
        rec('  %-22s %s   %s'
            % (nm, '[%10.3f, %10.3f, %10.3f]' % (t[0], t[1], t[2]), bs))

    # ================= D. 关键结论 =================
    rec('')
    rec('=' * 72)
    rec('[D] ★ 关键结论（脚本该填什么）')
    rec('=' * 72)

    def find_part(nm):
        for full, n, m, t in all_parts:
            if n == nm:
                return full, m, t
        return None, None, None

    for nm, label in ((WORKPIECE, '工件（抓取点）'), (STATION, '工位（放置点）')):
        full, m, t = find_part(nm)
        if m is None:
            rec('  ★ %s：没找到' % label)
            continue
        b = to_base(m)
        rec('  ★ %s = %s' % (label, nm))
        rec('      世界平移 = [%10.3f, %10.3f, %10.3f]' % (t[0], t[1], t[2]))
        if b:
            rec('      基座系   = [%10.3f, %10.3f, %10.3f]'
                % (b[0], b[1], b[2]))
            rec('      ⇒ 脚本里 PICK_XYZ / PLACE_XYZ 应填这个**基座系**数值')

    if TCP_CUR is not None:
        rec('')
        rec('  ★ TCP 原位（当前）平移 = [%.3f, %.3f, %.3f]'
            % (TCP_CUR[12], TCP_CUR[13], TCP_CUR[14]))
        rec('      ⇒ 脚本里 TCP_HOME_Z 应填 **%.3f**（基座系高度）'
            % TCP_CUR[14])
        if base_mat is not None:
            # TCP 在基座系里的位置
            R = [[base_mat[r * 4 + c] for c in range(3)] for r in range(3)]
            t = [base_mat[12], base_mat[13], base_mat[14]]
            p = [TCP_CUR[12], TCP_CUR[13], TCP_CUR[14]]
            d = [p[i] - t[i] for i in range(3)]
            b = [sum(R[c][r] * d[c] for c in range(3)) for r in range(3)]
            rec('      TCP 原位在基座系 = [%.3f, %.3f, %.3f]'
                % (b[0], b[1], b[2]))
            rec('      ⇒ ★ 目标数组的 12/13/14 要填**基座系**的 X/Y/Z')

    rec('')
    rec('=== DONE ===')


main()
