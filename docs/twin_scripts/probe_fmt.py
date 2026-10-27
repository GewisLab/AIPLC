# -*- coding: utf-8 -*-
r"""
探针 13：用**真实命令格式**试（命令 + 组件::动作 / 命令 + 参数）

【探针12 的结论（2026-10-27 15:48）】
    连 `simsetrootid JobRoot_0` 自己都报空引用 ⇒ **不是命令写法问题**
    ⇒ 是**命令总线的宿主（Sim IPT 主程序）没连上**。

★ 从 `Lab3dHcOLP.dll`（17.8MB，Lab3d↔hcOLP **桥接层**）里挖到
  **完整的命令格式** —— 命令后面跟的是**组件名::动作名**：
```
getcurrentbasepositioninworld   ActionManager_0::RobotManager_0
getcurrenttoolposition          ActionManager_0::RobotManager_0
getcurrentbaseandtoolframe      Base
getcurrentbaseandtoolframe      Tool
getmatrix                       Base 
getmatrix                       base Base
getmatrix                       model
addchild                        JobRoot
getcfginfo                      FitInfo / LeadInfo
```
⚠️ 而你的场景里机器人的 Action 名正是 **`RobotManager_0`**（探针9 实测），
   组件名 `IRB 2600-12/1.85` ⇒ 全名 `IRB 2600-12/1.85::RobotManager_0`
⚠️ `ActionManager_0` 是**默认动作管理器**的名字 ⇒ 可能是另一种寻址方式。

【本探针做什么】
A. 按「命令 + 组件::动作」格式试（多种组件名写法）
B. 按「命令 + 参数」格式试（Base / Tool / model / RobotManager_0 等）
C. 探查 `ConnectedNodeFactory` 有哪些方法（也许有 Connect/Register）
D. 试 `getManager()` 之外的入口（可能有多个 manager）

【输出】
`D:\机器人大赛\probe_fmt.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_fmt.txt'
R = []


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
    rec('=== probe13: 真实命令格式试探 ===')
    rec('')

    try:
        import clr
        clr.AddReferenceByPartialName('hcOLP')
        import hcOLP
        mgr = (hcOLP.hcJobCommunication
               .ConnectedNodeFactory.getManager())
        rec('命令总线装载成功 ✔')
    except Exception as e:
        rec('!! 命令总线装载失败: %s: %s'
            % (type(e).__name__, str(e)[:200]))
        return

    def send(cmd, quiet=False):
        try:
            r = mgr.SendMessage(cmd)
        except Exception as e:
            if not quiet:
                rec('  [ERR ] %-58s %s'
                    % (cmd, str(e).split('\n')[0][:44]))
            return ('ERR', None)
        if r is None or (isinstance(r, str) and not r.strip()):
            if not quiet:
                rec('  [null] %-58s' % cmd)
            return ('null', None)
        if not quiet:
            rec('  [OK  ] %-58s = %s' % (cmd, str(r)[:70]))
        return ('OK', r)

    # ================================================================ C
    rec('')
    rec('=' * 70)
    rec('[C] ConnectedNodeFactory 有哪些方法？（也许有 Connect/Register）')
    rec('=' * 70)
    try:
        cnf = hcOLP.hcJobCommunication.ConnectedNodeFactory
        rec('  ConnectedNodeFactory 类型 = %s' % cnf.GetType().FullName)
        names = []
        for n in dir(cnf):
            if n.startswith('_'):
                continue
            try:
                m = getattr(cnf, n)
                doc = ''
                try:
                    d = getattr(m, '__doc__', None)
                    if d:
                        doc = ' '.join(str(d).split())[:110]
                except Exception:
                    pass
                names.append('    %-26s %s' % (n, doc))
            except Exception:
                pass
        for x in names:
            rec(x)
    except Exception as e:
        rec('  err: %s: %s' % (type(e).__name__, str(e)[:110]))

    rec('')
    rec('  -- ConnectedNodeFactory 的静态属性/字段 --')
    try:
        import System
        for n in dir(cnf):
            if n.startswith('_'):
                continue
            try:
                v = getattr(cnf, n)
                if not callable(v):
                    rec('    %-26s = %r' % (n, str(v)[:70]))
            except Exception:
                pass
    except Exception as e:
        rec('  err: %s' % str(e)[:100])

    # ================================================================ D
    rec('')
    rec('=' * 70)
    rec('[D] manager 对象上有哪些方法？')
    rec('=' * 70)
    try:
        names = []
        for n in dir(mgr):
            if n.startswith('_'):
                continue
            try:
                m = getattr(mgr, n)
                doc = ''
                try:
                    d = getattr(m, '__doc__', None)
                    if d:
                        doc = ' '.join(str(d).split())[:110]
                except Exception:
                    pass
                names.append('    %-26s %s' % (n, doc))
            except Exception:
                pass
        for x in names:
            rec(x)
    except Exception as e:
        rec('  err: %s' % str(e)[:100])

    # ================================================================ A
    rec('')
    rec('=' * 70)
    rec('[A] 命令 + 组件::动作（多种组件名写法）')
    rec('=' * 70)
    comps = ('ActionManager_0::RobotManager_0',
             'IRB 2600-12/1.85::RobotManager_0',
             'IRB 2600-12/1.85::RobotManager',
             'RobotManager_0',
             'ActionManager_0')
    for cmd in ('getcurrenttoolposition', 'getcurrentbasepositioninworld'):
        for c in comps:
            send('%s %s' % (cmd, c))

    # ================================================================ B
    rec('')
    rec('=' * 70)
    rec('[B] 命令 + 参数（桥接层里出现过的真实参数）')
    rec('=' * 70)
    for cmd in ('getcurrentbaseandtoolframe Base',
                'getcurrentbaseandtoolframe Tool',
                'getcurrentbaseandtoolframe RobotManager_0',
                'getcurrentbaseandtoolframe IRB 2600-12/1.85::RobotManager_0',
                'getmatrix Base ',
                'getmatrix base Base',
                'getmatrix base RobotManager_0',
                'getmatrix model',
                'getmatrix model IRB 2600-12/1.85',
                'getcfginfo FitInfo',
                'getcfginfo LeadInfo',
                'getcurrentjoint Joint',
                'getcurrentjoint RobotManager_0',
                'getcurrentjoint IRB 2600-12/1.85::RobotManager_0',
                'getcurrentjoint Axis1',
                'addchild JobRoot',
                'getchildcount JobRoot',
                'simsetrootid JobRoot_0',
                'getcfginfo ShowPath',
                'getcfginfo ShowPoint'):
        send(cmd)

    # ================================================================ E
    rec('')
    rec('=' * 70)
    rec('[E] 直接调 Lab3dCore 里的对应能力（不经命令总线）')
    rec('=' * 70)
    rec('  命令总线走不通时，Lab3dCore 的直接 API 仍是退路 —— 这里对照读一下')
    try:
        import clr
        clr.AddReferenceByPartialName('Lab3dCore')
        import Lab3dCore
        W = Lab3dCore.Lab3dPart.World.CurrentWorld
        oset = W.GetObjectSet()
        robot = oset.FindPartByName('IRB 2600-12/1.85')
        rec('  机器人 = %r' % (robot,))
        mgr2 = None
        for i in range(len(robot.ActionList)):
            a = robot.ActionList[i]
            try:
                if a.ActionType == 'RobotManager':
                    mgr2 = a
                    rec('  动作[%d] %s (type=%s)'
                        % (i, a.ActionName, a.ActionType))
            except Exception:
                pass
        if mgr2 is not None:
            rec('  mgr.ActionName = %r' % (getattr(mgr2, 'ActionName', '?')))
            rec('  mgr.GetJointsValue() = %s'
                % list(mgr2.GetJointsValue()))
            # 这就是「组件::动作」里的动作名
            rec('  ⇒ 完整寻址串应为: '
                'IRB 2600-12/1.85::%s'
                % getattr(mgr2, 'ActionName', 'RobotManager_0'))
    except Exception as e:
        rec('  err: %s: %s' % (type(e).__name__, str(e)[:120]))

    rec('')
    rec('=== DONE ===')


main()
