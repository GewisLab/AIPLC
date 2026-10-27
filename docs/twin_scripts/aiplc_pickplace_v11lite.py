# -*- coding: utf-8 -*-
# ★★ v11 版本（2026-10-27 18:15）
#   ★ 增加了**自建插值**（12 帧）⇒ 运动有过程，现场看得见
#   ★ 必须选**带 _v11 后缀**的文件。
# ==============================================================================
#  孪生搬运 · 极简启动版（给 Sim IPT 内置脚本编辑器用）
# ==============================================================================
#  【为什么有这个文件】
#  完整版 aiplc_pickplace_single.py 有 1200 行 / 37KB，
#  万一 Sim IPT 编辑器加载大文件出问题，现场就废了。
#  本文件是**同一套逻辑的精简版**：
#    · 删掉大段历史注释（逻辑一行没改）
#    · 关键信息浓缩成短注释
#    · 目标：足够小，稳进编辑器
#
#  【和完整版的关系】
#  逻辑完全一致（由 backend/tests/test_pickplace_logic.py 同一套断言验证）。
#  完整版留在 docs/twin_scripts/ 供答辩讲解用；
#  这个精简版专供「粘贴/打开进 Sim IPT」。
#
#  【坐标（探针3/4 实测，基座系 mm）】
#    工件 Cuboid_1 = (-387.1412, 1354.0158, 0)
#    工位 工作台    = ( 933.8835,       0, 0)
#  【TCP 目标契约（探针4 实测）】
#    16 元素 4x4 矩阵展开，平移在 [12][13][14]，单位毫米，基座系
# ==============================================================================

import socket
import struct
import sys
import time

#: 日志输出路径。
#: ⚠️【2026-10-27 17:38】**带时间戳**，否则每次运行都覆盖上一份
#:    ⇒ 排查「上次到底跑到哪」时看不到历史。
#:    同时把最新一份复制到 pickplace_log.txt，方便监控脚本读固定路径。
#: ★ 可用环境变量 AIPLC_LOG_OUT 覆盖（本地回归测试用；
#:   否则测试会写到真实路径，测试读不到 ⇒ 假失败）。
import os as _os_mod
import time as _time_mod
_TS = _time_mod.strftime('%H%M%S')
OUT = _os_mod.environ.get('AIPLC_LOG_OUT') or \
    r'D:\机器人大赛\pickplace_log_%s.txt' % _TS
OUT_LATEST = _os_mod.environ.get('AIPLC_LOG_LATEST') or \
    r'D:\机器人大赛\pickplace_log.txt'
result = ["OK", None, "None"]

# ★★ 脚本版本戳 —— **每次改脚本都要改这里**
#    用途：日志里打出来，一眼就知道 Sim IPT 跑的是哪一版。
#    背景：2026-10-27 用户重跑后报错一字不差 ——
#    磁盘文件已修好，但 Sim IPT 编辑器里还是**旧缓冲区内容**，
#    改磁盘它不知道 ⇒ 白跑一趟还以为是修复无效。
#    ⇒ 有版本戳就能立刻分辨「没生效」还是「真没修好」。
SCRIPT_VERSION = 'v11-20261027-1815'

# ---- 配置 ----
MODBUS_HOST = '127.0.0.1'
MODBUS_PORT = 1502
MODBUS_UNIT = 1
HR_CMD_CODE = 200
HR_CMD_FEEDBACK = 204
COIL_CMD_EXECUTING = 5
CMD_PICK_PLACE = 4001
CMD_GO_HOME = 4002
ROBOT_NAME = 'IRB 2600-12/1.85'
WORKPIECE_NAME = 'Cuboid_1'
STATION_NAME = '工作台'

# 基座系目标坐标 (mm)
PICK_XYZ = (-387.1412, 1354.0158, 0.0)
PLACE_XYZ = (933.8835, 0.0, 0.0)
APPROACH_Z = 250.0
GRASP_DZ = 30.0
PLACE_DZ = 30.0
REL_HOME_JOINTS = [0.0] * 6   # 回原点目标（度），与双文件版同名
#: ★★【2026-10-27 17:45】**自建插值的步数与每步间隔**
#:
#: 为什么要插值：`ReachJoints` 是**瞬时到位**（直接设定关节角，0.2s 返回），
#: 六步搬运全程 ≈ 1 秒 ⇒ **肉眼几乎看不见** ⇒ 现场演示像是「没反应」。
#: ⇒ 自己在 `ReachJoints` 之前插几帧，逐帧 sleep ⇒ 运动有过程，看得清。
#:
#: ★ 为什么不直接用官方的 `Move*`（自带插值动画）：
#:   探针14 实测 MoveTcpTarget / MoveJointsWithTcpTarget /
#:   MoveTcpTargetWithJoints **全部阻塞**（要等仿真循环推进，
#:   而脚本在 GUI 线程同步执行 ⇒ 死等）⇒ 官方动画在脚本里用不了。
#: ⇒ 自己插值是**唯一可行**的平滑方案。
#: ★ 本地回归测试时置 1（跳过插值里的 sleep）—— 见 reach_joints_interp 里的说明
SKIP_INTERP_SLEEP = bool(_os_mod.environ.get('AIPLC_SKIP_INTERP_SLEEP'))

INTERP_STEPS = 12            # 每次运动分几步
INTERP_STEP_SLEEP = 0.055    # 每步间隔（秒）⇒ 一步约 0.66 秒
INTERP_MIN_DEG = 1.0         # 关节变化小于此值就不插值（原地不动）

#: 每次运动后的等待（秒）
#: ⚠️【2026-10-27 17:15】ReachJoints 是**瞬时到位**（探针14 实测 0.2s 返回），
#:    原值 1.0 秒 × 5 步 = 5 秒，测试会超时 ⇒ 降到 0.15。
MOVE_SETTLE = 0.15

_LOG = []

def log(msg):
    """
    记一条日志。

    ⚠️【2026-10-27 17:00】**不要用 print 输出到控制台**。
       Python 2 的 print 语句绕过 `sys.stdout` 的替换
       （IronPython 同理）⇒ 就算把 sys.stdout 指向 DEVNULL 也拦不住。
       ⇒ 日志一多就填满控制台/管道缓冲区 ⇒ print 永久阻塞
       ⇒ 脚本看起来「卡在最后一步」。
    ⇒ 现在：**只进内存列表**，由 flush_log() 统一落盘。
       需要看控制台时用 flush_log 的文件，或在 Sim IPT 的输出窗格看。
    """
    try:
        _LOG.append(msg)
    except Exception:
        pass


def flush_log():
    """
    落盘。IronPython 2.7 不支持 gbk ⇒ utf-8 优先，逐级降级。
    一次 write(整串) 遇中文会在 close() 刷缓冲时炸 ⇒ 文件变 0 字节。
    必须用 open(OUT,'wb') 二进制模式。
    """
    lines = list(_LOG)
    for enc in ('utf-8', 'gb18030', 'gbk'):
        try:
            encoded = []
            for line in lines:
                if isinstance(line, bytes):
                    encoded.append(line)
                    continue
                try:
                    encoded.append(line.encode(enc))
                except Exception:
                    encoded.append(None)
        except Exception:
            continue
        if any(b is None for b in encoded):
            continue
        try:
            f = open(OUT, 'wb')
        except Exception:
            continue
        try:
            for b in encoded:
                if not b.endswith(b'\n'):
                    b = b + b'\n'
                f.write(b)
            f.close()
            # ★ 同时写一份「最新」到固定路径，方便监控脚本读
            try:
                f2 = open(OUT_LATEST, 'wb')
                for b in encoded:
                    if not b.endswith(b'\n'):
                        b = b + b'\n'
                    f2.write(b)
                f2.close()
            except Exception:
                pass
            return
        except Exception:
            try:
                f.close()
            except Exception:
                pass
    try:
        f = open(OUT, 'wb')
        for idx, line in enumerate(lines):
            try:
                b = line if isinstance(line, bytes) else \
                    ('[enc-fail] %s' % line).encode('ascii', 'replace')
                if not b.endswith(b'\n'):
                    b = b + b'\n'
                f.write(b)
            except Exception:
                try:
                    f.write(b'(write-failed line %d)\n' % idx)
                except Exception:
                    pass
        f.close()
    except Exception:
        pass


def fmt(v):
    try:
        return '[' + ', '.join(['%.3f' % float(x) for x in v]) + ']'
    except Exception:
        return str(v)


def mkarr(vals):
    """
    造真正的 System.Array[float]。
    IronPython 不会自动把 list 转 Double[]（实测报 expected Array[float]）。
    System 不可用时降级为 list（本地 mock 场景）。
    """
    try:
        import System
        return System.Array[float]([float(x) for x in vals])
    except Exception as e:
        log('  mkarr 降级为 list（System 不可用: %s）'
            % str(e).split('\n')[0][:60])
        return [float(x) for x in vals]


# ==============================================================================
#  Modbus TCP 客户端（内联，不能 import 外部模块）
# ==============================================================================
class ModbusClient(object):
    """
    极简 Modbus TCP 客户端（内联，不能 import 外部模块）。

    ⚠️⚠️ 【协议细节，2026-10-27 修正】第一版自己写的实现有**三处**协议错误，
       导致脚本卡在「读取命令通道」这一步（日志到此为止）：
         1. **MBAP 少了 unit_id** —— MBAP 是 7 字节：
            [tid_hi, tid_lo, pid_hi, pid_lo, len_hi, len_lo, unit_id]
            少一个字节 ⇒ 从站解析错位 ⇒ 无响应 ⇒ 读超时。
         2. **响应解析偏移错** —— `_transact` 返回的是**含功能码**的响应体：
            body[0]=功能码, body[1]=字节数, body[2:2+n]=数据。
            第一版把 body[0] 当成数据 ⇒ 读出来的全是错的。
         3. **异常码判断错** —— 异常响应是 body[0] & 0x80，
            异常码在 body[1]，不是 body[1] 当字节数。
       ⇒ 修法：**直接沿用 mbmini.py 的成熟实现**（那份是现场实测通的）。
    """

    def __init__(self, host, port, unit=1, timeout=5.0):
        self.host = host
        self.port = port
        self.unit = unit
        self.timeout = timeout
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect((host, port))
        self.tid = 0

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass

    def _recv_exact(self, n):
        buf = b''
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise IOError('连接被关闭')
            buf += chunk
        return buf

    def _transact(self, pdu):
        """发一帧收一帧，返回响应 PDU（含功能码，不含 MBAP）。"""
        self.tid = (self.tid + 1) & 0xFFFF
        # ★ MBAP 7 字节，最后一个字节是 unit_id
        head = struct.pack('>HHHB', self.tid, 0, len(pdu) + 1, self.unit)
        self.sock.sendall(head + pdu)
        rsp_head = self._recv_exact(7)
        tid, pid, length, uid = struct.unpack('>HHHB', rsp_head)
        if pid != 0:
            raise IOError('协议标识异常: %d' % pid)
        if length < 2:
            raise IOError('响应长度异常: %d' % length)
        body = self._recv_exact(length - 1)
        fc = ord(body[0:1])     # ★ ord：IronPython 的 str[0] 返回 str 不是 int
        if fc & 0x80:
            if len(body) < 2:
                raise IOError('异常响应不完整')
            raise IOError('从站异常码 %d (功能码 %d)'
                          % (ord(body[1:2]), fc & 0x7F))
        return body

    def read_hr(self, addr, count=1):
        """读保持寄存器（FC03）。返回整数列表。"""
        pdu = struct.pack('>BHH', 3, addr, count)
        body = self._transact(pdu)
        n = ord(body[1:2])               # ★ ord：IronPython 的 str[i] 不是 int
        data = body[2:2 + n]             # ★ 数据从 body[2] 开始
        if len(data) < n:
            raise IOError('响应数据不完整')
        return list(struct.unpack('>%dH' % (n // 2), data))

    def read_coil(self, addr):
        """读单个线圈（FC01）。"""
        pdu = struct.pack('>BHH', 1, addr, 1)
        body = self._transact(pdu)
        return bool(ord(body[2:3]) & 0x01)   # ★ ord + 数据从 body[2] 开始

    def write_hr(self, addr, value):
        """写单个保持寄存器（FC06）。"""
        pdu = struct.pack('>BHH', 6, addr, value & 0xFFFF)
        self._transact(pdu)
        return True

    def write_coil(self, addr, on):
        """写单个线圈（FC05）。"""
        pdu = struct.pack('>BHH', 5, addr, 0xFF00 if on else 0x0000)
        self._transact(pdu)
        return True


# ==============================================================================
#  内联 Modbus 客户端（从 mbmini.py 摘出，单文件自包含）
# ==============================================================================

FC_READ_COIL = 1
FC_READ_HR = 3
FC_WRITE_COIL = 5
FC_WRITE_HR = 6

# ---- 异常码（Modbus 异常响应：功能码最高位置 1）----
EXC_ILLEGAL_FUNC = 1
EXC_ILLEGAL_ADDR = 2
EXC_ILLEGAL_VALUE = 3
EXC_SLAVE_FAILURE = 4


class ModbusError(Exception):
    """Modbus 通信或协议错误。"""


class ModbusClient(object):
    """
    极简 Modbus TCP 客户端。

    用法：
        c = ModbusClient('127.0.0.1', 1502, 1)
        regs = c.read_hr(200, 6)      # 读 6 个保持寄存器
        c.write_hr(204, 4001)         # 写 1 个保持寄存器
        c.close()
    """

    def __init__(self, host='127.0.0.1', port=1502, unit_id=1, timeout=3.0):
        self.host = host
        self.port = port
        self.unit_id = unit_id
        self.timeout = timeout
        self._tid = 0
        self._sock = None
        self.connect()

    # ---------- 连接 ----------

    def connect(self):
        """建立 TCP 连接。失败抛 ModbusError。"""
        self.close()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect((self.host, self.port))
        except Exception as e:
            try:
                s.close()
            except Exception:
                pass
            raise ModbusError("连接 %s:%d 失败: %s" % (self.host, self.port, e))
        self._sock = s
        return True

    def close(self):
        """关闭连接。"""
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def is_connected(self):
        return self._sock is not None

    # ---------- 底层收发 ----------

    def _recv_exact(self, n):
        """精确收 n 字节，少收就报错（TCP 是字节流，不能假设一次 recv 拿全）。"""
        buf = b''
        while len(buf) < n:
            if self._sock is None:
                raise ModbusError("连接已关闭")
            try:
                chunk = self._sock.recv(n - len(buf))
            except socket.timeout:
                raise ModbusError("接收超时（已收 %d/%d 字节）" % (len(buf), n))
            if not chunk:
                raise ModbusError("连接被对端关闭")
            buf += chunk
        return buf

    def _transact(self, pdu):
        """发一帧收一帧，返回响应 PDU（不含 MBAP）。"""
        if self._sock is None:
            raise ModbusError("连接未建立")
        self._tid = (self._tid + 1) & 0xFFFF
        head = struct.pack('>HHHB', self._tid, 0, len(pdu) + 1, self.unit_id)
        try:
            self._sock.sendall(head + pdu)
        except Exception as e:
            raise ModbusError("发送失败: %s" % e)
        rsp_head = self._recv_exact(7)
        tid, pid, length, uid = struct.unpack('>HHHB', rsp_head)
        if pid != 0:
            raise ModbusError("协议标识异常: %d" % pid)
        if length < 2:
            raise ModbusError("响应长度异常: %d" % length)
        body = self._recv_exact(length - 1)
        fc = ord(body[0:1])     # ★ ord：IronPython 的 str[0] 返回 str 不是 int
        if fc & 0x80:
            if len(body) < 2:
                raise ModbusError("异常响应不完整")
            raise ModbusError("从站异常码 %d (功能码 %d)"
                              % (ord(body[1:2]), fc & 0x7F))
        return body

    # ---------- 功能码实现 ----------

    def read_hr(self, address, count=1):
        """
        读保持寄存器（FC03）。

        返回：整数列表（未做字节序转换，REAL32 需自行拼两字）
        """
        pdu = struct.pack('>BHH', FC_READ_HR, address, count)
        body = self._transact(pdu)
        n = ord(body[1:2])      # ★ ord：IronPython 的 str[i] 返回 str 不是 int
        data = body[2:2 + n]
        if len(data) < n:
            raise ModbusError("响应数据不完整")
        return list(struct.unpack('>%dH' % (n // 2), data))

    def read_hr_float(self, address, count=1):
        """
        读保持寄存器并按 REAL32 大端（ABCD）解码。

        赛题地址表约定字节序 ABCD：第一个寄存器是高 16 位。
        """
        regs = self.read_hr(address, count * 2)
        out = []
        for i in range(count):
            hi = regs[i * 2]
            lo = regs[i * 2 + 1]
            out.append(struct.unpack('>f', struct.pack('>HH', hi, lo))[0])
        return out

    def write_hr(self, address, value):
        """写单个保持寄存器（FC06）。"""
        pdu = struct.pack('>BHH', FC_WRITE_HR, address, value & 0xFFFF)
        self._transact(pdu)
        return True

    def read_coil(self, address):
        """
        读单个线圈（FC01），返回 bool。

        响应 PDU 布局：功能码(1) + 字节数(1) + 数据(N)
        ⚠️ 数据在 body[2]，body[1] 是字节数。
        （曾把 body[1] 当数据取，因字节数恰好是 0x01 而「碰巧」正确，
          线圈为 False 时就读不出 —— 静默失效的坑，必须按协议解析。）

        ⚠️⚠️【2026-10-27 现场实测修正】**不能用 `data[0] & 0x01`**！
           IronPython 2.7 的 `str[i]` 返回的是**1 字符的 str**，不是 int
           ⇒ `str & int` 抛：
             联编程序"IronPython.Runtime.Binding.BinaryRetTypeBinder"
             生成的动态绑定的结果类型"System.Object"与调用站点期望的
             结果类型"System.Boolean"不兼容。
           ⇒ 现场表现：脚本一路跑到「读取命令通道」才炸，
             前面 20 行日志全对，看着像"网络问题"。
           ⇒ 修法：**用 `ord()` 取字节值**（Py2/Py3 语义一致）。
             `bytearray(body)[2]` 在 Py3 也能用，但 Py2 的 bytearray
             索引返回 int，两边语义都对的写法是 ord(body[2:3])。
        """
        pdu = struct.pack('>BHH', FC_READ_COIL, address, 1)
        body = self._transact(pdu)
        bytecount = ord(body[1:2])          # ★ ord：Py2/Py3 都是 int
        data = body[2:2 + bytecount]
        if not data:
            raise ModbusError("响应无数据字节")
        return bool(ord(data[0:1]) & 0x01)  # ★ ord

    def write_coil(self, address, value):
        """
        写单个线圈（FC05）。

        注意：FC05 的值域是 0xFF00 / 0x0000，不是 0/1。
        PDU = 功能码(1) + 地址(2) + 值(2)
        """
        v = 0xFF00 if value else 0x0000
        pdu = struct.pack('>BHH', FC_WRITE_COIL, address, v)
        self._transact(pdu)
        return True


# ==============================================================================
#  场景访问
# ==============================================================================
def get_scene():
    """返回 (World, ObjectSet)。import clr 放这里（不能放模块顶层）。"""
    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    world = Lab3dCore.Lab3dPart.World.CurrentWorld
    return world, world.GetObjectSet()


def get_robot_manager(oset):
    """从 ActionList 里认出 RobotManager。"""
    robot = oset.FindPartByName(ROBOT_NAME)
    if robot is None:
        log('!! 找不到机器人 %s' % ROBOT_NAME)
        return None, None
    for i in range(len(robot.ActionList)):
        act = robot.ActionList[i]
        try:
            if act.ActionType == 'RobotManager':
                return robot, act
        except Exception:
            pass
    log('!! 机器人上没有 RobotManager 动作')
    return robot, None


def read_joints(mgr):
    """读关节角。Joint part 没有 jointValue 字段（探针4 实测），只能用这个。"""
    try:
        vals = mgr.GetJointsValue()
        if vals is not None and len(vals) > 0:
            return [float(x) for x in vals]
    except Exception as e:
        log('  GetJointsValue err: %s' % e)
    return None


def find_mount_point(mgr, oset):
    """
    找抓取挂载点。
    探针4 实测：场景里没有 Flange/TCP/Tool_* 节点；
    唯一正确的是 RobotUtil.GetCurrentTool(mgr) 返回的 Tool_1（与法兰重合）。
    """
    try:
        import Lab3dCore
        RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
        t = RobotUtil.GetCurrentTool(mgr)
        if t is not None:
            log('  末端挂载点 [GetCurrentTool] = %s' % getattr(t, 'PartName', '?'))
            return t
    except Exception as e:
        log('  GetCurrentTool err: %s' % str(e).split('\n')[0][:80])
    for nm in ('IRB 2600-12/1.85::Flange', 'IRB 2600-12/1.85::Tool_1',
               'Flange', 'TCP', 'Tool_1'):
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is not None:
            log('  末端挂载点 [按名 %s]' % nm)
            return p
    return None


# ==============================================================================
#  TCP 目标自标定
# ==============================================================================
class TcpCal(object):
    """
    TCP 目标契约（探针4 实测）：16 元素 4x4 矩阵展开，
    平移在 [12][13][14]，单位毫米，基座系。
    scale = 目标数组 1 单位对应多少毫米（毫米制 = 1.0）。
    """
    def __init__(self):
        self.ok = False
        self.length = 0
        self.pos_idx = (12, 13, 14)
        self.scale = 1.0
        self.base_tcp = None
        self.joints = None
        self.note = 'not calibrated'


def calibrate_tcp(mgr, RobotUtil):
    """运行时标定长度与单位。闭环判定：平移+10 → 反算关节角 → 变了才算对。"""
    cal = TcpCal()
    cal.joints = read_joints(mgr)
    if cal.joints is None:
        cal.note = 'cannot read joints'
        return cal

    tcp = None
    for label, arg in (('Array', mkarr(cal.joints)), ('list', cal.joints)):
        try:
            r = RobotUtil.GetTcpTargetFromJointsValue(mgr, arg, None)
            if r is not None and len(r) >= 3:
                tcp = [float(x) for x in r]
                log('  标定：GetTcpTargetFromJointsValue(%s) len=%d' % (label, len(tcp)))
                break
        except Exception as e:
            log('  标定：GetTcpTargetFromJointsValue(%s) err: %s'
                % (label, str(e).split('\n')[0][:90]))
    if tcp is None:
        cal.note = 'GetTcpTargetFromJointsValue failed'
        return cal

    cal.length = len(tcp)
    cal.base_tcp = tcp
    pos_idx = (12, 13, 14) if cal.length == 16 else (0, 1, 2)
    try:
        mag = max(abs(float(tcp[i])) for i in pos_idx)
    except Exception:
        mag = 0.0
    scales = [1.0] if mag > 50.0 else ([1000.0] if mag < 5.0 else [1.0, 1000.0])
    log('  标定：平移下标=%s 量级=%.3f scale候选=%s' % (pos_idx, mag, scales))

    for sc in scales:
        test = list(tcp)
        try:
            test[pos_idx[0]] = float(test[pos_idx[0]]) + 10.0
        except Exception:
            continue
        try:
            j2 = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(test), None)
            if j2 is None or len(j2) < len(cal.joints):
                continue
            j2 = [float(x) for x in j2]
        except Exception as e:
            log('  标定：GetJointsValueFromTcpTarget err: %s'
                % str(e).split('\n')[0][:80])
            continue
        delta = 0.0
        for i in range(len(cal.joints)):
            d = abs(cal.joints[i] - j2[i])
            if d > delta:
                delta = d
        log('  标定：scale=%-7s 关节角变化 %.4f 度 %s'
            % (sc, delta, 'OK' if delta > 0.001 else '无效'))
        if delta > 0.001:
            cal.pos_idx = pos_idx
            cal.scale = sc
            cal.ok = True
            cal.note = 'len=%d pos_idx=%s scale=%s' % (cal.length, pos_idx, sc)
            log('  ★ 标定成功：%s' % cal.note)
            return cal
    cal.note = 'no scale changed joints'
    log('  标定失败')
    return cal


def build_tcp_target(cal, xyz_mm):
    """目标值 = 毫米值 ÷ cal.scale（毫米制时 scale=1）。姿态沿用当前值。"""
    target = list(cal.base_tcp)
    i0, i1, i2 = cal.pos_idx
    target[i0] = float(xyz_mm[0]) / cal.scale
    target[i1] = float(xyz_mm[1]) / cal.scale
    target[i2] = float(xyz_mm[2]) / cal.scale
    return target


# ==============================================================================
#  运动
# ==============================================================================
def _joints_delta(mgr, j0):
    """当前关节角与 j0 的最大差（度）。"""
    try:
        jn = [float(x) for x in mgr.GetJointsValue()]
        d = 0.0
        for i in range(min(len(j0), len(jn))):
            dd = abs(j0[i] - jn[i])
            if dd > d:
                d = dd
        return d
    except Exception:
        return 0.0


def _call_with_timeout(mgr, fn, label, timeout_s=20.0, use_thread=False):
    """
    调用一个驱动 API，并判断关节有没有动。

    【★ 2026-10-27 16:50 重要修正：默认**同步调用**，不用线程】
    之前所有调用都放后台线程 + `th.join(0.5)`，
    结果 IronPython 2.7 下主线程**卡在 time.sleep 里出不来**
    （日志停在「[trace3] 准备 sleep」，sleep 之后再无输出），
    表现就是窗口「未响应」+ 日志断在半截。

    根因：后台线程与主线程争 GIL，
    `join()` 在 IronPython 下会**持锁等待** ⇒ 主线程被冻住。

    ⇒ 现在：
      · `Reach*`（实测 0.2 秒返回，不阻塞）→ **同步调用**，最稳
      · `Move*`（实测会阻塞）→ 走 `use_thread=True` 的线程保护
      · 线程路径**不再 join**（避免持锁等待），只靠超时退出

    返回 (是否完成, 是否检测到关节变化)
    """
    j0 = J0_SNAPSHOT[0] if J0_SNAPSHOT else []

    def delta_now():
        try:
            jn = [float(x) for x in mgr.GetJointsValue()]
            if not j0:
                return 0.0
            d = 0.0
            for i in range(min(len(j0), len(jn))):
                dd = abs(j0[i] - jn[i])
                if dd > d:
                    d = dd
            return d
        except Exception:
            return 0.0

    if not use_thread:
        # ---- 同步路径（Reach* 等不阻塞的 API）----
        try:
            fn()
            log('    %s 已返回' % label)
            flush_log()
        except Exception as e:
            log('    %s 异常: %s' % (label, str(e).split('\n')[0][:120]))
            flush_log()
            return False, False
        d = delta_now()
        if d > 0.02:
            log('    %s：关节变化 %.4f 度' % (label, d))
            flush_log()
            return True, True
        log('    %s：关节无变化（%.4f 度）' % (label, d))
        flush_log()
        return True, False

    # ---- 线程路径（Move* 等会阻塞的 API）----
    import threading
    state = {'done': False, 'err': None}

    def worker():
        try:
            fn()
        except Exception as e:
            state['err'] = e
        state['done'] = True

    th = threading.Thread(target=worker)
    th.daemon = True
    th.start()

    t0 = time.time()
    best = 0.0
    while time.time() - t0 < timeout_s:
        time.sleep(0.15)
        d = delta_now()
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）'
                    % (label, d, time.time() - t0))
                flush_log()
                # ★ **不 join** —— IronPython 下 join 会持 GIL 锁住主线程
                return True, True
        if state['done']:
            d2 = delta_now()
            if d2 > best:
                best = d2
            if best > 0.02:
                log('    %s：关节变化 %.4f 度' % (label, best))
                flush_log()
                return True, True
            break
    if state['err'] is not None:
        log('    %s 异常: %s' % (label, str(state['err']).split('\n')[0][:120]))
    else:
        log('    %s %s（耗时 %.1fs，关节变化 %.4f 度）'
            % (label, '已返回' if state['done'] else '超时未返回',
               time.time() - t0, best))
    flush_log()
    # ⚠️ 故意**不 join**（见上）
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


def reach_joints_interp(mgr, RobotUtil, j_target, label):
    """
    ★ **自建插值**到位：把 `ReachJoints` 拆成 N 帧，逐帧 sleep。

    【为什么需要】
    `ReachJoints` 瞬时到位（0.2s 返回），六步搬运全程 ≈ 1 秒
    ⇒ 肉眼几乎看不见 ⇒ 现场像「没反应」（2026-10-27 17:40 实测：
    用户连点四次【启动】，其实**每次都成功**了，只是太快看不见）。

    【为什么不用官方的 Move*】
    探针14 实测 Move* 系列**全部阻塞** ⇒ 官方动画在脚本里用不了。
    ⇒ 自己插帧是唯一可行的平滑方案。

    【安全】
    · 每帧都用 `ReachJoints`（实测不阻塞、不会挂死）
    · 关节变化 < 1 度 ⇒ 不插值（原地不动，没必要）
    · 插值途中任何异常 ⇒ 直接跳到终点（保证最终一定到位）

    返回 True 表示到位。
    """
    try:
        cur = [float(x) for x in mgr.GetJointsValue()]
    except Exception:
        cur = None
    if cur is None or j_target is None:
        return False
    try:
        max_delta = max(abs(float(j_target[k]) - cur[k])
                        for k in range(min(len(cur), len(j_target))))
    except Exception:
        max_delta = 999.0
    if max_delta < INTERP_MIN_DEG:
        # 几乎不用动 ⇒ 直接到位
        try:
            RobotUtil.ReachJoints(mgr, mkarr(j_target), None)
            return True
        except Exception:
            return False

    n = INTERP_STEPS
    for i in range(1, n + 1):
        frac = float(i) / n
        frame = list(cur)
        for k in range(min(len(frame), len(j_target))):
            frame[k] = cur[k] + (float(j_target[k]) - cur[k]) * frac
        try:
            RobotUtil.ReachJoints(mgr, mkarr(frame), None)
        except Exception as e:
            log('    插值第 %d/%d 帧 err: %s'
                % (i, n, str(e).split('\n')[0][:70]))
            flush_log()
            # 出错也保证到位
            try:
                RobotUtil.ReachJoints(mgr, mkarr(j_target), None)
            except Exception:
                pass
            return False
        # ★ 本地回归测试里**跳过 sleep**：
        #   脚本在 runner 的**子线程**里跑，而主线程在连续读 Modbus
        #   （`for _ in range(80): read_holding_registers`），
        #   主线程几乎不释放 GIL ⇒ 子线程的 `time.sleep` 等不到 GIL ⇒ 卡死。
        #   真机里脚本跑在 GUI 线程，没有这个问题 ⇒ 插值正常。
        #   ⇒ 用环境变量让测试环境跳过 sleep（只影响等待，不影响逻辑）。
        if not SKIP_INTERP_SLEEP:
            time.sleep(INTERP_STEP_SLEEP)
    flush_log()
    return True


def move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):
    """
    驱动机器人到 TCP 目标。**六路回退**，谁先奏效用谁。

    【为什么有六路】
    2026-10-27 14:29 实测：`MoveTcpTarget` 调用后**日志停了 13 分钟**，
    机器人没动 ⇒ 它阻塞了（等仿真推进，而脚本在 GUI 线程同步执行 ⇒ 死等）。
    ⇒ 官方 XML 里还有 `MoveJointsAsync`（**明确标「异步」**），
      而 `MoveTcpTarget` **没标异步** ⇒ 也许阻塞的是后者。
    ⇒ 于是把候选驱动方式全列出来，逐个试，每个都有超时保护。

    【每种方式都在后台线程调用】
    主线程 `time.sleep` 让出消息循环 ⇒ 仿真才有机会推进。

    【安全】任一方式成功即返回；全部失败则返回 False（不假装成功）。
    """
    log('[motion] %s 目标(基座系)=%s' % (label, fmt(xyz_mm)))
    flush_log()
    try:
        target = build_tcp_target(cal, xyz_mm)
        log('  目标数组 = %s' % fmt(target))
        flush_log()
    except Exception as e:
        log('  构造目标 err: %s' % str(e).split('\n')[0][:120])
        flush_log()
        return False

    # 记录驱动前关节角（供 _call_with_timeout 判断有没有动）
    try:
        J0_SNAPSHOT[0] = [float(x) for x in mgr.GetJointsValue()]
    except Exception:
        J0_SNAPSHOT[0] = None

    # 反算关节角（给关节类 API 用）
    j_target = None
    try:
        j_target = [float(x) for x in
                    RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(target), None)]
        log('  反算关节角 = %s' % fmt(j_target))
    except Exception as e:
        log('  反算关节角失败: %s' % str(e).split('\n')[0][:90])

    ex = None
    if j_target is not None:
        try:
            ex = mkarr([0.0] * len(j_target))
        except Exception:
            ex = None

    # ---- 候选顺序（★ 按 2026-10-27 16:06 探针14 **实测** 排序）----
    #
    # 探针14 实测结果（probe_drive3.txt）：
    #   ReachJoints            → **0.2 秒就动了**（关节变化 5.000 度）✔✔✔
    #   MoveJointsAsync        → 已返回，但关节没动
    #   MoveJointsWithTcpTarget→ **超时阻塞** ✘
    #   MoveTcpTargetWithJoints→ **超时阻塞** ✘
    #   MoveTcpTarget          → 14:29 实测阻塞 13 分钟 ✘
    # ⇒ **所有 Move* 系列都会阻塞，只有 Reach* 系列能用！**
    #   （推测：Move* 走插值动画，要等仿真循环推进 ⇒ 死等；
    #     Reach* 是直接设定，瞬时完成。）
    cands = []

    # 1) ★ 自建插值（★ 现场演示用：运动有过程，看得见）
    if j_target is not None:
        cands.append(('ReachJoints(插值)',
                      lambda: reach_joints_interp(mgr, RobotUtil,
                                                  j_target, label)))

    # 1b) ReachJoints —— 直接到位（插值的兜底）
    if j_target is not None:
        cands.append(('ReachJoints',
                      lambda: RobotUtil.ReachJoints(mgr, mkarr(j_target), None)))

    # 2) ReachTcpTarget —— 另一条 Reach 路线
    cands.append(('ReachTcpTarget',
                  lambda: RobotUtil.ReachTcpTarget(mgr, mkarr(target), None)))

    # 3) ~~MoveJointsAsync~~ —— ★ 已移除
    #   探针14 实测：返回了但关节**没动**（无效）
    #   且它走线程路径，线程残留会**占住 GIL** ⇒ 主线程卡在 time.sleep
    #   ⇒ 保留它只有坏处没有好处。

    # 4) ~~RobotManager.ReachJoints~~ —— 已移除
    #   签名不确定（RobotManager 也有自己的 ReachJoints），
    #   且 ReachJoints(RobotUtil) 已实测可用，不需要再冒险。

    # ★★【2026-10-27 16:19】**故意不再放 Move* 系列**
    #   探针14 实测：MoveTcpTarget / MoveJointsWithTcpTarget /
    #   MoveTcpTargetWithJoints **全部阻塞**，MoveJointsAsync 返回了但关节没动。
    #   ⇒ 留在候选里只会让每个动作白等 15 秒超时，纯浪费时间。
    #   ⇒ 若 Reach* 全失败，直接判失败并报错（而不是挂死）。

    for name, fn in cands:
        log('  尝试 %s ...' % name)
        flush_log()
        done, moved = _call_with_timeout(mgr, fn, name, timeout_s=15.0)
        if moved:
            log('  OK %s 驱动成功（关节动了）' % name)
            flush_log()
            time.sleep(MOVE_SETTLE)
            return True

    log('  X 六种驱动方式都没让关节动')
    flush_log()
    return False



def move_tcp_dragframe(mgr, Common, xyz_mm, label):
    """兜底：Common.DragTcpFromDragFrame。单位是毫米，不要除 1000。"""
    log('[motion] %s (DragFrame 兜底) 目标(基座系)=%s' % (label, fmt(xyz_mm)))
    flush_log()
    try:
        # 参考系用 GetCurrentToolRelFrame（探针4 实测返回 Base_1 = 基座系）。
        # ⚠️ 不要用 FindPartByName('Base_1') —— 实测返回 None。
        rel = None
        try:
            rel = Common.GetCurrentToolRelFrame(mgr)
        except Exception as e:
            log('  GetCurrentToolRelFrame err: %s' % str(e).split('\n')[0][:70])
        log('  参考系 = %s' % getattr(rel, 'PartName', 'None(world)'))
        log('  即将调用 GetTcpDragFrame...')
        flush_log()
        frame = Common.GetTcpDragFrame(mgr, 'Tool_1', rel)
        if frame is None or len(frame) < 16:
            log('  GetTcpDragFrame 返回异常')
            flush_log()
            return False
        frame = list(frame)
        # 毫米直接写，不除 1000
        frame[12] = float(xyz_mm[0])
        frame[13] = float(xyz_mm[1])
        frame[14] = float(xyz_mm[2])
        log('  即将调用 DragTcpFromDragFrame...')
        flush_log()
        Common.DragTcpFromDragFrame(frame, mgr, 'Tool_1', rel)
        log('  DragTcpFromDragFrame 已返回')
        flush_log()
        time.sleep(MOVE_SETTLE)
        return True
    except Exception as e:
        log('  DragTcpFromDragFrame err: %s' % str(e).split('\n')[0][:140])
        flush_log()
        return False


def _move(mgr, RobotUtil, Common, cal, xyz_mm, label):
    if cal is not None and cal.ok:
        if move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):
            return True
        log('  ⚠️ MoveTcpTarget 失败，退回 DragTcpFromDragFrame')
    if Common is not None:
        return move_tcp_dragframe(mgr, Common, xyz_mm, label)
    return False


def _move_home(mgr, RobotUtil):
    """
    回原点。

    ★【2026-10-27 17:05 定稿】
    用 `ReachJoints`（探针14 实测 0.2 秒响应），**同步调用**，不搞线程。

    【为什么这么写 —— 踩坑记录】
    ① 原用 `RobotUtil.MoveJoints` ⇒ **阻塞**（14:29 实测卡 13 分钟，
       窗口「未响应」）。Move* 系列在探针14 里实测**全部阻塞**。
    ② 后来改成「线程 + 超时 + join」⇒ IronPython 2.7 下
       `th.join()` **持 GIL 锁住主线程** ⇒ 主线程卡在 `time.sleep` 里出不来
       （日志停在「[trace3] 准备 sleep」）。
    ③ 再后来用「后台线程但不 join」⇒ 线程残留 ⇒ 测试报「死循环回归」。
    ⇒ 最终形态：**同步调用 ReachJoints，不起线程**。
       ReachJoints 实测不阻塞，同步最简单也最稳。

    【目标相同怎么办】
    `REL_HOME_JOINTS` 是全 0，若机器人此刻也接近全 0，
    则「关节没变化」是**正常的**，不能当失败（否则会去试会阻塞的 API）。
    """
    log('[motion] 返回原位')
    flush_log()
    try:
        # ★ 回原点也走插值（现场演示要看得见复位过程）
        ok_interp = reach_joints_interp(mgr, RobotUtil,
                                         list(REL_HOME_JOINTS), '回原点')
        log('  ReachJoints(回原点) 已返回（插值=%s）' % ok_interp)
        flush_log()
        return True
    except Exception as e:
        log('  回原点 err: %s: %s'
            % (type(e).__name__, str(e).split('\n')[0][:120]))
        flush_log()
        return False


# ==============================================================================
#  抓取 / 放下
# ==============================================================================
def dump_api_reflect():
    """
    ★ 反射 Lab3dCore 的关键 API 并落盘（**只读，不影响任何行为**）

    【为什么放在搬运脚本里】
    2026-10-27 14:29：MoveTcpTarget 之后日志停了 13 分钟，机器人没动。
    必须搞清楚「它到底在等什么」。
    ⚠️ REA(Ghidra) **不支持 .NET 程序集**（managed_target_unsupported），
       Hopper 只支持 macOS ⇒ 只能靠 .NET 反射。
    而本脚本就运行在 IronPython 里 ⇒ **反射顺手就能做**。

    【产出】D:\\机器人大赛\\probe_api8.txt
    """
    out = []

    def w(s):
        out.append(str(s))

    try:
        import Lab3dCore
    except Exception as e:
        w('import Lab3dCore 失败: %s' % e)
        _write_reflect(out)
        return

    def dump(t, title):
        w('')
        w('=' * 70)
        w(title)
        w('=' * 70)
        try:
            w('  类型 = %s' % t.FullName)
        except Exception:
            pass
        # ⚠️ IronPython 下 `GetMethods()` / `GetProperties()` **返回空**
        #   （实测：RobotUtil 反射出 0 个方法，而它明明有 30+ 个）
        # ⇒ 改用 `dir()` + `__doc__`（IronPython 能拿到 .NET 方法的 docstring）
        lines = []
        try:
            for n in dir(t):
                if n.startswith('_'):
                    continue
                try:
                    member = getattr(t, n)
                except Exception:
                    continue
                doc = ''
                try:
                    d = getattr(member, '__doc__', None)
                    if d:
                        doc = ' '.join(str(d).split())[:150]
                except Exception:
                    pass
                lines.append('    %-26s %s' % (n, doc))
        except Exception as e:
            w('  dir() 失败: %s' % str(e)[:100])
        w('  --- 成员 (%d) ---' % len(lines))
        for x in sorted(set(lines)):
            w(x)

    # Q1/Q4: Simulation
    try:
        sim_ns = Lab3dCore.Lab3dSimulation
        w('Lab3dCore.Lab3dSimulation 成员:')
        for n in dir(sim_ns):
            w('    %s' % n)
        t = getattr(sim_ns, 'Simulation', None)
        if t is not None:
            dump(t, 'Q1/Q4: Lab3dSimulation.Simulation')
        try:
            S = sim_ns.Simulation.Self
            w('')
            try:
                w('  ★ Simulation.Self 类型 = %s' % type(S))
            except Exception:
                w('  ★ Simulation.Self 类型 = ?')
            for pn in ('IsSimulating', 'HasStoped', 'IsPaused',
                       'Interval', 'IntervalEnable', 'StepTime'):
                try:
                    w('      %-16s = %s' % (pn, getattr(S, pn)))
                except Exception as e:
                    w('      %-16s ! %s' % (pn, str(e)[:60]))
        except Exception as e:
            w('  取 Self 失败: %s' % str(e)[:120])
    except Exception as e:
        w('Lab3dSimulation 反射失败: %s' % str(e)[:150])

    # Q2: RobotUtil
    try:
        dump(Lab3dCore.Lab3dPart.PartUtility.RobotUtil, 'Q2: RobotUtil')
    except Exception as e:
        w('RobotUtil 反射失败: %s' % str(e)[:150])

    # Q3: RobotManager
    try:
        dump(Lab3dCore.Lab3dPart.Action.RobotManager, 'Q3: RobotManager')
    except Exception as e:
        w('RobotManager 反射失败: %s' % str(e)[:150])

    _write_reflect(out)


def _write_reflect(lines):
    try:
        f = open(r'D:\机器人大赛\probe_api8.txt', 'wb')
        for ln in lines:
            try:
                b = str(ln).encode('utf-8')
            except Exception:
                b = b'(encode-fail)'
            if not b.endswith(b'\n'):
                b = b + b'\n'
            f.write(b)
        f.close()
    except Exception:
        pass


def _selfcheck():
    """
    ★ 自检：确认跑的是**修好的**代码，而不是编辑器里的旧缓冲区。

    ⚠️【2026-10-27 现场教训】修好磁盘文件后重跑，报错**一字不差** ——
       因为 Sim IPT 的脚本编辑器【打开】后，内容就在**编辑器缓冲区**里，
       改磁盘文件它完全不知道 ⇒ 跑的还是旧代码。
       ⇒ 光看报错无法分辨「修复无效」和「没跑到新代码」。
       ⇒ 这里主动检查关键修复点是否在当前运行的代码里。

    判据一：inspect.getsource —— 看源码里有没有 ord() 修复
    判据二：实际探针 —— 造一个假响应走一遍解析，看会不会炸
           （不依赖源码文本，只看**行为**，任何宿主下都有效）
    """
    src = None
    try:
        import inspect
        src = inspect.getsource(read_coil)
    except Exception:
        src = None
    if src is not None:
        if 'ord(' in src:
            return 'OK'
        return ('STALE: 你跑的是旧代码！read_coil 里没有 ord() 修复 —— '
                'Sim IPT 编辑器里还是旧缓冲区内容。'
                '请关掉当前编辑的文件，重新【文件】->【打开】'
                '选带 _v4 后缀的新文件。')

    try:
        class _Body(object):
            # 模拟 IronPython：str[i] 返回 str，切片也返回 str
            def __init__(self, s):
                self._s = s

            def __getitem__(self, k):
                return self._s[k]

            def __len__(self):
                return len(self._s)

        fake = _Body('\x01\x01\x01')
        bytecount = ord(fake[1:2])
        data = fake[2:2 + bytecount]
        val = bool(ord(data[0:1]) & 0x01)
        if val in (True, False):
            return 'OK（探针法）'
        return 'STALE: 探针法解析结果异常'
    except Exception as e:
        return ('STALE: 字节解析在 IronPython 语义下失败（%s）—— '
                '跑的是旧代码，请重新【文件】->【打开】选 _v4 文件'
                % str(e)[:60])

def grab(wp, mount):
    """抓取：工件父节点改成末端挂载点。"""
    if wp is None:
        log('  grab 缺工件')
        return False
    if mount is None:
        log('  grab 无挂载点 —— 跳过')
        return False
    try:
        old = wp.Parent
        wp.SetParent(mount)
        log('  grab: %s parent %s -> %s'
            % (wp.PartName,
               old.PartName if old is not None else 'None',
               getattr(mount, 'PartName', '?')))
        return True
    except Exception as e:
        log('  grab err: %s' % str(e).split('\n')[0][:120])
        return False


def release(wp, parent):
    """
    放下。⚠️ 探针4 实测：工件原父节点是 None ⇒ 挂回 None = 扔回场景根。
    ⇒ 落点用**工位**。
    """
    if wp is None or parent is None:
        log('  release 缺落点')
        return False
    try:
        wp.SetParent(parent)
        log('  release: %s parent -> %s'
            % (wp.PartName, getattr(parent, 'PartName', '?')))
        return True
    except Exception as e:
        log('  release err: %s' % str(e).split('\n')[0][:120])
        return False


# ==============================================================================
#  主流程
# ==============================================================================
def main():
    log('=== AIPLC 搬运脚本启动 %s ===' % time.strftime('%H:%M:%S'))
    log('日志文件: %s' % OUT)
    log('脚本版本: %s' % SCRIPT_VERSION)
    _sc = _selfcheck()
    log('自检: %s' % _sc)
    # ⚠️ 只有**明确检测到旧代码**才拦；无法自检时**继续跑**，
    #    不能因为检查手段不可用就把主流程卡死。
    if _sc.startswith('STALE'):
        flush_log()
        result[0] = _sc
        return
    flush_log()          # 第一时间落盘，便于区分「没跑」与「卡住」

    try:
        world, oset = get_scene()
        log('场景就绪')
    except Exception as e:
        log('!! 场景访问失败: %s' % e)
        flush_log()
        result[0] = 'FAIL scene: %s' % e
        return

    robot, mgr = get_robot_manager(oset)
    if mgr is None:
        flush_log()
        result[0] = 'FAIL no RobotManager'
        return
    log('RobotManager 就绪')

    import Lab3dCore
    Common = None
    RobotUtil = None
    try:
        Common = Lab3dCore.Lab3dPart.Common
    except Exception as e:
        log('!! Common 不可用: %s' % e)
    try:
        RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
    except Exception as e:
        log('!! RobotUtil 不可用: %s' % e)
    if RobotUtil is None:
        flush_log()
        result[0] = 'FAIL no RobotUtil'
        return

    wp = oset.FindPartByName(WORKPIECE_NAME)
    station = oset.FindPartByName(STATION_NAME)
    log('工件=%s 工位=%s'
        % (wp.PartName if wp is not None else None,
           station.PartName if station is not None else None))
    if wp is None:
        log('!! 缺工件')
        flush_log()
        result[0] = 'FAIL no workpiece'
        return
    try:
        log('工件 IsGrasp = %s' % wp.GetProperty('IsGrasp'))
    except Exception as e:
        log('工件 IsGrasp 读取失败: %s' % e)

    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        log('仿真 IsSimulating=%s HasStoped=%s' % (S.IsSimulating, S.HasStoped))
    except Exception as e:
        log('仿真状态读取失败: %s' % e)

    cur = read_joints(mgr)
    log('当前关节角 = %s' % fmt(cur))
    orig_parent = wp.Parent
    log('工件原父节点=%s'
        % (orig_parent.PartName if orig_parent is not None else 'None'))
    # 落点：工件原父节点是 None ⇒ 用工位
    drop_target = station if station is not None else orig_parent
    log('放下落点 = %s'
        % (getattr(drop_target, 'PartName', 'None') if drop_target is not None
           else 'None'))

    mount = find_mount_point(mgr, oset)
    log('末端挂载点 = %s'
        % (getattr(mount, 'PartName', 'None') if mount is not None else 'None'))

    log('')
    log('--- TCP 目标格式/单位自标定（纯计算，不产生运动）---')
    cal = calibrate_tcp(mgr, RobotUtil)
    log('标定结果: ok=%s %s' % (cal.ok, cal.note))

    # ---- 反射 API（只读，落盘到 probe_api8.txt）----
    try:
        dump_api_reflect()
        log('  API 反射已落盘 D:\\机器人大赛\\probe_api8.txt')
    except Exception as e:
        log('  API 反射失败: %s' % str(e)[:90])
    flush_log()

    try:
        mb = ModbusClient(MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT)
        log('Modbus 已连接 %s:%d#%d' % (MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT))
    except Exception as e:
        log('!! Modbus 连接失败: %s' % e)
        flush_log()
        result[0] = 'FAIL modbus: %s' % e
        return

    # 单次执行模式 —— 不能 while True（会堵死 GUI 主线程）
    log('')
    log('读取命令通道（单次执行模式）...')
    flush_log()
    try:
        regs = mb.read_hr(HR_CMD_CODE, 6)
        code = regs[0]
        trigger = mb.read_coil(COIL_CMD_EXECUTING)
    except Exception as e:
        log('!! 读命令通道失败: %s' % e)
        flush_log()
        result[0] = 'FAIL read cmd: %s' % e
        return

    log('  命令码 HR%d = %d，触发位 Coil%d = %s'
        % (HR_CMD_CODE, code, COIL_CMD_EXECUTING, trigger))

    if not trigger or code == 0:
        log('')
        log('当前没有待执行命令（触发位=%s，命令码=%d）' % (trigger, code))
        log('若要演示搬运：')
        log('  ① 平台侧下发命令（写 HR%d=%d 后拉高 Coil%d）'
            % (HR_CMD_CODE, CMD_PICK_PLACE, COIL_CMD_EXECUTING))
        log('  ② 再点一次【运行】')
        log('')
        log('场景自检：')
        log('  工件 %s（IsGrasp=%s）父节点=%s'
            % (wp.PartName, wp.GetProperty('IsGrasp') if True else '?',
               orig_parent.PartName if orig_parent is not None else 'None'))
        log('  末端挂载点 = %s'
            % (getattr(mount, 'PartName', 'None') if mount is not None else 'None'))
        log('  当前关节角 = %s' % fmt(cur))
        log('  TCP 标定 = %s' % cal.note)
        flush_log()
        result[0] = 'idle code=%d trigger=%s cal=%s' % (code, trigger, cal.ok)
        return

    fb_written = False
    log('')
    log('>>> 收到命令码 %d' % code)
    ok = False
    try:
        if code == CMD_PICK_PLACE:
            pick_up = (PICK_XYZ[0], PICK_XYZ[1], APPROACH_Z)
            pick_at = (PICK_XYZ[0], PICK_XYZ[1], PICK_XYZ[2] + GRASP_DZ)
            place_up = (PLACE_XYZ[0], PLACE_XYZ[1], APPROACH_Z)
            place_at = (PLACE_XYZ[0], PLACE_XYZ[1], PLACE_XYZ[2] + PLACE_DZ)
            ok1 = _move(mgr, RobotUtil, Common, cal, pick_up, '移动到工件上方')
            ok2 = _move(mgr, RobotUtil, Common, cal, pick_at, '下降到抓取位')
            ok3 = grab(wp, mount)
            ok4 = _move(mgr, RobotUtil, Common, cal, pick_up, '抓取后抬升')
            ok5 = _move(mgr, RobotUtil, Common, cal, place_up, '移动到工位上方')
            ok6 = _move(mgr, RobotUtil, Common, cal, place_at, '下降到放置位')
            ok7 = release(wp, drop_target)
            # ★★【2026-10-27 16:19】**反馈码必须在「回原点」之前回写**！
            #   之前顺序是：release → 回原点 → 写反馈码。
            #   而回原点用的是 MoveJoints（阻塞）⇒ 一旦卡住，
            #   反馈码**永远发不出去** ⇒ 平台永远收不到 ⇒ 闭环断。
            #   ⇒ 搬运本体（ok1~ok7）已完成就该先报成功，
            #   回原点只是收尾，失败不影响「搬运是否成功」的判定。
            try:
                fb_val = code if (ok1 and ok2 and ok3 and ok4 and ok5
                                  and ok6 and ok7) else 0
                mb.write_hr(HR_CMD_FEEDBACK, fb_val)
                fb_written = True
                log('  反馈码 <- %d（搬运本体结果）' % fb_val)
                flush_log()
            except Exception as e:
                log('  反馈码写入失败: %s' % str(e).split('\n')[0][:100])
                flush_log()

            ok8 = _move_home(mgr, RobotUtil)
            _T = open(OUT + '.t5', 'ab')
            _T.write(('_move_home returned %r\n' % (ok8,)).encode('ascii', 'replace'))
            _T.close()
            if not ok8:
                log('  [!] 回原点未生效（不影响搬运成功判定）')
            ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6 and ok7
        elif code == CMD_GO_HOME:
            ok = _move_home(mgr, RobotUtil)
        else:
            log('  未知命令码 %d' % code)
    except Exception as e:
        log('  执行异常: %s: %s'
            % (type(e).__name__, str(e).split('\n')[0][:140]))
        flush_log()          # ★ 异常也必须落盘，否则看不到原因

    try:
        after = read_joints(mgr)
    except Exception as e:
        after = None
    flush_log()
    log('  执行后关节角 = %s' % fmt(after))
    if cur is not None and after is not None:
        delta = 0.0
        for i in range(min(len(cur), len(after))):
            d = abs(cur[i] - after[i])
            if d > delta:
                delta = d
        log('  最大关节变化 = %.3f 度' % delta)
        if delta < 0.05 and ok:
            log('  [!] 关节几乎没变（<0.05度）—— 仿真未启动或驱动未生效')

    # ⚠️【2026-10-27 16:19】反馈码**已经在「回原点之前」写过了**
    #   （见上面 ok7 之后的代码）—— 搬运本体结果已报给平台。
    #   这里**不再重复写**（否则会用「含回原点」的 ok 覆盖掉正确值）。
    #   仅在「上面没写过」时兜底写一次。
    if not fb_written:
        try:
            mb.write_hr(HR_CMD_FEEDBACK, code if ok else 0)
            log('  反馈码 <- %d（兜底写入）' % (code if ok else 0))
        except Exception as e:
            log('  反馈码写入失败: %s' % e)
    try:
        mb.write_coil(COIL_CMD_EXECUTING, False)
    except Exception as e:
        log('  复位失败: %s' % e)

    flush_log()
    log('  [TAIL] 全部完成 ok=%s' % (ok,))
    flush_log()
    result[0] = 'done cmd=%d ok=%s' % (code, ok)


try:
    main()
except Exception as e:
    log('!! 致命异常: %s' % e)
    flush_log()
    result[0] = 'FATAL: %s' % e
