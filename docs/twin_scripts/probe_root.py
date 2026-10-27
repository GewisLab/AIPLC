# -*- coding: utf-8 -*-
r"""
探针 12：用 `simsetrootid` **建立**命令总线上下文

【探针11 的结论（2026-10-27 15:43）】
    JobRootCreate()      -> <hcOLP.hcJobMemory.JobRootClass object at 0x6C>
    JobBaseCreate('JobRoot') -> **同一个对象 0x6C**
    getChildCount() = 0
    getSelection(Point/Path/Job/JobList) → count = 0
    getProperty(ModelName/HomeJointsValue/TCPValue/BaseValue) = None
    Params 不存在（当前节点不是 Point/Path/Job）
⇒ Job 树是**空的** —— 单纯 new 一个 JobRoot 对象没用。

★ 从 hcOLP.dll 里挖到**真正的入口命令**：
```
'simsetrootid JobRoot_0'     ← ★★★ 建立根节点！
'addchild JobRoot'
'getchild JobRoot 0'
'getchildcount JobRoot'
'select Single %select:Single:Path'
'selecteditems Path'
'setproperty %select:Single:JobList ModelPosition '
'viewJobList' / 'viewPath' / 'viewPoint'
'addchild %select:Single:JobList'
```
⇒ **`simsetrootid JobRoot_0`** 才是把命令总线接到场景作业树上的开关。

【本探针做什么】
A. `simsetrootid JobRoot_0` 之后，所有命令重试
B. 试 `simsetrootid` 的各种 id（JobRoot_0 / JobRoot / JobList_0）
C. 试 `getchildcount JobRoot` / `getchild JobRoot 0` 看树
D. 试 `addchild` / `select` 类命令
E. 试 `viewJobList` / `viewPath`（也许能触发 UI 侧建立）

【输出】
`D:\机器人大赛\probe_root.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_root.txt'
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
    rec('=== probe12: simsetrootid 建立命令总线上下文 ===')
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
                rec('  [ERR ] %-46s %s' % (cmd, str(e).split('\n')[0][:56]))
            return ('ERR', None)
        if r is None or (isinstance(r, str) and not r.strip()):
            if not quiet:
                rec('  [null] %-46s' % cmd)
            return ('null', None)
        if not quiet:
            rec('  [OK  ] %-46s = %s' % (cmd, str(r)[:80]))
        return ('OK', r)

    # ================================================================ 基线
    rec('')
    rec('[0] 基线（建立上下文之前）')
    for cmd in ('getcurrentjoint Joint', 'getmatrix base',
                'selectedcount JobList', 'getchildcount JobRoot'):
        send(cmd)

    # ================================================================ A
    rec('')
    rec('=' * 70)
    rec('[A] simsetrootid 各种 id，之后立刻重试')
    rec('=' * 70)
    for rid in ('JobRoot_0', 'JobRoot', 'JobList_0'):
        rec('')
        rec('  -- simsetrootid %s --' % rid)
        send('simsetrootid ' + rid)
        time.sleep(0.3)
        for cmd in ('getchildcount JobRoot',
                    'getchild JobRoot 0',
                    'getcurrentjoint Joint',
                    'getcurrentjointsvalue',
                    'getmatrix base',
                    'getmatrix tcp',
                    'selectedcount JobList',
                    'selectedcount Point',
                    'selectedcount Path',
                    'selectedcount Job',
                    'getproperty %select:Single:JobList ModelName'):
            send(cmd, quiet=False)

    # ================================================================ B
    rec('')
    rec('=' * 70)
    rec('[B] select / addchild / view 类命令')
    rec('=' * 70)
    for cmd in ('select Single %select:Single:Path',
                'select Single %select:Single:JobList',
                'selecteditems Path',
                'selecteditems JobList',
                'selecteditems Point',
                'addchild JobRoot',
                'addchild %select:Single:JobList',
                'viewJobList',
                'viewPath',
                'viewPoint',
                'getcfginfo ShowPath',
                'getcfginfo ShowPoint',
                'getchildcount %select:Single:JobList',
                'getchild %select:Single:JobList 0'):
        send(cmd)

    # ================================================================ C
    rec('')
    rec('=' * 70)
    rec('[C] 再试一遍关键读命令（上下文可能已建立）')
    rec('=' * 70)
    for cmd in ('getcurrentjoint Joint',
                'getcurrentjointsvalue',
                'getcurrentjointsvalue robot',
                'getmatrix base',
                'getmatrix tcp',
                'getmatrix base Base',
                'getmatrix tcp Flange',
                'getmatrix model',
                'getproperty %select:Single:JobList ModelName',
                'getselectrobotname',
                'getcurrmanager',
                'getallrobotmanagerparts',
                'getallrobotframe',
                'getallworkpieces',
                'getobjectpositionbyname',
                'getflange',
                'gethome'):
        send(cmd)

    # ================================================================ D
    rec('')
    rec('=' * 70)
    rec('[D] 模拟官方示例的完整流程（先 importlayout 再操作）')
    rec('=' * 70)
    try:
        import os
        p = os.path.join(os.getcwd(), 'PickPlaceScene.ttt')
        rec('  试 importlayout %s（存在=%s）'
            % (p, os.path.exists(p)))
        send('importlayout ' + p)
        time.sleep(0.5)
        for cmd in ('getchildcount JobRoot',
                    'selectedcount JobList',
                    'getproperty %select:Single:JobList ModelName'):
            send(cmd)
    except Exception as e:
        rec('  err: %s' % str(e)[:90])

    rec('')
    rec('=== DONE ===')


main()
