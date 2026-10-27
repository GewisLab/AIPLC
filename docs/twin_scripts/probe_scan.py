# -*- coding: utf-8 -*-
r"""
探针 10：命令总线**命令扫描** —— 找出哪些命令真能用

【背景与发现】
2026-10-27 15:22 探针9（probe_bus.py）结果：
    命令总线装载成功 ✔
    但**所有**命令都返回 null（未将对象引用设置到对象的实例）
⇒ 官方示例里的命令名（`getcurrentjoint robot` / `setcurrentjoint` /
   `getmatrix tcp Base` / `settcpposition FrameMode Base`）
   **与 DLL 里实际的命令串不一致**：
    DLL 里有的是：`getcurrentjoint Joint` / `getcurrentjoint now` /
                   `getmatrix base` / `getmatrix tcp` / `getmatrix tcp Flange` /
                   `getmatrix Base ` / `getmatrix base Base`
    而 `setcurrentjoint` **在任何 DLL 里都不存在** ⇒ 官方示例那条已废弃。

★ 从 Lab3dCore.dll 里扫出 **1085 条命令候选**，其中关键的有：
    movetojoints / reachjoints / reachtarget / setrobotjointsvalue /
    getcurrentjointsvalue / getflange / setflange / gethome / sethome /
    createsignal / setsignalparams / setsignalenable /
    startprogramsim / pausesim / resetprogramsim / ...

【本探针做什么】
**穷举扫描**：把候选命令按批次发给命令总线，看哪些**返回非 null**。
⇒ 直接得出「这台机器上真正可用的命令清单」，
   不用再猜官方示例的写法。

【输出】
`D:\机器人大赛\probe_scan.txt`

【怎么用】
Sim IPT 里【文件】->【打开】-> 选本文件 ->【启动】
"""
import sys
import time

OUT = r'D:\机器人大赛\probe_scan.txt'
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


# ---------------------------------------------------------------- 候选命令
# 分组：读关节 / 读矩阵 / 仿真开关 / 写关节 / 到位 / 信号 / 其它
CANDIDATES = [
    # ---- 读关节 ----
    ('读关节', 'getcurrentjoint Joint'),
    ('读关节', 'getcurrentjoint now'),
    ('读关节', 'getcurrentjoint a'),
    ('读关节', 'getcurrentjointsvalue'),
    ('读关节', 'getcurrentjointsvalue '),
    ('读关节', 'getcurrentjointsvalue robot'),
    ('读关节', 'getcurrentjoint robot'),
    ('读关节', 'getjointvalueswithconfig'),
    ('读关节', 'gethome'),
    ('读关节', 'getjointvaluewithoutmanager'),
    ('读关节', 'getexjointposition'),
    ('读关节', 'getcurrentexternaljointsvalue'),
    ('读关节', 'getexjointsnum'),
    ('读关节', 'getalljoints'),
    ('读关节', 'getjointlimit'),

    # ---- 读矩阵 ----
    ('读矩阵', 'getmatrix base'),
    ('读矩阵', 'getmatrix tcp'),
    ('读矩阵', 'getmatrix model'),
    ('读矩阵', 'getmatrix modelname'),
    ('读矩阵', 'getmatrix base Base'),
    ('读矩阵', 'getmatrix Base '),
    ('读矩阵', 'getmatrix tcp Flange'),
    ('读矩阵', 'getmatrix tcp Base'),
    ('读矩阵', 'getcurrentbasetoolframe'),
    ('读矩阵', 'getcurrentbasetoolframe2'),
    ('读矩阵', 'getcurrentbaseandtoolframe'),
    ('读矩阵', 'getobjectpositionbyname'),
    ('读矩阵', 'getpartobjectbyname'),
    ('读矩阵', 'getcpositioninworld'),
    ('读矩阵', 'getflange'),
    ('读矩阵', 'getflangeposinlastaxis'),
    ('读矩阵', 'getfifthjointinworldposition'),
    ('读矩阵', 'calflangeinrootwithjointsvalue'),
    ('读矩阵', 'getworkpiecepostion'),

    # ---- 仿真开关 ----
    ('仿真', 'startprogramsim'),
    ('仿真', 'pauseprogramsim'),
    ('仿真', 'resetprogramsim'),
    ('仿真', 'planningSimDebug'),
    ('仿真', 'getisrunning'),

    # ---- 选中 / 计数 / 属性 ----
    ('查询', 'selectedcount Point'),
    ('查询', 'selectedcount Path'),
    ('查询', 'selectedcount Job'),
    ('查询', 'selectedcount JobList'),
    ('查询', 'getproperty '),
    ('查询', 'getproperty'),
    ('查询', 'getproperty %select:Single:JobList ModelName'),
    ('查询', 'getproperty %Select:Single:JobList ModelName'),
    ('查询', 'getselectrobotname'),
    ('查询', 'getselectedrobot'),
    ('查询', 'getcurrmanager'),
    ('查询', 'getallrobotmanagerparts'),
    ('查询', 'getallrobotframe'),
    ('查询', 'getallworkpieces'),
    ('查询', 'getallsignalswithmodelname'),
    ('查询', 'getamodelallsignalnames'),
    ('查询', 'getamodelallsendsignal'),
    ('查询', 'getsignalparams'),
    ('查询', 'getsignalrecievepartnames'),
    ('查询', 'getpartname'),
    ('查询', 'getpartactionname'),
    ('查询', 'getconfig'),
    ('查询', 'getrobottype'),
    ('查询', 'getactiontype'),
    ('查询', 'getallactionmanager'),

    # ---- 写关节 / 到位（谨慎：会动）----
    ('写关节(会动)', 'setrobotjointsvalue'),
    ('写关节(会动)', 'setjointsvalue'),
    ('写关节(会动)', 'setjointvaluewithoutmanager'),
    ('写关节(会动)', 'setcurrentjoint'),
    ('到位(会动)', 'movetojoints'),
    ('到位(会动)', 'reachjoints'),
    ('到位(会动)', 'reachtarget'),
    ('到位(会动)', 'reachtargetinworld'),
    ('到位(会动)', 'reachtargettomodel'),
    ('到位(会动)', 'reachtargetwithjointstomodel'),
    ('到位(会动)', 'reachpoint'),
    ('到位(会动)', 'trustrobot'),
    ('到位(会动)', 'sethome'),
    ('到位(会动)', 'setflange'),
    ('到位(会动)', 'setflangeposition'),
    ('到位(会动)', 'setrobotframeposition'),
    ('到位(会动)', 'setcurrentrobotframe'),
    ('到位(会动)', 'setcurrentrobotframebyname'),
    ('到位(会动)', 'setexternaljoints'),
    ('到位(会动)', 'setmovejointvelpercent'),
    ('到位(会动)', 'setmultijointsvelpercent'),
    ('到位(会动)', 'movetojoints '),
    ('到位(会动)', 'settcpposition '),
    ('到位(会动)', 'setjointslockinfo'),
    ('到位(会动)', 'setjointlimit'),

    # ---- 信号 ----
    ('信号', 'createsignal'),
    ('信号', 'setsignalparams'),
    ('信号', 'setsignalenable'),
    ('信号', 'setsignalrecieveorsendname'),
    ('信号', 'setsignalrecieveparts'),
    ('信号', 'setsignalrecieveport'),
    ('信号', 'setsignalsentport'),
    ('信号', 'setusesignalname'),
    ('信号', 'renameboolsignaldo'),
    ('信号', 'getallsignalswithmodelname'),

    # ---- 其它 ----
    ('其它', 'importlayout '),
    ('其它', 'selectmv'),
    ('其它', 'openscene'),
    ('其它', 'loadscene'),
    ('其它', 'loadmodel'),
    ('其它', 'importmodel'),
    ('其它', 'getselectrobotname '),
    ('其它', 'isreachable'),
    ('其它', 'unreachable'),
]


def _body():
    rec('=== probe10: 命令总线命令扫描（找出真正可用的命令）===')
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

    ok_list = []
    null_list = []
    err_list = []

    for group, cmd in CANDIDATES:
        try:
            r = mgr.SendMessage(cmd)
        except Exception as e:
            err_list.append((group, cmd, str(e).split('\n')[0][:70]))
            rec('  [ERR ] %-14s %-46s %s'
                % (group, cmd, str(e).split('\n')[0][:60]))
            continue
        if r is None or (isinstance(r, str) and r.strip() == ''):
            null_list.append((group, cmd))
            rec('  [null] %-14s %-46s' % (group, cmd))
        else:
            txt = str(r)
            ok_list.append((group, cmd, txt))
            rec('  [OK  ] %-14s %-46s = %s'
                % (group, cmd, txt[:70]))

    rec('')
    rec('=' * 70)
    rec('汇总：有效 %d / 空 %d / 异常 %d' % (len(ok_list), len(null_list),
                                          len(err_list)))
    rec('=' * 70)
    if ok_list:
        rec('')
        rec('★★ 有效命令（能返回数据）：')
        for group, cmd, txt in ok_list:
            rec('   %-14s %-46s = %s' % (group, cmd, txt[:100]))

    rec('')
    rec('=== DONE ===')


main()
