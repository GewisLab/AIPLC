# -*- coding: utf-8 -*-
"""
驱动通道适配层 —— **优先走 hcOLP 命令总线**（官方示例的主力通道）

【为什么改成这个通道】
2026-10-27 14:29 实测：用 `Lab3dCore.RobotUtil.MoveTcpTarget` 驱动，
日志停在调用处 **13 分钟**，机器人没动 ⇒ 它**阻塞**了。

而静态分析（`docs/SimIPT能力清单.md`）发现：
官方示例 `hedrasimpath/settcpdiff.py` 与 `setjointdiff.py`
**完全不用 `rj`**（本机缺 HedraSim.dll），只用 `hcOLP` 命令总线：
    SendMessage("getcurrentjoint robot")
    SendMessage("setcurrentjoint [...]")
    SendMessage("getmatrix tcp Base")
    SendMessage("settcpposition FrameMode Base [...]")
⇒ **命令总线是官方被验证过的驱动路径**，且命令式、立即返回。

【两条通道的单位差异（关键）】
· `rj` 通道：矩阵平移是**米**（官方示例 `mat1[12] /= 1000`）
· `Lab3dCore` 通道：**毫米**（探针4 实测 Z=1460）
· `hcOLP` 命令总线：官方 `settcpdiff.py` 用 `Matrix6Value` 直接加差值，
  **不涉及 1000 换算** ⇒ 与场景单位一致（毫米）

【怎么用】
    from drive_channel import DriveChannel
    dc = DriveChannel()
    dc.read_joints()          # 读六关节
    dc.write_joints([...])     # 写六关节
    dc.get_tcp_matrix('Base') # 读 TCP 4x4
    dc.set_tcp_6d('Base', [x,y,z,rx,ry,rz])
"""
from __future__ import annotations


class DriveChannel(object):
    """
    Sim IPT 驱动通道适配器。

    优先：`hcOLP` 命令总线（官方示例路径，不需要 HedraSim.dll）
    降级：`Lab3dCore` 场景 API
    """

    def __init__(self, log=None):
        self.log = log or (lambda *a: None)
        self.hc = None            # hcOLP 的 manager
        self.hc_always = None     # hcOLP.hcOLPConst.AlwaysFunction
        self.lin = None           # hcOLP.hcMathBase.Linearity4f
        self.ok_bus = False       # 命令总线是否可用
        self._load_bus()

    # ------------------------------------------------------------ 通道装载
    def _load_bus(self):
        """装载 hcOLP 命令总线。"""
        try:
            import clr
            clr.AddReferenceByPartialName('hcOLP')
            import hcOLP
            import hcOLP.hcMathBase.Linearity4f as Linearity4f
            self.hc = (hcOLP.hcJobCommunication
                       .ConnectedNodeFactory.getManager())
            self.hc_always = hcOLP.hcOLPConst.AlwaysFunction
            self.lin = Linearity4f
            self.ok_bus = True
            self.log('  命令总线(hcOLP) 已装载 ✔')
        except Exception as e:
            self.log('  命令总线不可用: %s: %s'
                     % (type(e).__name__, str(e).split('\n')[0][:110]))
            self.ok_bus = False

    def send(self, cmd):
        """发一条命令，返回字符串。"""
        if not self.ok_bus:
            return None
        try:
            return self.hc.SendMessage(cmd)
        except Exception as e:
            self.log('    SendMessage(%r) err: %s'
                     % (cmd, str(e).split('\n')[0][:90]))
            return None

    # ------------------------------------------------------------ 读关节
    def read_joints(self):
        """读六关节角（度）。命令总线优先。"""
        if self.ok_bus:
            s = self.send('getcurrentjoint robot')
            if s:
                try:
                    arr = self.hc_always.StringToDoubleArray(s)
                    return [float(x) for x in arr]
                except Exception as e:
                    self.log('    解析关节角 err: %s' % str(e)[:80])
        return None

    # ------------------------------------------------------------ 写关节
    def write_joints(self, joints):
        """写六关节角（度）。命令总线优先。"""
        if self.ok_bus:
            try:
                s = self.hc_always.DoubleArrayToString(
                    [float(x) for x in joints])
                r = self.send('setcurrentjoint ' + s)
                return True
            except Exception as e:
                self.log('    setcurrentjoint err: %s' % str(e)[:90])
        return False

    # ------------------------------------------------------------ TCP 矩阵
    def get_tcp_matrix(self, mode='Base'):
        """读 TCP 的 4x4 矩阵（16 元素，基座系毫米）。"""
        if self.ok_bus:
            s = self.send('getmatrix tcp ' + mode)
            if s:
                try:
                    arr = self.hc_always.StringToDoubleArray(s)
                    return [float(x) for x in arr]
                except Exception as e:
                    self.log('    解析 TCP 矩阵 err: %s' % str(e)[:80])
        return None

    def get_tcp_6d(self, mode='Base'):
        """读 TCP 的 6 元表示（x,y,z,rx,ry,rz）。"""
        m = self.get_tcp_matrix(mode)
        if not m or len(m) < 12:
            return None
        try:
            mat = self.lin.LinearityObjectCreator.CreateMatrix4X4(m)
            v = mat.Matrix6Value
            return [float(x) for x in v]
        except Exception as e:
            self.log('    取 Matrix6Value err: %s' % str(e)[:80])
            # 退化：直接用平移
            if len(m) >= 16:
                return [m[12], m[13], m[14], 0.0, 0.0, 0.0]
        return None

    # ------------------------------------------------------------ TCP 定位
    def set_tcp_6d(self, mode, six):
        """
        把 TCP 设到 6 元目标（x,y,z,rx,ry,rz）。

        ⚠️ 官方 `settcpdiff.py` 的语义是「在**当前**基础上加差量」，
           不是「设定绝对值」。
           ⇒ 本方法先读当前值，再算出差量，最后发命令 —— 等价于绝对定位。
        """
        if not self.ok_bus:
            return False
        cur = self.get_tcp_6d(mode)
        if cur is None:
            self.log('    读不到当前 TCP，跳过定位')
            return False
        try:
            diff = [float(six[i]) - cur[i] for i in range(6)]
            s = self.hc_always.DoubleArrayToString(diff)
            r = self.send('settcpposition FrameMode ' + mode + ' ' + s)
            self.log('    settcpposition diff=%s -> %s'
                     % (['%.1f' % d for d in diff],
                        (str(r)[:60] if r else 'None')))
            return r is not None
        except Exception as e:
            self.log('    settcpposition err: %s' % str(e)[:100])
            return False

    # ------------------------------------------------------------ 诊断
    def probe(self):
        """把命令总线能做什么都试一遍，落盘用。"""
        out = []

        def w(s):
            out.append(str(s))

        w('=== 命令总线能力探测 ===')
        w('hcOLP 可用 = %s' % self.ok_bus)
        if not self.ok_bus:
            return out

        w('')
        w('[1] getcurrentjoint robot')
        s = self.send('getcurrentjoint robot')
        w('    原始返回 = %r' % (s if s is not None else None))
        j = self.read_joints()
        w('    解析后 = %s' % j)

        w('')
        w('[2] getmatrix tcp Base')
        for mode in ('Base', 'Tcp', 'Root'):
            s = self.send('getmatrix tcp ' + mode)
            w('    %-6s 原始 = %r' % (mode, (str(s)[:120] if s else s)))
            m = self.get_tcp_matrix(mode)
            if m:
                w('           16元 = %s' % ['%.3f' % x for x in m])
                w('           平移 = [%.3f, %.3f, %.3f]'
                  % (m[12], m[13], m[14]))
            six = self.get_tcp_6d(mode)
            w('           6元  = %s' % (['%.3f' % x for x in six]
                                      if six else None))

        w('')
        w('[3] selectedcount / getproperty')
        for c in ('selectedcount Point', 'selectedcount Path',
                  'selectedcount Job',
                  'getproperty %select:Single:JobList ModelName'):
            w('    %-46s = %r' % (c, self.send(c)))

        w('')
        w('[4] 探测 setcurrentjoint（写当前值，不改变状态）')
        if j:
            try:
                s = self.hc_always.DoubleArrayToString(j)
                r = self.send('setcurrentjoint ' + s)
                w('    setcurrentjoint（写回当前值）= %r' % (str(r)[:80]
                                                        if r else r))
                j2 = self.read_joints()
                w('    写后关节角 = %s' % j2)
            except Exception as e:
                w('    err: %s' % str(e)[:120])

        return out
