# -*- coding: utf-8 -*-
r"""
探针 5：产线布局体检（**严格只读**，不产生任何运动）

【为什么需要这个】
用户搭了产线，问「合不合理」。光看截图判断不了 ——
得把**每个关键部件的世界坐标、基座系坐标、机器人可达性**都算出来。

要回答的问题：
1. 机器人基座在哪？工件在哪？工位在哪？传送带在哪？
2. **工件在机器人够得着的范围内吗？**（臂展 1.85m）
   —— 这是产线布局最要命的一条：
      传送带摆太远 ⇒ 机器人根本抓不到 ⇒ 产线不合理
3. 工件是**空悬**还是坐在传送带上？（Z 坐标）
   —— 空悬说明没配好，抓取时会穿模
4. 工位高度合不合适？（机器人能不能平放下去）
5. 抓取姿态（TCP 朝向）合不合适？
   —— TCP 的旋转部分决定工具是朝下还是朝上

【输出】
`D:\机器人大赛\probe_scene.txt`（UTF-8，可读中文）

【怎么用】
Sim IPT 里【文件】→【打开】→ 选本文件 →【启动】
"""
import sys

# ⚠️ `import clr` 必须在函数里（Sim IPT 注入模块）
OUT = r'D:\机器人大赛\probe_scene.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'
REACH = 1850.0        # IRB 2600-12/1.85 臂展 mm
BASE_X = -316.4002     # 探针3/4 实测的基座世界 X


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
        rec('  %-40s OK   %s'
            % (label, r if not isinstance(r, (list, tuple)) else fmt(r)))
        return True, r
    except Exception as e:
        rec('  %-40s ERR  %s: %s'
            % (label, type(e).__name__, str(e).split('\n')[0][:110]))
        return False, None


def transl(p):
    """取 16 元矩阵的平移部分。"""
    try:
        return [float(p[12]), float(p[13]), float(p[14])]
    except Exception:
        return None


def to_base(world, base):
    """世界系 → 基座系（基座只有 X 偏移，旋转为单位阵，已实测）。"""
    if world is None or base is None:
        return None
    return [world[0] - base[0], world[1] - base[1], world[2] - base[2]]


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
    rec('=== probe5: 产线布局体检（READ-ONLY）===')
    rec('')

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore

    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()
    robot = oset.FindPartByName(ROBOT)
    if robot is None:
        rec('!! 找不到机器人')
        return

    # ---- 1. 各部件世界坐标 ----
    rec('[1] 关键部件世界坐标 (mm)')
    rec('-' * 74)
    parts = {}
    for nm in ('工作台', 'Conveyor_1', 'Conveyor_2', 'Cuboid_1',
               'SensorCuboid_Conveyor', 'SensorCuboid_Conveyor_0', 'Sensor'):
        p = None
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is None:
            rec('  %-26s NOT FOUND' % nm)
            continue
        w = transl(p.GetPositionInWorld())
        parts[nm] = w
        rec('  %-26s %s' % (nm, fmt(w)))

    base = transl(robot.GetPositionInWorld())
    rec('  %-26s %s   ← 机器人基座' % (ROBOT, fmt(base)))
    rec('')
    rec('  机器人基座系 = 世界系 − 基座 = X 减 %.4f' % base[0])

    # ---- 2. 可达性 ----
    rec('')
    rec('[2] ★ 可达性检查（臂展 %.0f mm）' % REACH)
    rec('-' * 74)
    rec('  %-14s %-26s %-10s %s' % ('部件', '基座系坐标', '水平距', '判定'))
    reach_info = {}
    for nm in ('Cuboid_1', '工作台', 'Conveyor_1', 'Conveyor_2'):
        w = parts.get(nm)
        if w is None:
            continue
        b = to_base(w, base)
        import math
        r = math.sqrt(b[0] * b[0] + b[1] * b[1])
        ok = r < REACH
        reach_info[nm] = (b, r, ok)
        rec('  %-14s %-26s %-10.1f %s'
            % (nm, fmt(b), r, 'OK 可达' if ok else '!! 超出臂展'))

    # ---- 3. 抓取姿态检查 ----
    rec('')
    rec('[3] 抓取姿态（TCP 朝向）')
    rec('-' * 74)
    try:
        mgr = None
        for i in range(len(robot.ActionList)):
            a = robot.ActionList[i]
            try:
                if a.ActionType == 'RobotManager':
                    mgr = a
            except Exception:
                pass
        Common = Lab3dCore.Lab3dPart.Common
        RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
        rel = Common.GetCurrentToolRelFrame(mgr)
        rec('  参考系(GetCurrentToolRelFrame) = %s'
            % getattr(rel, 'PartName', '?'))
        frame = list(Common.GetTcpDragFrame(mgr, 'Tool_1', rel))
        rot = frame[0:12]
        pos = transl(frame)
        rec('  TCP 拖拽帧平移(基座系) = %s' % fmt(pos))
        rec('  旋转部分 = %s' % fmt(rot))
        # 4x4 矩阵的第三列 = 工具的 Z 轴（朝向）
        zx, zy, zz = rot[2], rot[6], rot[10]
        rec('  工具 Z 轴 = [%.3f, %.3f, %.3f]' % (zx, zy, zz))
        if zz < -0.7:
            rec('  ==> 工具**朝下**（-Z）✔ 适合从上往下抓')
        elif zz > 0.7:
            rec('  ==> 工具**朝上**（+Z）⚠ 抓取姿态需调整')
        else:
            rec('  ==> 工具接近水平 ⚠ 抓取姿态需调整')
        rec('  当前关节角 = %s' % fmt(list(mgr.GetJointsValue())))
    except Exception as e:
        rec('  ERR %s: %s' % (type(e).__name__, str(e)[:130]))

    # ---- 4. 合理性结论 ----
    rec('')
    rec('[4] 产线布局合理性小结')
    rec('-' * 74)
    issues = []

    wp = reach_info.get('Cuboid_1')
    if wp:
        b, r, ok = wp
        if not ok:
            issues.append(
                '工件水平距 %.0fmm **超出臂展 %.0fmm** ⇒ 机器人抓不到，'
                '必须把工件/传送带移近' % (r, REACH))
        elif r > REACH * 0.85:
            issues.append(
                '工件水平距 %.0fmm 已达臂展的 %.0f%% ⇒ 勉强够到但**姿态会很伸展**，'
                '建议再移近 100~200mm' % (r, r / REACH * 100))
    else:
        issues.append('找不到工件 Cuboid_1')

    st = reach_info.get('工作台')
    if st:
        b, r, ok = st
        if not ok:
            issues.append('工位水平距 %.0fmm **超出臂展**' % r)
    else:
        issues.append('找不到工位「工作台」')

    # 工件高度：应坐在传送带上，而不是空悬
    w = parts.get('Cuboid_1')
    if w is not None and abs(w[2]) < 1.0:
        issues.append(
            '工件 Z = %.1f（贴地）⇒ 需确认它**坐在传送带上**而不是浮空，'
            '否则抓取会穿模' % w[2])

    # 传送带与工件位置关系
    c1 = parts.get('Conveyor_1')
    c2 = parts.get('Conveyor_2')
    if c1 and c2:
        import math
        d = math.sqrt((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2)
        rec('  Conveyor_1 与 Conveyor_2 间距 = %.1f mm' % d)

    if issues:
        for it in issues:
            rec('  [!] %s' % it)
    else:
        rec('  [OK] 未发现明显的布局问题')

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
            try:
                f.write(b)
            except Exception:
                pass
        f.close()
    except Exception:
        pass


main()
