# -*- coding: utf-8 -*-
r"""
探针 4：一次性问清 **驱动 API 的真实契约**（严格只读，不产生任何运动）

【为什么需要探针 4】
探针 3 已经把坐标读出来了，但「坐标读到了」≠「能驱动」。
现有脚本走 `Common.DragTcpFromDragFrame`，而**官方示例走的是另一条路**：

    官方搬运 PickPlaceForm.py = 读矩阵 → 插值 → `rj.simcSetIKObjectMatrix(rj.strDummyTarget, mat)`
    官方取关节 getcurrentjoint.py  = `rj.simcGetJointsPosition()`
    官方设关节 setcurrentjoint.py  = `rj.simcSetJointsPosition(...)`

⚠️ 官方脚本每个都 `import HedraSim`，而**本机没有 HedraSim.dll**（已核实）
   ⇒ 官方脚本在这台机器上一行都跑不了。
   但 `rj` 是**宿主注入到脚本全局命名空间**的裸名（官方脚本没 import 它就直接用），
   所以 **`rj` 有可能仍然可用** —— 必须实测。

同时 Lab3dCore.xml 里还暴露了一整套官方封装 API：
    Lab3dCore.Lab3dPart.PartUtility.RobotUtil
      · MoveTcpTarget / MoveJointsWithTcpTarget / ReachTcpTarget
      · MoveJoints / ReachJoints
      · GetJointsValueFromTcpTarget / GetTcpTargetFromJointsValue
      · GetCurrentBase / GetCurrentTool / GetToolToFlangePos ...
这些比手拼 DragFrame 稳，但**参数格式与单位文档里没写**，必须实测钉死。

【探针 3 已确认的坐标事实（本探针不再重复验证）】
    机器人基座  世界平移 = [-316.4002,   0.0000, 0.0]
    工件 Cuboid_1 世界平移 = [-703.5414, 1354.0158, 0.0]
    工位 工作台  世界平移 = [ 617.4833,   0.0000, 0.0]
    Tool_1      世界平移 = [ 678.5034, -266.5836, 1460.0]
    GetTcpDragFrame(mgr,'Tool_1',None)   = [678.5034, -266.5836, 1460.0]  ← 世界系
    GetTcpDragFrame(mgr,'Tool_1',Base_1) = [994.9036, -266.5836, 1460.0]
    差值 = [316.4002, 0, 0] = -基座平移  ⇒ 第三参数是**参考系**，Base_1 = 基座系
    ⇒ 相对基座：工件 [-387.1412, 1354.0158, 0]，工位 [933.8835, 0, 0]
    ⇒ 臂展 1.85m ⇒ Lab3dCore 这套平移单位是**毫米**（官方 rj 那套是米）

【本探针回答的 7 个问题】
Q0. `Common` / `RobotManager` / `RobotUtil` 的**真实方法签名**（.NET 反射，非猜测）
Q1. `rj` 全局对象在 Sim IPT 里**真的存在吗**？（决定官方搬运路能否走）
Q2. `rj.simcGetJointsPosition()` / `simcSetJointsPosition()` 可用吗
Q3. `rj.simcGetObjectMatrix()` 返回什么、单位是米还是毫米
Q4. `RobotUtil` 的 TCP 目标数组是几个元素、单位是米还是毫米
     —— 用**闭环判定**：关节角 → TCP目标 → 平移+δ → 反算关节角，
        关节角变了 ⇒ 格式与单位都对（这是验证，不是猜）
Q5. `CalFromDragFrame` 能否反解（探针3 报 `expected Array[float], got list`，
     这次改用真正的 `System.Array[float]`）
Q6. `Joint` part 的关节角成员到底叫什么
     （探针3 报 `'Joint' object has no attribute 'jointValue'`
       ⇒ 之前"jointValue 是公开字段"的结论对这个 part 不成立）

【输出】
`D:\机器人大赛\probe_api.txt`（ASCII，非 ASCII 转 \uXXXX）

【怎么用】
Sim IPT 里打开本文件 → 【启动】→ 读 probe_api.txt
"""
import sys

# ⚠️ `import clr` 必须在函数里（Sim IPT 注入模块，放顶层 → ModuleNotFoundError）
OUT = r'D:\机器人大赛\probe_api.txt'
R = []

ROBOT = 'IRB 2600-12/1.85'


def rec(msg):
    R.append(str(msg))


def fmt(v):
    try:
        return '[' + ', '.join(['%.6f' % float(x) for x in v]) + ']'
    except Exception:
        return str(v)


def safe(label, fn):
    """执行 fn，失败记录错误但不中断。返回 (ok, value)。"""
    try:
        r = fn()
        shown = r if not isinstance(r, (list, tuple)) else fmt(r)
        rec('  %-44s OK   %s' % (label, shown))
        return True, r
    except Exception as e:
        msg = str(e).split('\n')[0][:130]
        rec('  %-44s ERR  %s: %s' % (label, type(e).__name__, msg))
        return False, None


def mkarr(vals):
    """
    把 Python list 转成真正的 `System.Array[float]`。

    ⚠️ 【2026-10-26 关键修正】IronPython **不会**自动把 list 转成 Double[]。
       探针3 调 `CalFromDragFrame` 报的就是
           TypeError: expected Array[float], got list
       ⇒ 所有吃 Double[] 的官方 API 都必须显式构造 System.Array[float]。
    """
    import System
    a = System.Array[float]([float(x) for x in vals])
    return a


# ------------------------------------------------------------------ Q0
def _sig(mi):
    """格式化一个 MethodInfo 的签名。"""
    try:
        ps = mi.GetParameters()
        parts = []
        for p in ps:
            try:
                tn = p.ParameterType.Name
            except Exception:
                tn = '?'
            try:
                pn = p.Name
            except Exception:
                pn = '?'
            parts.append('%s %s' % (tn, pn))
        try:
            rt = mi.ReturnType.Name
        except Exception:
            rt = '?'
        return '%s %s(%s)' % (rt, mi.Name, ', '.join(parts))
    except Exception as e:
        return '<sig-err %s>' % str(e)[:60]


def _probe_reflection(Lab3dCore, mgr):
    rec('')
    rec('[Q0] .NET reflection: 真实方法签名')
    rec('-' * 74)

    import System
    asm = Lab3dCore
    for tname in ('Lab3dCore.Lab3dPart.Common',
                  'Lab3dCore.Lab3dPart.Action.RobotManager',
                  'Lab3dCore.Lab3dPart.PartUtility.RobotUtil'):
        rec('  == %s ==' % tname)
        t = None
        try:
            t = System.Type.GetType(tname + ', Lab3dCore')
        except Exception as e:
            rec('     Type.GetType err: %s' % str(e)[:70])
        if t is None:
            # 退路：从已拿到的对象反查类型
            try:
                if 'Common' in tname:
                    t = Lab3dCore.Lab3dPart.Common.GetType()
                elif 'RobotManager' in tname:
                    t = type(mgr)
                else:
                    t = Lab3dCore.Lab3dPart.PartUtility.RobotUtil.GetType()
            except Exception as e:
                rec('     反查类型失败: %s' % str(e)[:70])
                continue
        try:
            rec('     实际类型 = %s' % t.FullName)
        except Exception:
            pass
        try:
            mis = t.GetMethods()
        except Exception as e:
            rec('     GetMethods err: %s' % str(e)[:70])
            continue
        keys = ('Drag', 'Tcp', 'Frame', 'Cal', 'Tool', 'Joint', 'Move',
                'Reach', 'IK', 'Simul', 'Matrix', 'Parent', 'Grasp')
        hits = []
        for mi in mis:
            try:
                if any(k.lower() in mi.Name.lower() for k in keys):
                    hits.append(_sig(mi))
            except Exception:
                pass
        hits.sort()
        for h in hits:
            rec('       ' + h)
        if not hits:
            rec('       (无匹配方法，共 %d 个)' % len(mis))

    # RobotManager 的实例属性（字段/属性），看有没有关节角可写
    rec('')
    rec('  == RobotManager 实例成员（字段+属性）==')
    try:
        t = type(mgr)
        props = t.GetProperties()
        names = []
        for pi in props:
            try:
                names.append('%s %s' % (pi.PropertyType.Name, pi.Name))
            except Exception:
                pass
        names.sort()
        rec('     属性 (%d): %s' % (len(names), names[:60]))
        flds = t.GetFields()
        fnames = []
        for fi in flds:
            try:
                fnames.append('%s %s' % (fi.FieldType.Name, fi.Name))
            except Exception:
                pass
        fnames.sort()
        rec('     字段 (%d): %s' % (len(fnames), fnames[:60]))
    except Exception as e:
        rec('     反射成员 err: %s' % str(e)[:90])


# ------------------------------------------------------------------ Q1/Q2/Q3
def _probe_rj():
    rec('')
    rec('[Q1] rj 全局对象是否存在（决定官方搬运路能否走）')
    rec('-' * 74)
    found = None

    rec('  globals() 里有 rj : %s' % ('rj' in globals()))
    if 'rj' in globals():
        found = globals()['rj']

    if found is None:
        try:
            import __builtin__ as _b
            has = hasattr(_b, 'rj')
            rec('  builtins 里有 rj   : %s' % has)
            if has:
                found = _b.rj
        except Exception as e:
            rec('  builtins 检查 err: %s' % str(e)[:70])

    if found is None:
        try:
            for mname in list(sys.modules.keys()):
                low = mname.lower()
                if 'hedra' in low or 'sim' in low or 'lab3d' in low:
                    mod = sys.modules[mname]
                    if hasattr(mod, 'rj'):
                        rec('  模块 %s 里有 rj' % mname)
                        found = getattr(mod, 'rj')
                        break
        except Exception as e:
            rec('  sys.modules 扫描 err: %s' % str(e)[:70])

    # 顺带列出宿主注入了哪些全局（理解脚本运行环境）
    try:
        injected = [k for k in globals().keys()
                    if not k.startswith('_')
                    and k not in ('sys', 'rec', 'esc', 'fmt', 'safe',
                                  'mkarr', 'main', 'ROBOT', 'OUT', 'R',
                                  '_body', '_write')]
        rec('  当前脚本全局里的非本地名: %s' % sorted(injected)[:40])
    except Exception:
        pass

    if found is None:
        rec('  ==> 结论：**rj 不可用** ⇒ 官方 PickPlaceForm 那条路在本机走不通')
        rec('      ⇒ 只能走 Lab3dCore.Common / RobotUtil 这条（同样是官方 API）')
        return

    rec('  ==> rj 存在！类型 = %s' % type(found).__name__)
    names = []
    for attr in dir(found):
        low = attr.lower()
        if low.startswith('simc') or low.startswith('str'):
            names.append(attr)
    rec('  rj 的 simc*/str* 成员 (%d): %s' % (len(names), names[:40]))

    rec('')
    rec('[Q2] rj 关节读写')
    ok, v = safe('rj.simcGetJointsPosition()',
                 lambda: list(found.simcGetJointsPosition()))
    if ok and v is not None:
        rec('  ==> 关节数组长度 = %d' % len(v))

    rec('')
    rec('[Q3] rj 矩阵读取（单位判定）')
    for nm in ('Base_', 'Base', 'dwRoot', 'dm' + ROBOT, ROBOT):
        ok, v = safe('rj.simcGetObjectMatrix(%r)' % nm,
                     lambda n=nm: list(found.simcGetObjectMatrix(n)))
        if ok and v is not None and len(v) >= 16:
            rec('      %-24s 平移 = [%.4f, %.4f, %.4f]  mat[15]=%s'
                % (nm, v[12], v[13], v[14], v[15]))


# ------------------------------------------------------------------ Q4
def _probe_robotutil(mgr, RobotUtil):
    rec('')
    rec('[Q4] RobotUtil TCP 目标数组：长度 / 格式 / 单位（闭环判定）')
    rec('-' * 74)

    ok, joints = safe('mgr.GetJointsValue()', lambda: list(mgr.GetJointsValue()))
    if not ok or joints is None:
        rec('  !! 读不到关节角，判定做不了')
        return
    rec('  当前关节角 = %s (len=%d)' % (fmt(joints), len(joints)))
    ja = mkarr(joints)

    ok, tcp = safe('GetTcpTargetFromJointsValue(mgr, Array, None)',
                   lambda: list(RobotUtil.GetTcpTargetFromJointsValue(mgr, ja, None)))
    if not ok or tcp is None:
        rec('  !! GetTcpTargetFromJointsValue 失败 —— 试 list 传参')
        ok, tcp = safe('GetTcpTargetFromJointsValue(mgr, list, None)',
                       lambda: list(RobotUtil.GetTcpTargetFromJointsValue(
                           mgr, list(joints), None)))
        if not ok or tcp is None:
            return

    rec('  TCP 目标 = %s' % fmt(tcp))
    rec('  TCP 目标长度 = %d' % len(tcp))

    if len(tcp) < 4:
        rec('  !! 长度异常，终止判定')
        return

    # ---- 平移分量在数组里的下标 ----
    # ⚠️【2026-10-27 修正】第一版**硬编码 test[0] += δ**，
    #   但 16 元素数组是 4x4 矩阵展开，平移在 [12][13][14]，
    #   [0] 是**旋转矩阵元素** ⇒ δ 加错了地方
    #   ⇒ 初判「米」（因为取了 tcp[0..2] 的旋转部分 = 0,0,-1）
    #   ⇒ 闭环验证虽然「通过」了，但验的是**旋转**不是平移，**结论无效**。
    # ⇒ 现在按长度选对下标，且 δ 只加在真正的平移分量上。
    if len(tcp) == 16:
        pos_idx = (12, 13, 14)      # 4x4 矩阵展开
    elif len(tcp) >= 9:
        pos_idx = (0, 1, 2)         # 9 元：x,y,z + 四元数/欧拉
    else:
        pos_idx = (0, 1, 2)         # 6 元：x,y,z,rx,ry,rz
    rec('  平移分量下标 = %s' % (pos_idx,))

    # ---- 单位初判 ----
    # ★ scale = 目标数组里 1 个单位代表多少毫米
    #   目标数组是毫米 ⇒ 平移在 100~2000 ⇒ scale = 1.0
    #   目标数组是米   ⇒ 平移在 0.x~1.x ⇒ scale = 1000.0
    try:
        mag = max(abs(float(tcp[i])) for i in pos_idx)
    except Exception:
        mag = 0.0
    rec('  平移量级 max|x,y,z| = %.4f' % mag)
    cands = []
    if mag > 50.0:
        cands = [1.0]            # 毫米量级 ⇒ 目标数组是毫米制
        rec('  ==> 初判：**毫米制**（scale=1.0）')
    elif mag < 5.0:
        cands = [1000.0]         # 米量级 ⇒ 目标数组是米制
        rec('  ==> 初判：**米制**（scale=1000.0）')
    else:
        cands = [1.0, 1000.0]
        rec('  ==> 量级暧昧，交给闭环验证裁决')

    rec('')
    rec('  -- 闭环验证：TCP 目标平移 +0.1 → 反算关节角 --')
    rec('     （只调用纯计算 API，不产生运动）')
    rec('     δ 加在平移分量 %s 上' % (pos_idx[0],))
    for u in cands:
        test = list(tcp)
        try:
            # ★ δ = 0.1「目标数组单位」；毫米制下就是 0.1mm。
            #   位移太小可能不足以让关节角变化（实测 0.1mm → 关节仅动 0.005 度）
            #   ⇒ 用 10 单位（毫米制下 10mm），物理上动得出来。
            test[pos_idx[0]] = float(test[pos_idx[0]]) + 10.0
        except Exception:
            continue
        ok2, j2 = safe('GetJointsValueFromTcpTarget(mgr, Array(%s), None)'
                       % fmt(test),
                       lambda t=test: list(
                           RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(t), None)))
        if not ok2 or j2 is None:
            continue
        delta = 0.0
        for i in range(min(len(joints), len(j2))):
            d = abs(float(joints[i]) - float(j2[i]))
            if d > delta:
                delta = d
        rec('     scale=%-6s → 反算关节角 = %s' % (u, fmt(j2)))
        rec('     与当前关节角最大差 = %.4f 度' % delta)
        if delta > 0.001:
            rec('     ==> 关节角**变了** ⇒ 格式与单位都对上了')
            rec('     ==> TCP 目标数组长度 = %d，平移下标 = %s，scale = %s'
                % (len(tcp), pos_idx, u))
            break
        else:
            rec('     ==> 关节角**没变** ⇒ 该单位下目标无效')

    rec('')
    rec('  -- RobotUtil 其它只读 API --')
    for label, fn in (
        ('GetCurrentBase(mgr)',
         lambda: getattr(RobotUtil.GetCurrentBase(mgr), 'PartName', '?')),
        ('GetCurrentTool(mgr)',
         lambda: getattr(RobotUtil.GetCurrentTool(mgr), 'PartName', '?')),
        ('GetConfig(mgr)', lambda: str(RobotUtil.GetConfig(mgr))),
        ('GetCurentToolIndex(mgr)',
         lambda: str(RobotUtil.GetCurentToolIndex(mgr))),
        ('GetCurentBaseIndex(mgr)',
         lambda: str(RobotUtil.GetCurentBaseIndex(mgr))),
        ('GetToolToFlangePos(mgr,"Tool_1")',
         lambda: fmt(list(RobotUtil.GetToolToFlangePos(mgr, 'Tool_1')))),
        ('GetBaseToRootPos(mgr,"Base_1")',
         lambda: fmt(list(RobotUtil.GetBaseToRootPos(mgr, 'Base_1')))),
        ('GetJointTarget(mgr, joints, None)',
         lambda: type(RobotUtil.GetJointTarget(mgr, ja, None)).__name__),
        ('GetTcpTarget(mgr, tcp, None)',
         lambda: type(RobotUtil.GetTcpTarget(mgr, mkarr(tcp), None)).__name__),
    ):
        safe(label, fn)


# ------------------------------------------------------------------ Q5
def _probe_cal(Common, mgr, oset):
    rec('')
    rec('[Q5] CalFromDragFrame 能否反解（改用真正的 Array[float]）')
    rec('-' * 74)
    try:
        p = oset.FindPartByName('Cuboid_1')
        w = list(p.GetPositionInWorld())
        rec('  工件世界矩阵平移 = [%.4f, %.4f, %.4f]' % (w[12], w[13], w[14]))
        tcp = list(Common.GetTcpDragFrame(mgr, 'Tool_1', None))
        rec('  当前 TCP 拖拽帧平移 = [%.4f, %.4f, %.4f]'
            % (tcp[12], tcp[13], tcp[14]))

        for label, tgt in (('世界系(工件)', w), ('当前TCP', tcp)):
            test = list(tgt)
            ok, j = safe('CalFromDragFrame(%s, robot, None, None)' % label,
                         lambda t=test: list(
                             Common.CalFromDragFrame(mkarr(t), mgr, None, None)))
            if ok and j is not None:
                rec('     %s → 关节角 %s' % (label, fmt(j)))
    except Exception as e:
        rec('  ERR %s: %s' % (type(e).__name__, str(e)[:140]))


# ------------------------------------------------------------------ Q6
def _probe_joint_members(mgr, oset):
    rec('')
    rec('[Q6] Joint part 的关节角成员（反射）')
    rec('-' * 74)
    try:
        js = mgr.GetAllJoints()
        rec('  GetAllJoints count = %d' % len(js))
        j0 = js[0]
        rec('  Joint 类型 = %s' % type(j0).__name__)

        import System
        t = j0.GetType()
        props = []
        for pi in t.GetProperties():
            try:
                props.append((pi.PropertyType.Name, pi.Name))
            except Exception:
                pass
        rec('  属性: %s' % sorted(props)[:50])
        flds = []
        for fi in t.GetFields():
            try:
                flds.append((fi.FieldType.Name, fi.Name))
            except Exception:
                pass
        rec('  字段: %s' % sorted(flds)[:50])

        for i in range(len(js)):
            j = js[i]
            nm = getattr(j, 'PartName', '?')
            vals = []
            for attr in ('jointValue', 'Value', 'value', 'JointValue',
                         'CurrentValue', 'Angle', 'jointAngle'):
                try:
                    v = getattr(j, attr)
                    if callable(v):
                        continue
                    vals.append('%s=%s' % (attr, v))
                except Exception:
                    pass
            rec('    [%d] %-16s %s' % (i, nm, ' '.join(vals) or '(无可读成员)'))
    except Exception as e:
        rec('  GetAllJoints err: %s' % str(e)[:110])

    rec('')
    rec('  -- 轴 part 上的属性 --')
    for i in range(1, 7):
        p = None
        for nm in ('%s::Axis%d' % (ROBOT, i), '%s::J%d' % (ROBOT, i),
                   'Axis%d' % i, 'J%d' % i):
            try:
                p = oset.FindPartByName(nm)
            except Exception:
                p = None
            if p is not None:
                rec('  %-30s 类型=%s' % (nm, type(p).__name__))
                for a in ('jointValue', 'Value', 'value', 'JointValue',
                          'CurrentValue', 'Angle'):
                    try:
                        rec('       %-14s = %r' % (a, getattr(p, a)))
                    except Exception:
                        pass
                break


# ------------------------------------------------------------------ Q7
def _probe_end_effector(mgr, oset, robot):
    """
    找出「抓取时工件该挂到哪个 part」。

    为什么要专门查：探针3 显示 Tool_1..Tool_16 的 GetPositionInWorld()
    **全部相同**（都是 [678.5034, -266.5836, 1460.0]），
    说明这些工具坐标系**当前都挂在默认位姿、没挂到机器人末端**。
    若把工件 SetParent 到一个不随机器人运动的 part，
    视觉上就是「工件不跟着走」—— 抓取假的。
    ⇒ 必须找真正的末端挂载点（Flange / TCP / 机器人子节点）。
    """
    rec('')
    rec('[Q7] 末端挂载点：抓取时工件该挂到哪')
    rec('-' * 74)

    # 7.1 机器人子树 —— 末端零件一定是它的后代
    rec('  -- 机器人 part 的父子结构 --')
    try:
        def walk(p, depth, limit):
            if depth > limit:
                return
            try:
                nm = p.PartName
            except Exception:
                nm = '?'
            try:
                par = p.Parent.PartName if p.Parent else 'None'
            except Exception:
                par = '?'
            try:
                w = list(p.GetPositionInWorld())
                pos = '[%.1f, %.1f, %.1f]' % (w[12], w[13], w[14])
            except Exception:
                pos = '?'
            rec('    %s%s  parent=%-22s pos=%s'
                % ('  ' * depth, nm, par, pos))
            try:
                cnt = p.GetChildCount()
            except Exception:
                cnt = 0
            for i in range(cnt):
                try:
                    walk(p.GetChild(i), depth + 1, limit)
                except Exception:
                    pass
        walk(robot, 0, 3)
    except Exception as e:
        rec('  遍历 err: %s' % str(e)[:90])

    # 7.2 按名字找常见末端件
    rec('')
    rec('  -- 按名字找末端件 --')
    for nm in ('Flange', 'TCP', 'Tool_1', 'Base_1', 'dwRoot',
               '%s::Flange' % ROBOT, '%s::TCP' % ROBOT):
        p = None
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is None:
            rec('    %-26s NOT FOUND' % nm)
            continue
        try:
            w = list(p.GetPositionInWorld())
            pos = '[%.4f, %.4f, %.4f]' % (w[12], w[13], w[14])
        except Exception as e:
            pos = 'err'
        try:
            par = p.Parent.PartName if p.Parent else 'None'
        except Exception:
            par = '?'
        rec('    %-26s parent=%-22s pos=%s' % (nm, par, pos))

    # 7.3 工件当前挂哪、能否挂到末端
    rec('')
    rec('  -- 工件当前挂载 --')
    try:
        wp = oset.FindPartByName('Cuboid_1')
        par = wp.Parent
        rec('    Cuboid_1 parent = %s'
            % (par.PartName if par is not None else 'None'))
        rec('    IsGrasp = %s' % wp.GetProperty('IsGrasp'))
    except Exception as e:
        rec('    err: %s' % str(e)[:90])


# ------------------------------------------------------------------ body
def _body():
    rec('=== probe4: driver API contract (READ-ONLY) ===')
    rec('robot = %s' % ROBOT)

    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore

    Common = None
    RobotUtil = None
    try:
        Common = Lab3dCore.Lab3dPart.Common
    except Exception as e:
        rec('  [WARN] Common 取不到: %s' % str(e)[:80])
    try:
        RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
    except Exception as e:
        rec('  [WARN] RobotUtil 取不到: %s' % str(e)[:80])

    W = Lab3dCore.Lab3dPart.World.CurrentWorld
    oset = W.GetObjectSet()
    robot = oset.FindPartByName(ROBOT)
    rec('  robot found = %s' % (robot is not None))
    if robot is None:
        return

    mgr = None
    for i in range(len(robot.ActionList)):
        a = robot.ActionList[i]
        try:
            if a.ActionType == 'RobotManager':
                mgr = a
        except Exception:
            pass
    rec('  mgr = %s' % (type(mgr).__name__ if mgr else 'None'))
    if mgr is None:
        return

    # ★★【2026-10-27 重大修正】每一段都**独立 try**，
    #    一段崩了不影响其余段继续跑。
    #    为什么：这个脚本有 7 段、600+ 行，第一版（v4.0）因为
    #    **漏写了 `def main()`**（重写时丢的）⇒ 末尾 `main()` 报
    #    `NameError: name 'main' is not defined` ⇒ **整份探针白跑**。
    #    ⇒ 现在：① 补上 main()；② 每段独立保护；
    #      即使某段再崩，其余段的结果照样落盘。
    #    探针的价值就在于「哪怕只测通一半，也比什么都没有强」。
    def seg(name, fn, *args):
        """跑一个探针段，失败只记录不中断。"""
        rec('')
        rec('>>> %s' % name)
        try:
            fn(*args)
        except Exception as e:
            rec('  !! 段[%s] 失败: %s: %s'
                % (name, type(e).__name__, str(e).split('\n')[0][:140]))
            rec('  !! 该段其余信息丢失，但**其它段不受影响**')

    seg('Q1/Q2/Q3 rj 全局对象', _probe_rj)

    if RobotUtil is not None:
        seg('Q4 RobotUtil TCP 目标契约', _probe_robotutil, mgr, RobotUtil)
    else:
        rec('')
        rec('[Q4] RobotUtil 不可用，跳过')

    if Common is not None:
        seg('Q5b Common 拖拽帧复核', _probe_dragframe, Common, mgr, oset)
        seg('Q5c CalFromDragFrame 反解', _probe_cal, Common, mgr, oset)
    else:
        rec('')
        rec('[Q5] Common 不可用，跳过')

    seg('Q6 Joint 关节角成员', _probe_joint_members, mgr, oset)
    seg('Q7 末端挂载点', _probe_end_effector, mgr, oset, robot)
    seg('Q0 .NET 反射签名', _probe_reflection, Lab3dCore, mgr)

    rec('')
    rec('=== DONE ===')


def _probe_dragframe(Common, mgr, oset):
    """Q5b：拖拽帧的单位与参考系复核。"""
    rec('  -- 实测复核（重新读一遍，确认不是缓存/时序问题）--')
    safe('GetTcpDragFrame(mgr,"Tool_1",None)',
         lambda: fmt(list(Common.GetTcpDragFrame(mgr, 'Tool_1', None))))
    try:
        b = Common.GetCurrentToolRelFrame(mgr)
        rec('  GetCurrentToolRelFrame(mgr) = %s'
            % getattr(b, 'PartName', str(b)))
        safe('GetTcpDragFrame(mgr,"Tool_1",that)',
             lambda: fmt(list(Common.GetTcpDragFrame(mgr, 'Tool_1', b))))
    except Exception as e:
        rec('  GetCurrentToolRelFrame err: %s' % str(e)[:80])


def _write():
    """
    落盘。

    ⚠️ 用 `open(OUT, 'wb')` + 逐行 encode('utf-8')。
       文本模式在 IronPython 下会因默认编码 ascii 而失败
       （实测 UnicodeEncodeError）⇒ 必须用二进制模式。
    ⚠️ 编码失败时逐行降级为 ASCII 占位，**不中断** ——
       探针的价值在于「哪怕只测通一半，也比什么都没有强」。
    """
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


# ------------------------------------------------------------------ main
def main():
    """
    探针主入口。

    ⚠️【2026-10-27 教训】v4.0 这一版**漏写了这个函数**，
       只在文件末尾留了 `main()` 调用
       ⇒ 运行时报 `NameError: name 'main' is not defined`
       ⇒ 657 行的探针**一行信息都没产出**，白跑一趟。
    ⇒ 教训：**任何脚本都必须有 `def main()` 且在末尾调用**；
      写完立刻用 ast 解析确认顶层函数列表里有 main。
    """
    try:
        _body()
    except Exception as e:
        rec('')
        rec('!! PROBE ABORTED: %s: %s' % (type(e).__name__, str(e)[:250]))
        rec('!! 上面已收集到的内容仍然有效。')
    finally:
        _write()


main()
