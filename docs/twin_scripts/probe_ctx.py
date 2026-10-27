# -*- coding: utf-8 -*-
r"""
探针 11：命令总线的**上下文**与**参数格式**

【探针10 的结论（2026-10-27 15:38）】
    汇总：有效 0 / 空 83 / 异常 25
★ **异常 vs 空，本身就是信息**：
    · [ERR ] = 命令**被识别了**，但内部空引用 ⇒ **命令名正确**，缺上下文/参数
    · [null] = 命令**根本没被识别**（无处理器）⇒ 命令名不对
⇒ 真实存在的命令（ERR 那批）：
      getcurrentjoint Joint / now / a
      getcurrentjointsvalue / getcurrentjointsvalue robot
      getmatrix base / tcp / model / modelname / base Base / Base / tcp Flange / tcp Base
      selectedcount Point / Path / Job / JobList
      getproperty / getproperty %select:Single:JobList ModelName

【为什么空引用】
这些命令要**作业（Job）上下文**。
官方示例全挂在 Point/Path/Job 节点上，参数由 `Params[0]` 传入。
而我们在 **ScriptAction** 节点里跑 ⇒ 没有 Job 上下文 ⇒ 空引用。

【官方线索】
`startsim.py` 里出现：
    hcOLP.hcJob.hcJobFactory.JobRootCreate()
    hcOLP.hcJob.hcJobFactory.JobBaseCreate('JobRoot')
    hcOLP.hcJob.hcJobFactory.PathCreate(id)
⇒ **JobRootCreate() 很可能就是建立上下文的入口**。

【本探针做什么】
A. 试各种「带参数」的写法（关节名 / part 名）
B. 用 `JobRootCreate()` / `JobBaseCreate('JobRoot')` 建上下文后重试
C. 看 `Params` 在 ScriptAction 里是什么
D. 试 `getSelection` 系列

【输出】
`D:\机器人大赛\probe_ctx.txt`
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_ctx.txt'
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
    rec('=== probe11: 命令总线上下文与参数格式 ===')
    rec('')

    try:
        import clr
        clr.AddReferenceByPartialName('hcOLP')
        import hcOLP
        import hcOLP.hcMathBase.Linearity4f as Linearity4f
        mgr = (hcOLP.hcJobCommunication
               .ConnectedNodeFactory.getManager())
        rec('命令总线装载成功 ✔')
    except Exception as e:
        rec('!! 命令总线装载失败: %s: %s'
            % (type(e).__name__, str(e)[:200]))
        return

    Always = hcOLP.hcOLPConst.AlwaysFunction

    def send(cmd, tag=''):
        try:
            r = mgr.SendMessage(cmd)
        except Exception as e:
            rec('  [ERR ] %-52s %s' % (cmd, str(e).split('\n')[0][:60]))
            return ('ERR', None)
        if r is None or (isinstance(r, str) and not r.strip()):
            rec('  [null] %-52s' % cmd)
            return ('null', None)
        rec('  [OK  ] %-52s = %s' % (cmd, str(r)[:90]))
        return ('OK', r)

    # ================================================================ A
    rec('')
    rec('=' * 70)
    rec('[A] 带参数的写法（关节名 / part 名）')
    rec('=' * 70)
    for cmd in ('getcurrentjoint Axis1',
                'getcurrentjoint Axis2',
                'getcurrentjoint IRB 2600-12/1.85::Axis1',
                'getcurrentjoint IRB 2600-12/1.85',
                'getcurrentjoint robot',
                'getcurrentjoint Robot',
                'getcurrentjointsvalue IRB 2600-12/1.85',
                'getmatrix IRB 2600-12/1.85',
                'getmatrix Axis1',
                'getmatrix Tool_1',
                'getmatrix Base_1',
                'getproperty %select:Single:JobList ModelName'):
        send(cmd)

    # ================================================================ B
    rec('')
    rec('=' * 70)
    rec('[B] 建立作业上下文（JobRootCreate / JobBaseCreate）')
    rec('=' * 70)
    job = None
    try:
        job = hcOLP.hcJob.hcJobFactory.JobRootCreate()
        rec('  JobRootCreate() -> %r' % (job,))
    except Exception as e:
        rec('  JobRootCreate() err: %s: %s'
            % (type(e).__name__, str(e).split('\n')[0][:100]))
    try:
        job2 = hcOLP.hcJob.hcJobFactory.JobBaseCreate('JobRoot')
        rec('  JobBaseCreate("JobRoot") -> %r' % (job2,))
    except Exception as e:
        rec('  JobBaseCreate err: %s: %s'
            % (type(e).__name__, str(e).split('\n')[0][:100]))

    # 有上下文后重试
    rec('')
    rec('  -- 建立上下文后重试 --')
    for cmd in ('getcurrentjoint Joint',
                'getcurrentjointsvalue',
                'getmatrix base',
                'getmatrix tcp',
                'selectedcount Point',
                'selectedcount Path',
                'selectedcount Job',
                'selectedcount JobList',
                'getproperty',
                'getproperty %select:Single:JobList ModelName',
                'getselectrobotname',
                'getcurrmanager'):
        send(cmd)

    # ================================================================ C
    rec('')
    rec('=' * 70)
    rec('[C] Job 对象上的读取（getSelection / getProperty / getChildCount）')
    rec('=' * 70)
    for label, obj in (('JobRootCreate', job), ('JobBaseCreate', job2)):
        if obj is None:
            continue
        rec('  -- %s --' % label)
        for sel in ('Point', 'Path', 'Job', 'JobList'):
            try:
                g = obj.getSelection(sel)
                n = 0
                try:
                    n = g.GetCount()
                except Exception:
                    try:
                        n = g.Count
                    except Exception:
                        n = -1
                rec('    getSelection(%-8s) -> %r  count=%s'
                    % (sel, str(g)[:50], n))
                try:
                    if n and n > 0:
                        it = g.GetItem(0)
                        rec('       GetItem(0) = %r' % (str(it)[:60],))
                        try:
                            rec('       .getID()   = %r' % (it.getID(),))
                        except Exception as e:
                            rec('       .getID() err: %s' % str(e)[:60])
                except Exception as e:
                    rec('       取 item err: %s' % str(e)[:70])
            except Exception as e:
                rec('    getSelection(%-8s) err: %s'
                    % (sel, str(e).split('\n')[0][:70]))
        try:
            rec('    getChildCount() = %r' % (obj.getChildCount(),))
        except Exception as e:
            rec('    getChildCount err: %s' % str(e)[:70])
        for prop in ('ModelName', 'HomeJointsValue', 'TCPValue', 'BaseValue'):
            try:
                rec('    getProperty(%-16s) = %r'
                    % (prop, str(obj.getProperty(prop))[:50]))
            except Exception as e:
                rec('    getProperty(%-16s) err: %s'
                    % (prop, str(e).split('\n')[0][:60]))

    # ================================================================ D
    rec('')
    rec('=' * 70)
    rec('[D] Params 与脚本宿主信息')
    rec('=' * 70)
    try:
        rec('  Params = %r' % (Params,))          # noqa: F821
    except NameError:
        rec('  Params 不存在（当前节点不是 Point/Path/Job）')
    except Exception as e:
        rec('  Params err: %s' % str(e)[:80])
    for name in ('__name__', '__doc__'):
        try:
            rec('  %s = %r' % (name, globals().get(name)))
        except Exception:
            pass
    try:
        rec('  sys.argv = %r' % (sys.argv,))
    except Exception:
        pass
    try:
        rec('  当前目录 = %s' % __import__('os').getcwd())
    except Exception:
        pass

    # ================================================================ E
    rec('')
    rec('=' * 70)
    rec('[E] 场景加载类命令（也许能建立上下文）')
    rec('=' * 70)
    for cmd in ('importlayout',
                'openscene',
                'loadscene',
                'getmainframeinfo',
                'setmainframeinfo',
                'robotinfo',
                'getrobotsetinfo'):
        send(cmd)

    rec('')
    rec('=== DONE ===')


main()
