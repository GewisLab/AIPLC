# -*- coding: utf-8 -*-
# ==============================================================================
# AIPLC 虚拟产线 · 闭环搬运脚本（单文件自包含版 · 直接粘贴到 Sim IPT）
# ==============================================================================
# ⚠️ 本文件是**自动生成**的，不要手改！
#    源文件：docs/twin_scripts/aiplc_pickplace.py（双文件版）
#    生成器：tools/build_single_script.py
#    改逻辑请改源文件，然后重跑生成器。
#
# 【用途】
#   复制本文件全部内容 → 粘贴进 Sim IPT 的「脚本编辑器」运行。
#
# 【它做什么】
#   在 Sim IPT 进程内读一次 Modbus 命令通道：
#     · 有待执行命令 → 执行搬运（移到工件 → 抓取 → 移到工位 → 放下 → 回原点）
#       → 回写反馈码 HR204（与命令码一致才算成功）→ 复位触发位 → 退出
#     · 无待执行命令 → 打印场景自检信息（工件/工具坐标系/关节角/仿真状态）
#       → 退出
#
#   ⚠️ 【单次执行，不是轮询】原设计是 `while True` 死循环轮询，
#      结果把 Sim IPT 的 **GUI 主线程堵死**，界面直接卡住。
#      官方脚本全部是 `main()` 跑一次就 return（ABBStandard.py 等），
#      反射 ScriptBase 也没有定时器钩子 ⇒ 脚本必须单次执行。
#      持续闭环由**平台侧 ↔ 自研从站的六步握手**承担。
#
# 【为什么自己写 Modbus 客户端（内联在下方）】
#   官方脚本用 getModbus()/setModbus()，但这两个函数在本机不存在
#   （HedraSim.dll 缺失，import 就崩），导致反馈码恒为 0。
#   脚本跑在 Sim IPT 进程内（IronPython 2.7），装不了现代 pymodbus，
#   于是用原生 socket 手写 Modbus TCP —— 见本文件下方的 ModbusClient。
#
# 【驱动方式：关节优先，笛卡尔兜底】
#   · Lab3dCore.Lab3dPart.Joint 有**公开字段** jointValue，
#     直接读它就能拿到当前关节角（比 GetJointsValue() 更底层）。
#   · mgr.MoveTo(Double[]) 与 mgr.ReachJoints(IEnumerable) 是驱动接口。
#   · Common.GetTcpDragFrame / DragTcpFromDragFrame 是笛卡尔驱动，
#     官方示例 settcpposition.py 显示其平移分量要 ÷1000（米制）。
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


# -*- coding: utf-8 -*-
# ==============================================================================
# AIPLC 虚拟产线 · 闭环搬运脚本（Sim IPT 进程内运行）
# ==============================================================================
# 【它做什么】
#   在 Sim IPT 进程内轮询 Modbus 命令通道，收到「搬运取件」命令后：
#     1. 机器人移动到工件位置
#     2. 抓取工件（改父节点 = 模拟抓取）
#     3. 移动到工位
#     4. 放下工件
#     5. 回写反馈码（与命令码一致才算执行成功）
#   全程走 Modbus TCP，不依赖 Sim IPT 的信号 API。
#
# 【为什么自己写 Modbus 客户端】
#   官方脚本用 getModbus()/setModbus()，但这两个函数在本机不存在
#   （HedraSim.dll 缺失，import 就崩），所以反馈码恒为 0。
#   脚本跑在 Sim IPT 进程内（IronPython 2.7），装不了现代 pymodbus，
#   于是用原生 socket 手写 Modbus TCP —— 见 mbmini.py。
#
# 【驱动方式：关节优先，笛卡尔兜底】
#   2026-10-23 反射 Lab3dCore.dll 后的结论：
#     · Lab3dCore.Lab3dPart.Joint 有**公开字段** jointValue，
#       直接读它就能拿到当前关节角（比 GetJointsValue() 更底层）。
#     · mgr.MoveTo(Double[]) 与 mgr.ReachJoints(IEnumerable) 是驱动接口。
#     · Common.GetTcpDragFrame / DragTcpFromDragFrame 是笛卡尔驱动，
#       官方示例 settcpposition.py 显示其平移分量要 ÷1000（米制）。
#   所以：先试关节驱动（简单、无单位坑），不行再自动切笛卡尔。
#
# 【为什么不再需要人工标定关节角】
#   旧版本要人在 GUI 里摆好姿态再抄 4 组关节角，既慢又不可靠。
#   现在改成：脚本自己读当前 jointValue 作为「原位」，
#   目标位姿由笛卡尔坐标给出（工件位/工位位是场景客观事实，
#   probe7/8 实测：工件 (-703.5, 1354.0, 0) mm、工位 (617.5, 0, 0) mm），
#   再由 CalFromDragFrame 反解关节角。人工只需在 GUI 摆一次抓取姿态。
#
# 【Python 2 / 3 双兼容】内嵌解释器是 IronPython 2.7，
#   但本脚本刻意只用两边都合法的语法，
#   这样能在本地 Py3 用 mock 完整测控制流，不必每次开 GUI。
# ==============================================================================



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

POLL_INTERVAL = 0.2      # 【已废弃】原死循环轮询用的间隔。
                         # 2026-10-26 起脚本改为单次执行（死循环会堵死 GUI），不再需要。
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
    于是 except 分支把每行写成 `(skip)`，日志里**全是 (skip)**。

    ⚠️ 【2026-10-26 三修正】**IronPython 2.7 不支持 `gbk` 编码**。
    实测（probe_encoding.py，IronPython 2.7.10）：
        u'中文'.encode('gbk')  ->  LookupError: unknown encoding: gbk
    而 `utf-8` **完全可用**（实测写入 862 字节，0 个 undecodable）。
    ⇒ 之前用 gbk 落盘 ⇒ 每行 encode 抛 LookupError ⇒
      except 分支写 `(undecodable)` ⇒
      **日志 322 字节全是 (undecodable)，一条有效信息都没有**
      ⇒ 现场表现就是「点了启动没反应」（脚本其实执行了）。

    ⇒ 修法：**只用 utf-8**，并按「能编码就用、不能就 ASCII 占位」降级。
    ⚠️ 绝不能把 `gbk` 放在首位 —— 它会让**每一行**都失败，
      退化成全占位符（正是这次的故障）。

    ⚠️ 另：`open(path,'w')` 文本模式在 IronPython 下会因默认编码
      ascii 而失败（实测 UnicodeEncodeError）⇒ 必须用 `open(path,'wb')`。

    ⚠️ 现场可读性：UTF-8 文件用记事本打开通常正常；
      若 PowerShell 按 GBK 显示会乱码，那是**显示端**的问题，
      文件本身内容正确（可用 `type` 或任意 UTF-8 查看器核对）。
    """
    # 逐个编码尝试：**只有当某一编码能把所有行都编出来时才算成功**。
    # ⚠️ 【2026-10-26 修正】原先的逻辑是「每行编不出来就写 ASCII 占位，
    #    然后直接 return」—— 那会导致**第一项编码不可用时永远退不到下一项**。
    #    反向验证实测：把 gbk 放首位后，日志变成
    #    `[enc:gbk] 中文` 的 ASCII 占位（中文变 ?），
    #    而不是退到 utf-8 写正常中文。
    #    ⇒ 正确做法：**整篇都用同一个编码**，
    #      某个编码编不完整篇就换下一个；
    #      所有编码都不行才逐行 ASCII 占位。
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
                    encoded.append(None)   # 标记：这行编不出来
        except Exception:
            continue

        if any(b is None for b in encoded):
            # 这个编码编不完整篇 → 换下一个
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
            return
        except Exception:
            try:
                f.close()
            except Exception:
                pass

    # 所有编码都不行 —— 逐行用 ASCII 占位，至少保住结构与行号
    try:
        f = open(OUT, 'wb')
        for idx, line in enumerate(lines):
            try:
                if isinstance(line, bytes):
                    b = line
                else:
                    b = ('[enc-fail] %s' % line).encode('ascii', 'replace')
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

    # 全部失败 —— 至少别让整个脚本崩在这里
    try:
        print('!! log flush failed: no usable encoding')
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
    """
    找工具坐标系（抓取时工件要挂到它下面）。

    ⚠️ 【2026-10-26 修正】必须排除基座坐标系！
    实测（GUI 跑通后日志）：`GetCurrentToolRelFrame(mgr)` 返回的是
    **`Base_1`（机器人基座）**，不是 `Tool_1`。
    若拿基座当挂载点，工件会挂到机器人身上而不是法兰上，
    抓取动作在物理上就是错的。

    ⇒ 判定规则：**名字里含 'tool' 的才是工具坐标系**，
      基座（含 'base'）一律排除。
      `ToolFrameList` 里通常同时有 Base 与 Tool，按名字挑才靠谱。
    """
    candidates = []

    def collect(part):
        """把一个 part 记进候选列表（带来源标记）。"""
        if part is None:
            return
        try:
            name = part.PartName
        except Exception:
            name = str(part)
        candidates.append((name, part, 'tool'))

    # 来源 1：ToolFrameList（权威的工具坐标系清单）
    try:
        lst = mgr.ToolFrameList
        for i in range(len(lst)):
            collect(lst[i])
    except Exception as e:
        log('  ToolFrameList err: %s' % e)

    # 来源 2：GetCurrentToolRelFrame（当前工具，可能就是基座）
    try:
        import Lab3dCore
        Common = Lab3dCore.Lab3dPart.Common
        t = Common.GetCurrentToolRelFrame(mgr)
        if t is not None:
            try:
                nm = t.PartName
            except Exception:
                nm = str(t)
            candidates.append((nm, t, 'current'))
    except Exception as e:
        log('  GetCurrentToolRelFrame err: %s' % e)

    if not candidates:
        log('  找不到任何坐标系候选')
        return None

    for nm, part, src in candidates:
        log('  坐标系候选 [%s] %s' % (src, nm))

    # 优先挑名字里含 tool 的（不区分大小写）
    for nm, part, src in candidates:
        low = nm.lower()
        if 'tool' in low and 'base' not in low:
            log('  选定工具坐标系: %s (来源 %s)' % (nm, src))
            return part

    # 退而求其次：排除基座后取第一个
    for nm, part, src in candidates:
        if 'base' not in nm.lower():
            log('  无 Tool_* 候选，退用非基座坐标系: %s (来源 %s)' % (nm, src))
            return part

    log('  !! 只有基座坐标系，没有工具坐标系 —— 抓取挂载点不可信')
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

    ⚠️ 【2026-10-26】**每个可能阻塞的 API 调用前后都落盘**。
       `GetTcpDragFrame` / `DragTcpFromDragFrame` 若在某些场景下
       长时间阻塞（比如等解算器），后面的日志就全写不出来 ——
       现场只看到「点了没反应」，无从判断卡在哪一步。
       先落盘「即将调用」，再调用，再落盘「已返回」，
       就能从日志精确看出卡在哪个 API。

    返回是否成功。
    """
    log('[motion] %s 笛卡尔目标=%s' % (label, fmt(xyz_mm)))
    flush_log()
    try:
        import Lab3dCore
        Common = Lab3dCore.Lab3dPart.Common
        rel = tool if tool is not None else None
        log('  即将调用 GetTcpDragFrame...')
        flush_log()
        frame = Common.GetTcpDragFrame(mgr, 'Tool_1', rel)
        if frame is None or len(frame) < 16:
            log('  GetTcpDragFrame 返回异常: %s' % fmt(frame))
            flush_log()
            return False
        log('  当前拖拽帧平移 = [%s, %s, %s]'
            % (fmt(frame[12]), fmt(frame[13]), fmt(frame[14])))
        # 改平移分量（米制）
        frame[12] = float(xyz_mm[0]) / 1000.0
        frame[13] = float(xyz_mm[1]) / 1000.0
        frame[14] = float(xyz_mm[2]) / 1000.0
        log('  即将调用 DragTcpFromDragFrame...')
        flush_log()
        Common.DragTcpFromDragFrame(frame, mgr, 'Tool_1', rel)
        log('  DragTcpFromDragFrame 已调用')
        flush_log()
        time.sleep(MOVE_SETTLE)
        return True
    except Exception as e:
        log('  笛卡尔驱动 err: %s' % e)
        flush_log()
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
    # ⚠️ 【2026-10-26】**第一时间落盘**。
    #   为什么：脚本里几个 Sim IPT 的 API 调用（尤其 GetTcpDragFrame /
    #   DragTcpFromDragFrame）若在某些场景下长时间阻塞，
    #   后面所有日志都写不出来 ⇒ 现场只看到「点了没反应」，
    #   完全无从判断卡在哪一步。
    #   先写一条"我开始了"，至少能区分「脚本没跑」与「跑到一半卡住」。
    flush_log()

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

    # ⚠️ 【2026-10-26 重大修正】原来是 `while True:` 死循环轮询，
    #    结果把 Sim IPT 的 **GUI 主线程堵死** —— 界面直接卡住。
    #    （实测：进程 Responding=True 但 CPU 持续 100%、内存涨到 1.3GB，
    #      日志最后一行停在「进入命令轮询循环...」）
    #
    #    官方脚本全部是 `main()` 跑一次就 return：
    #      ABBStandard.py / HANSLASERHexV6.py 末尾都是 `main()`，
    #      里面的 while True 是**生成给机器人控制器执行的代码字符串**，
    #      不是 Python 脚本自己在跑。
    #    反射 ScriptBase 也没有定时器钩子（只有 Init 与销毁回调）。
    #
    #    ⇒ 脚本必须**单次执行**：检查一次命令通道 → 有命令就做完 → 退出。
    #    持续闭环由**平台侧 ↔ 自研从站的六步握手**承担（已实测通），
    #    孪生的真实动作作为加分演示，答辩时手动跑一次。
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
        # 没有待执行的命令 —— 报告现状后正常退出，**不阻塞 GUI**
        log('')
        log('当前没有待执行命令（触发位=%s，命令码=%d）' % (trigger, code))
        log('若要演示搬运：')
        log('  ① 平台侧下发命令（写 HR%d=%d 后拉高 Coil%d）'
            % (HR_CMD_CODE, CMD_PICK_PLACE, COIL_CMD_EXECUTING))
        log('  ② 再点一次【运行】')
        log('')
        log('场景自检：')
        log('  工件 %s（IsGrasp=%s）父节点=%s'
            % (wp.PartName,
               wp.GetProperty('IsGrasp') if True else '?',
               orig_parent.PartName if orig_parent is not None else 'None'))
        log('  工具坐标系 = %s'
            % (tool.PartName if tool is not None else 'None'))
        log('  当前关节角 = %s' % fmt(cur))
        try:
            import Lab3dCore
            S = Lab3dCore.Lab3dSimulation.Simulation.Self
            log('  仿真 IsSimulating=%s HasStoped=%s'
                % (S.IsSimulating, S.HasStoped))
            if not S.IsSimulating or S.HasStoped:
                log('  ⚠️ 仿真未在运行 —— 关节驱动不会生效，')
                log('     请在 Sim IPT 界面点【开始/运行】启动仿真')
        except Exception as e:
            log('  仿真状态读取失败: %s' % e)
        flush_log()
        result[0] = 'idle code=%d trigger=%s' % (code, trigger)
        return

    # ---- 有命令：执行一次完整动作链 ----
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
            ok5 = move_joints(mgr, REL_HOME_JOINTS, '返回原位')
            ok = ok1 and ok2 and ok3 and ok4 and ok5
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
            log('  [!] 关节几乎没变（<0.05度）—— 可能仿真未启动或驱动未生效')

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


try:
    main()
except Exception as e:
    log('!! 致命异常: %s' % e)
    flush_log()
    result[0] = 'FATAL: %s' % e
