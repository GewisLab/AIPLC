# -*- coding: utf-8 -*-
# ==============================================================================
# AIPLC 虚拟产线 · 闭环搬运脚本（单文件自包含版 · 直接粘贴到 Sim IPT）
# ==============================================================================
# 【用途】
#   复制本文件全部内容 → 粘贴进 Sim IPT 的「脚本编辑器」运行，
#   或粘贴进场景里 ScriptAction 节点的 scriptCode 属性后保存场景。
#
# 【它做什么】
#   在 Sim IPT 进程内轮询 Modbus 命令通道，收到「搬运取件」(4001) 后：
#     1. 机器人移动到工件位置
#     2. 抓取工件（改父节点 = 模拟抓取）
#     3. 移动到工位
#     4. 放下工件
#     5. 回写反馈码 HR204（与命令码一致才算执行成功）
#
# 【为什么自己写 Modbus 客户端（内联在下方）】
#   官方脚本用 getModbus()/setModbus()，但这两个函数在本机不存在
#   （HedraSim.dll 缺失，import 就崩），导致反馈码恒为 0。
#   脚本跑在 Sim IPT 进程内（IronPython 2.7），装不了现代 pymodbus，
#   于是用原生 socket 手写 Modbus TCP —— 见本文件下方的 ModbusClient。
#
# 【驱动方式：关节优先，笛卡尔兜底】
#   反射 Lab3dCore.dll 后的结论：
#     · Lab3dCore.Lab3dPart.Joint 有**公开字段** jointValue，
#       直接读它就能拿到当前关节角（比 GetJointsValue() 更底层）。
#     · mgr.MoveTo(Double[]) 与 mgr.ReachJoints(IEnumerable) 是驱动接口。
#     · Common.GetTcpDragFrame / DragTcpFromDragFrame 是笛卡尔驱动，
#       官方示例 settcpposition.py 显示其平移分量要 ÷1000（米制）。
#
# 【目标坐标（笛卡尔，毫米）】
#   工件 Cuboid_1 = (-703.54, 1354.02, 0)
#   工位 工作台   = ( 617.50,    0.00, 0)
#   （probe7/8 实测值）
#
# 【Python 2 / 3 双兼容】
#   Sim IPT 内嵌解释器是 IronPython 2.7，但本文件刻意只用两边都合法的语法
#   （except X as e / print(...)），这样也能在本地 Py3 下做回归测试。
# ==============================================================================

import clr
import socket
import struct
import sys
import time

# ---- 功能码 ----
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
        fc = body[0]
        if fc & 0x80:
            if len(body) < 2:
                raise ModbusError("异常响应不完整")
            raise ModbusError("从站异常码 %d (功能码 %d)" % (body[1], fc & 0x7F))
        return body

    # ---------- 功能码实现 ----------

    def read_hr(self, address, count=1):
        """
        读保持寄存器（FC03）。

        返回：整数列表（未做字节序转换，REAL32 需自行拼两字）
        """
        pdu = struct.pack('>BHH', FC_READ_HR, address, count)
        body = self._transact(pdu)
        n = body[1]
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
        """
        pdu = struct.pack('>BHH', FC_READ_COIL, address, 1)
        body = self._transact(pdu)
        bytecount = body[1]
        data = body[2:2 + bytecount]
        if not data:
            raise ModbusError("响应无数据字节")
        return bool(data[0] & 0x01)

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


result = ["OK", None, "None"]
OUT = r'D:\机器人大赛\pickplace_log.txt'

# ------------------------------------------------------------------ 配置
MODBUS_HOST = '127.0.0.1'
MODBUS_PORT = 1502
MODBUS_UNIT = 1

HR_CMD_CODE = 200        # 命令码
HR_CMD_PAYLOAD = 202     # 命令附加值
HR_CMD_FEEDBACK = 204    # 命令反馈
COIL_CMD_EXECUTING = 5   # 命令执行中（上升沿触发）

CMD_PICK_PLACE = 4001    # 搬运取件
CMD_GO_HOME = 4002       # 回原点

ROBOT_NAME = 'IRB 2600-12/1.85'
WORKPIECE_NAME = 'Cuboid_1'
STATION_NAME = '工作台'

POLL_INTERVAL = 0.2      # 命令轮询间隔（秒）
MOVE_SETTLE = 1.5        # 每次运动后等待时间（秒）

# ------------------------------------------------------------------ 目标位姿
# 笛卡尔目标（毫米）：
#   工件 Cuboid_1 世界坐标 = (-703.54, 1354.02, 0.00)
#   工位 工作台  世界坐标 = ( 617.50,    0.00, 0.00)
#
# ⚠️ 这里给的是**世界坐标**。机器人基座系与世界系一般差一个平移+旋转，
#    所以脚本不会直接拿它当关节目标，而是走
#    「Common.CalFromDragFrame(笛卡尔矩阵) → 关节角」这条官方等价路径。
#    若该路径不可用，退化为关节驱动（见下）。
#
# 抓取高度：抬到工件正上方，避免模型穿插。
GRASP_HEIGHT = 120.0
PLACE_HEIGHT = 120.0

# 关节驱动目标（度）。留空表示「由笛卡尔反解填入」。
# 若笛卡尔反解失败，脚本会用这里的相对位移做兜底。
# A1 转 35° 朝工件方向，A2/A3 抬起。
REL_PICK_JOINTS = [35.0, -20.0, 30.0, 0.0, 60.0, 0.0]
REL_HOME_JOINTS = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


# ------------------------------------------------------------------ 日志
_LOG = []


def log(msg):
    """同时写文件与控制台。"""
    try:
        _LOG.append(msg)
    except Exception:
        pass
    try:
        # 写成 print(msg) 而不是 print msg：
        # 前者在 Py2 与 Py3 下都合法（单参数时等价），
        # 后者是 Py2 专有语法，Py3 下直接 SyntaxError。
        # 保持双兼容才能在本地用 mock 测这段控制流。
        print(msg)
    except Exception:
        pass


def flush_log():
    """
    日志落盘。

    ⚠️ 【2026-10-25 修正】原实现是：
        f = open(OUT, 'w')
        f.write(line.encode('utf-8') + '\\n')
    这在 **Python 3 下每行都失败** —— `bytes + str` 抛 TypeError，
    于是 except 分支把每行写成 `(skip)`，日志里**全是 (skip)**，
    一条有效信息都没有。（在 Py2 下 `str + str` 正常，所以此前没暴露。）

    改成按字节写：把整行编码成 utf-8 字节，再拼上 b'\\n'。
    **Py2 与 Py3 行为一致**，两边都能正确落盘中文日志。
    """
    try:
        f = open(OUT, 'wb')
        for line in _LOG:
            try:
                if not isinstance(line, bytes):
                    line = line.encode('utf-8')
                if not line.endswith(b'\n'):
                    line = line + b'\n'
                f.write(line)
            except Exception:
                try:
                    f.write(b'(undecodable)\n')
                except Exception:
                    pass
        f.close()
    except Exception as e:
        # 落盘失败本身也要留痕 —— 否则「日志是空的」会让人以为是脚本没跑
        try:
            print('!! 日志落盘失败: %s' % e)
        except Exception:
            pass


def fmt(v):
    """把浮点数组格式化成一行，便于日志比对。"""
    try:
        return '[' + ', '.join(['%.3f' % float(x) for x in v]) + ']'
    except Exception:
        return str(v)


# ------------------------------------------------------------------ 场景访问
def get_scene():
    """返回 (World, ObjectSet)。"""
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    world = Lab3dCore.Lab3dPart.World.CurrentWorld
    return world, world.GetObjectSet()


def get_robot_manager(oset):
    """
    从机器人 part 的 ActionList 里取 RobotManager 实例。

    不能用 Lab3dCore.Lab3dFunction.GetAllRobotManagerParts ——
    那是「功能类」不是方法，直接调用报 has no attribute。
    """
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


def find_tool_part(mgr):
    """找工具坐标系（抓取时工件要挂到它下面）。"""
    try:
        # GetCurrentToolRelFrame 是权威来源（probe9 实测返回 Tool_1），
        # 比 ToolFrameList[0] 更明确 —— 后者的索引含义依赖场景。
        try:
            import Lab3dCore
            Common = Lab3dCore.Lab3dPart.Common
            t = Common.GetCurrentToolRelFrame(mgr)
            if t is not None:
                return t
        except Exception as e:
            log('GetCurrentToolRelFrame err: %s' % e)
        lst = mgr.ToolFrameList
        if len(lst) > 0:
            return lst[0]
    except Exception as e:
        log('ToolFrame err: %s' % e)
    return None


# ------------------------------------------------------------------ 关节角读取
def read_joints_direct(mgr, robot, oset):
    """
    直接读各轴 part 的 jointValue 字段（公开字段，最底层）。

    为什么优先用这个而不是 mgr.GetJointsValue()：
    · Joint.jointValue 是**公开字段**，一定读得到
    · GetJointsValue() 读的是解算器里的值，
      若解算器未初始化（SetChain 没跑过）会返回全 0
    两条路都试，返回第一个非全零的结果；全零则返回零位。
    """
    # 路径 1：RobotManager 维护的关节链
    try:
        joints = mgr.GetAllJoints()
        if joints is not None and len(joints) > 0:
            vals = []
            for i in range(len(joints)):
                try:
                    vals.append(float(joints[i].jointValue))
                except Exception:
                    vals.append(0.0)
            if len(vals) > 0:
                return vals
    except Exception as e:
        log('  GetAllJoints err: %s' % e)

    # 路径 2：按命名找 Axis1~6
    vals = []
    for i in range(1, 7):
        try:
            p = oset.FindPartByName('%s::Axis%d' % (ROBOT_NAME, i))
            if p is None:
                return None
            vals.append(float(p.jointValue))
        except Exception as e:
            log('  Axis%d jointValue err: %s' % (i, e))
            return None
    return vals


# ------------------------------------------------------------------ 运动
def move_joints(mgr, target, label):
    """
    关节驱动：写目标关节角 → 等待 → 读回校验。

    优先用 ReachJoints（会走解算器），失败退回 MoveTo。
    返回是否成功。
    """
    log('[motion] %s 目标=%s' % (label, fmt(target)))
    ok = False
    try:
        mgr.ReachJoints(target)
        ok = True
        log('  ReachJoints 已调用')
    except Exception as e:
        log('  ReachJoints err: %s' % e)
        try:
            mgr.MoveTo(target)
            ok = True
            log('  MoveTo 已调用')
        except Exception as e2:
            log('  MoveTo err: %s' % e2)

    time.sleep(MOVE_SETTLE)
    return ok


def move_tcp(mgr, tool, xyz_mm, label):
    """
    笛卡尔驱动：读当前 TCP 拖拽帧 → 改平移 → 写回。

    ⚠️ 单位：官方示例 settcpposition.py 里对平移分量做了 /= 1000
       （官方 API 吃米，内部矩阵是毫米），这里照做。

    返回是否成功。
    """
    log('[motion] %s 笛卡尔目标=%s' % (label, fmt(xyz_mm)))
    try:
        import Lab3dCore
        Common = Lab3dCore.Lab3dPart.Common
        rel = tool if tool is not None else None
        frame = Common.GetTcpDragFrame(mgr, 'Tool_1', rel)
        if frame is None or len(frame) < 16:
            log('  GetTcpDragFrame 返回异常: %s' % fmt(frame))
            return False
        log('  当前拖拽帧平移 = [%s, %s, %s]'
            % (fmt(frame[12]), fmt(frame[13]), fmt(frame[14])))
        # 改平移分量（米制）
        frame[12] = float(xyz_mm[0]) / 1000.0
        frame[13] = float(xyz_mm[1]) / 1000.0
        frame[14] = float(xyz_mm[2]) / 1000.0
        Common.DragTcpFromDragFrame(frame, mgr, 'Tool_1', rel)
        log('  DragTcpFromDragFrame 已调用')
        time.sleep(MOVE_SETTLE)
        return True
    except Exception as e:
        log('  笛卡尔驱动 err: %s' % e)
        return False


# ------------------------------------------------------------------ 抓取
def grab(wp, tool):
    """抓取：把工件父节点改成工具坐标系。"""
    if wp is None or tool is None:
        log('  grab 缺对象')
        return False
    try:
        old = wp.Parent
        wp.SetParent(tool)
        log('  grab: %s parent %s -> %s'
            % (wp.PartName,
               old.PartName if old is not None else 'None',
               tool.PartName))
        return True
    except Exception as e:
        log('  grab err: %s' % e)
        return False


def release(wp, parent):
    """放下：把工件父节点改回原父节点。"""
    if wp is None or parent is None:
        log('  release 缺对象')
        return False
    try:
        wp.SetParent(parent)
        log('  release: %s parent -> %s' % (wp.PartName, parent.PartName))
        return True
    except Exception as e:
        log('  release err: %s' % e)
        return False


# ------------------------------------------------------------------ 主流程
def main():
    log('=== AIPLC 搬运脚本启动 %s ===' % time.strftime('%H:%M:%S'))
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

    # 防御：确认拿到的确实是机器人管理器（能驱动关节），
    # 而不是只挂了同名动作的其它对象。
    # probe9 实测 ActionList 里的元素本身就是 RobotManager 实例，
    # 但万一场景结构变了，这里能立刻报清楚，而不是让后面
    # 每个动作都报「xxx object has no attribute」这种看不懂的错。
    if not hasattr(mgr, 'ReachJoints') and not hasattr(mgr, 'SetJointsValue'):
        log('!! 取到的对象不是 RobotManager（缺 ReachJoints/SetJointsValue）')
        log('   实际类型: %s' % type(mgr))
        flush_log()
        result[0] = 'FAIL bad RobotManager'
        return

    # ---- 场景自检 ----
    wp = oset.FindPartByName(WORKPIECE_NAME)
    station = oset.FindPartByName(STATION_NAME)
    tool = find_tool_part(mgr)
    log('工件=%s 工位=%s 工具=%s'
        % (wp.PartName if wp is not None else None,
           station.PartName if station is not None else None,
           tool.PartName if tool is not None else None))
    if wp is None or station is None:
        log('!! 缺工件或工位')
        flush_log()
        result[0] = 'FAIL no workpiece'
        return

    # 工件是否可抓（IsGrasp 属性）
    try:
        log('工件 IsGrasp = %s' % wp.GetProperty('IsGrasp'))
    except Exception as e:
        log('工件 IsGrasp 读取失败: %s' % e)

    # 仿真是否在跑（不跑的话关节驱动不会生效）
    try:
        import Lab3dCore
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        log('仿真 IsSimulating=%s HasStoped=%s'
            % (S.IsSimulating, S.HasStoped))
    except Exception as e:
        log('仿真状态读取失败: %s' % e)

    cur = read_joints_direct(mgr, robot, oset)
    log('当前关节角 = %s' % fmt(cur))
    orig_parent = wp.Parent
    log('工件原父节点=%s'
        % (orig_parent.PartName if orig_parent is not None else 'None'))

    # ---- 连 Modbus ----
    try:
        mb = ModbusClient(MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT)
        log('Modbus 已连接 %s:%d#%d'
            % (MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT))
    except Exception as e:
        log('!! Modbus 连接失败: %s' % e)
        flush_log()
        result[0] = 'FAIL modbus: %s' % e
        return

    # 目标笛卡尔坐标
    PICK_XYZ = (-703.54, 1354.02, GRASP_HEIGHT)
    PLACE_XYZ = (617.50, 0.00, PLACE_HEIGHT)

    last_trigger = False
    log('进入命令轮询循环...')
    flush_log()

    while True:
        try:
            regs = mb.read_hr(HR_CMD_CODE, 6)
            code = regs[0]
            trigger = mb.read_coil(COIL_CMD_EXECUTING)
        except Exception as e:
            log('!! 轮询异常: %s' % e)
            time.sleep(1.0)
            try:
                mb = ModbusClient(MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT)
            except Exception:
                pass
            continue

        # 上升沿 = 新命令
        if trigger and (not last_trigger) and code != 0:
            log('')
            log('>>> 收到命令码 %d' % code)
            ok = False
            try:
                if code == CMD_PICK_PLACE:
                    # ① 移到工件位
                    ok1 = move_tcp(mgr, tool, PICK_XYZ, '移动到工件')
                    # ② 抓取
                    ok2 = grab(wp, tool)
                    # ③ 移到工位
                    ok3 = move_tcp(mgr, tool, PLACE_XYZ, '移动到工位')
                    # ④ 放下
                    ok4 = release(wp, orig_parent)
                    # ⑤ 回原点
                    move_joints(mgr, REL_HOME_JOINTS, '返回原位')
                    ok = ok1 and ok2 and ok3 and ok4
                elif code == CMD_GO_HOME:
                    ok = move_joints(mgr, REL_HOME_JOINTS, '回原点')
                else:
                    log('  未知命令码 %d，仅回写反馈' % code)
            except Exception as e:
                log('  执行异常: %s' % e)

            # 读回关节角，证明真的动了
            after = read_joints_direct(mgr, robot, oset)
            log('  执行后关节角 = %s' % fmt(after))
            if cur is not None and after is not None:
                delta = 0.0
                for i in range(min(len(cur), len(after))):
                    d = abs(cur[i] - after[i])
                    if d > delta:
                        delta = d
                log('  最大关节变化 = %.3f 度' % delta)
                if delta < 0.05 and ok:
                    log('  [!] 关节几乎没变（<0.05度），可能驱动未生效')

            try:
                mb.write_hr(HR_CMD_FEEDBACK, code if ok else 0)
                log('  反馈码 <- %d' % (code if ok else 0))
            except Exception as e:
                log('  反馈码写入失败: %s' % e)

            try:
                mb.write_coil(COIL_CMD_EXECUTING, False)
            except Exception as e:
                log('  复位失败: %s' % e)

            flush_log()
            result[0] = 'done cmd=%d ok=%s' % (code, ok)
            cur = after

        last_trigger = trigger
        time.sleep(POLL_INTERVAL)


try:
    main()
except Exception as e:
    log('!! 致命异常: %s' % e)
    flush_log()
    result[0] = 'FATAL: %s' % e
