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
# 【驱动方式：官方 RobotUtil API + 运行时自标定】
#   · Lab3dCore.Lab3dPart.PartUtility.RobotUtil 是官方封装：
#       MoveTcpTarget / MoveJointsWithTcpTarget / ReachTcpTarget /
#       MoveJoints / ReachJoints /
#       GetJointsValueFromTcpTarget / GetTcpTargetFromJointsValue
#     文档明确写「如果仿真未开启，会自动开启仿真，操作完成后再关闭仿真」
#     ⇒ 自带仿真开关，比手工控制 Sim IPT 可靠。
#   · TCP 目标数组的长度与单位文档没写 ⇒ 脚本**运行时自标定**：
#       关节角 → TCP目标 → 平移+δ → 反算关节角 → 变了才算对（闭环验证）。
#   · 兜底 Common.DragTcpFromDragFrame：**单位是毫米**。
#
# 【★ 单位陷阱（现场故障根因）】
#   官方示例 settcpposition.py / getmatrix.py 里的 `mat[12] /= 1000`、`*= 1000`
#   是给 **rj（HedraSim）通道**用的 —— **那套是米**。
#   Lab3dCore.Common 这套**吃的是毫米**。
#   两套混用 ⇒ 坐标缩小 1000 倍 ⇒ 机器人几乎不动
#   ⇒ 现场表现就是「点了启动没反应」。**Common 路径不要除 1000。**
#
# 【目标坐标（基座系，mm）】
#   工件 Cuboid_1 相对基座 = (-387.1412, 1354.0158, 0)
#   工位 工作台    相对基座 = ( 933.8835,       0, 0)
#   （探针 3 实测 + 算术验证：GetTcpDragFrame(mgr,'Tool_1',Base_1)
#     恰等于 Tool_1 世界坐标 − 基座坐标 ⇒ 第三参数是参考系）
#
# 【Python 2 / 3 双兼容】
#   Sim IPT 内嵌解释器是 IronPython 2.7，但本文件刻意只用两边都合法的语法
#   （except X as e / print(...)），这样也能在本地 Py3 下做回归测试。
# ==============================================================================

import socket
import struct
import sys
import time

# ⚠️【2026-10-27】**`import clr` 不能放模块顶层**。
#   `clr` 是 Sim IPT 注入的模块，只在它的进程里存在；
#   放顶层 ⇒ 模块加载就抛 ModuleNotFoundError ⇒ main() 根本没被调用
#   ⇒ 现场表现是「点启动完全没反应」且无任何线索。
#   源文件里已经在 get_scene() 内部导入，本生成器**不再重复注入**。
#   （tools/check_sim_scripts.py 会静态拦这个问题。）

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


# -*- coding: utf-8 -*-
# ==============================================================================
# AIPLC 虚拟产线 · 闭环搬运脚本（Sim IPT 进程内运行）
# ==============================================================================
# 【它做什么】
#   在 Sim IPT 进程内读一次 Modbus 命令通道，若有「搬运取件」命令则：
#     1. 机器人移动到工件上方 → 下降到抓取位
#     2. 抓取工件（改父节点 = 模拟抓取）
#     3. 抬升 → 移动到工位 → 下降 → 放下
#     4. 回写反馈码（与命令码一致才算执行成功）
#   全程走 Modbus TCP，不依赖 Sim IPT 的信号 API。
#
# 【为什么自己写 Modbus 客户端】
#   官方脚本用 getModbus()/setModbus()，但这两个函数在本机不存在
#   （HedraSim.dll 缺失，import 就崩），所以反馈码恒为 0。
#   脚本跑在 Sim IPT 进程内（IronPython 2.7），装不了现代 pymodbus，
#   于是用原生 socket 手写 Modbus TCP —— 见 mbmini.py。
#
# 【★★ 驱动方式：官方 RobotUtil API + 运行时自标定】
#   2026-10-26 反射 Lab3dCore.xml 后发现官方封装 API 族：
#     Lab3dCore.Lab3dPart.PartUtility.RobotUtil
#       · MoveTcpTarget(mgr, tcpTarget, exJoints)   TCP 直线移动
#       · MoveJointsWithTcpTarget(mgr, tcp, ex)      TCP 关节方式移动
#       · ReachTcpTarget / MoveJoints / ReachJoints  其它驱动
#       · GetJointsValueFromTcpTarget / GetTcpTargetFromJointsValue  纯计算
#   文档明确写：**「如果仿真未开启，会自动开启仿真，操作完成后再关闭仿真」**
#   ⇒ 这套 API 自带仿真开关，比手工控制 Sim IPT 的开始/停止可靠得多。
#
#   ⚠️ 但 TCP 目标数组的**长度与单位文档里没写**，所以脚本**运行时自标定**：
#     关节角 → GetTcpTargetFromJointsValue → 得到当前 TCP 目标
#       → 判定长度（6/9/16）与单位（米/毫米）
#       → 平移 +δ → GetJointsValueFromTcpTarget → 看关节角变没变
#     **关节角变了 = 格式与单位都对上了**（闭环验证，不是猜）。
#     标定失败则退回 `Common.DragTcpFromDragFrame`（单位是**毫米**，别除 1000）。
#
# 【★★ 单位陷阱（现场故障根因）】
#   官方示例 `settcpposition.py` / `getmatrix.py` 里的 `mat[12] /= 1000`、`*= 1000`
#   是给 **`rj`（HedraSim）通道**用的 —— **那套是米**。
#   `Lab3dCore.Common` 这套**吃的是毫米**。
#   两套混用 ⇒ 坐标被缩小 1000 倍 ⇒ 机器人几乎不动
#   ⇒ 现场表现就是「点了启动没反应」。**Common 路径不要除 1000。**
#
# 【坐标系（探针 3 实测 + 算术验证）】
#   世界系（mm）：
#     机器人基座 = (-316.4002, 0, 0)
#     工件 Cuboid_1 = (-703.5414, 1354.0158, 0)
#     工位 工作台    = ( 617.4833, 0, 0)
#   基座系（mm，= 世界系 − 基座）：
#     工件 = (-387.1412, 1354.0158, 0)   ← 脚本用这套
#     工位 = ( 933.8835, 0, 0)
#   验证：`GetTcpDragFrame(mgr,'Tool_1',Base_1)` = [994.9036, -266.5836, 1460.0]
#         恰等于 Tool_1 世界坐标 − 基座坐标 ⇒ 第三参数是**参考系**，Base_1 = 基座系。
#
# 【Python 2 / 3 双兼容】内嵌解释器是 IronPython 2.7，
#   但本脚本刻意只用两边都合法的语法，
#   这样能在本地 Py3 用 mock 完整测控制流，不必每次开 GUI。
# ==============================================================================


# ⚠️【2026-10-27 修正】**`import clr` 不能放模块顶层**。
#   `clr` 是 Sim IPT 注入的模块，只在它的进程里存在；
#   放顶层 ⇒ 模块加载就抛 ModuleNotFoundError
#   ⇒ main() 根本没被调用 ⇒ 现场表现是「点启动完全没反应」且无任何线索。
#   ⇒ 挪进 get_scene() 里（真正要用时再导入）。
#   （检查器 tools/check_sim_scripts.py 会拦这个问题。）


result = ["OK", None, "None"]

# ★★ 脚本版本戳 —— **每次改脚本都要改这里**
#    用途：日志里打出来，一眼就知道 Sim IPT 跑的是哪一版。
#    背景：2026-10-27 用户重跑后报错一字不差 ——
#    磁盘文件已修好，但 Sim IPT 编辑器里还是**旧缓冲区内容**，
#    改磁盘它不知道 ⇒ 白跑一趟还以为是修复无效。
#    ⇒ 有版本戳就能立刻分辨「没生效」还是「真没修好」。
SCRIPT_VERSION = 'v9-20261027-1720'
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

MOVE_SETTLE = 1.0        # 每次运动后等待时间（秒）

# ------------------------------------------------------------------ 目标位姿
# ★ 用**基座系**坐标（mm），已由探针 3 实测并算术验证。
#   工件 Cuboid_1 相对基座 = (-387.1412, 1354.0158, 0)
#   工位 工作台    相对基座 = ( 933.8835,       0, 0)
#
# ⚠️ 这两个值来自**当前场景布局**。若场景里挪动了工件/工位，
#    重新跑一次探针（probe_coordinates.py）更新即可。
PICK_XYZ = (-387.1412, 1354.0158, 0.0)   # 工件（基座系，mm）
PLACE_XYZ = (933.8835, 0.0, 0.0)          # 工位（基座系，mm）

# 抬升高度（基座系，mm）：先到工件正上方，再垂直下降，避免模型穿插。
APPROACH_Z = 250.0
# 工件上表面抬高量：抓取点比工件原点略高，补偿工件自身尺寸。
GRASP_DZ = 30.0
# 放置高度：比工位原点略高，物体不会陷进台面。
PLACE_DZ = 30.0

# 关节驱动兜底目标（度）。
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


def mkarr(vals):
    """
    把 Python list 转成真正的 `System.Array[float]`。

    ⚠️ IronPython **不会**自动把 list 转成 Double[]。
    探针 3 实测：`Common.CalFromDragFrame(list, ...)` 报
        TypeError: expected Array[float], got list
    ⇒ 所有吃 Double[] 的官方 API 都必须显式构造 System.Array[float]。

    ⚠️【2026-10-26 修正】若 `System` 模块不可用（本地 mock / 某些宿主），
       **不能抛异常** —— 那会让整个脚本在标定阶段就死掉，
       现场表现是「只写了三行日志就停住」。
       ⇒ 降级返回原 list：官方 API 可能因此报类型错，
         但那是**可读的错误信息**，比「脚本静默死掉」好得多。
    """
    try:
        import System
        return System.Array[float]([float(x) for x in vals])
    except Exception as e:
        log('  mkarr 降级为 list（System 不可用: %s）'
            % str(e).split('\n')[0][:60])
        return [float(x) for x in vals]


# ------------------------------------------------------------------ 场景访问
def get_scene():
    """返回 (World, ObjectSet)。"""
    # ⚠️ import clr 放这里（不是模块顶层）—— 理由见文件头注释
    import clr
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


# ------------------------------------------------------------------ 关节角
def read_joints(mgr):
    """
    读当前关节角（度）。

    ⚠️ 探针 3 实测：`Joint` part **没有** `jointValue` 属性
       （AttributeError: 'Joint' object has no attribute 'jointValue'）
       ⇒ 之前「jointValue 是公开字段」的结论对这个 part 不成立。
    ⇒ 唯一可靠的是 `mgr.GetJointsValue()`。
    """
    try:
        vals = mgr.GetJointsValue()
        if vals is not None and len(vals) > 0:
            return [float(x) for x in vals]
    except Exception as e:
        log('  GetJointsValue err: %s' % e)
    return None


# ------------------------------------------------------------------ 自标定
class TcpCalibration(object):
    """
    TCP 目标的**格式与单位**标定结果。

    为什么需要：官方 `RobotUtil` 的 TCP 目标数组
    文档只说「输入的 TCP 目标值数组」，**没写长度和单位**。
    猜错的后果很隐蔽：调用成功、返回成功，但机器人不动或乱动。

    ⇒ 用**闭环判定**：把目标平移加一个小量 δ，再反算关节角，
       关节角变了 ⇒ 数组格式与单位都对上了。

    ★★★【探针4 实测结论（2026-10-27，权威）】
    RobotUtil 的 TCP 目标数组是 **16 元素 = 4x4 矩阵展开**：
        [0..11]    旋转部分
        [12,13,14] 平移
        [15]       = 1.0
    实测：GetTcpTargetFromJointsValue → [0,0,-1, 0,0.309,0.951, 0,0.951,-0.309,
                                        0,0,0, 979.588, -318.287, 1460.000, 1.0]
    ⇒ 平移 Z=1460.000，臂展 1.85m ⇒ **单位是毫米**
    ⇒ 且与 `GetTcpDragFrame(mgr,'Tool_1',Base_1)` **完全相等**
      ⇒ **RobotUtil 的 TCP 目标 = 基座系**（不是世界系）

    ⚠️ 曾误判为「6/9 元 + 米制」，那会导致两重错误：
       长度错 ⇒ 写不进平移分量；单位错 ⇒ 坐标缩小 1000 倍。

    为什么还保留运行时自标定：
    官方文档只说「输入的 TCP 目标值数组」，没写长度与单位；
    万一换场景/换版本契约变了，自标定能自动适配，
    而不是让脚本在错误的假设上静默失败。

    ★【scale 语义，钉死无歧义】
       `scale` = 目标数组里 **1 个单位代表多少毫米**
         · scale = 1.0    ⇒ 目标数组是毫米制 ⇒ 目标值 = 毫米值 ÷ 1
         · scale = 1000.0 ⇒ 目标数组是米制   ⇒ 目标值 = 毫米值 ÷ 1000
    """
    def __init__(self):
        self.ok = False
        self.length = 0
        # ★ 16 元素 4x4 ⇒ 平移在 [12][13][14]（探针4 实测）
        self.pos_idx = (12, 13, 14)
        # ★ scale = 目标数组 1 单位对应的毫米数
        #   1.0    ⇒ 目标数组是毫米制（**探针4 实测值**）
        #   1000.0 ⇒ 目标数组是米制
        self.scale = 1.0
        self.base_tcp = None         # 当前 TCP 目标（原始 16 元素数组）
        self.joints = None           # 当前关节角
        self.note = 'not calibrated'


def calibrate_tcp(mgr, RobotUtil):
    """
    运行时标定 TCP 目标数组的格式与单位。**纯计算，不产生运动。**

    返回 TcpCalibration。
    """
    cal = TcpCalibration()
    cal.joints = read_joints(mgr)
    if cal.joints is None:
        cal.note = 'cannot read joints'
        return cal

    # --- 拿到当前 TCP 目标 ---
    tcp = None
    for label, arg in (('Array', mkarr(cal.joints)), ('list', cal.joints)):
        try:
            r = RobotUtil.GetTcpTargetFromJointsValue(mgr, arg, None)
            if r is not None and len(r) >= 3:
                tcp = [float(x) for x in r]
                log('  标定：GetTcpTargetFromJointsValue(%s) -> %s (len=%d)'
                    % (label, fmt(tcp), len(tcp)))
                break
        except Exception as e:
            log('  标定：GetTcpTargetFromJointsValue(%s) err: %s'
                % (label, str(e).split('\n')[0][:90]))
    if tcp is None:
        cal.note = 'GetTcpTargetFromJointsValue failed'
        return cal

    cal.length = len(tcp)
    cal.base_tcp = tcp

    # --- 判定平移分量下标 ---
    # 6 元 = [x,y,z,rx,ry,rz]；9 元 = [x,y,z,qx,qy,qz,qw] 或 [x,y,z,rx,ry,rz,...]；
    # 16 元 = 4x4 矩阵展开 ⇒ 平移在 [12][13][14]
    if cal.length == 16:
        cands = [(12, 13, 14)]
    else:
        cands = [(0, 1, 2)]
        if cal.length == 9:
            cands.append((3, 4, 5))

    # --- 单位初判 ---
    # ★ scale = 目标数组里 1 个单位代表多少毫米
    #   目标数组是**毫米** ⇒ 数值在 100~2000 ⇒ scale = 1.0
    #   目标数组是**米**   ⇒ 数值在 0.x~1.x ⇒ scale = 1000.0
    # IRB2600 臂展 1.85m ⇒ 米制 TCP 平移落在 0.x~1.x，毫米制落在 100~2000。
    idx = cands[0]
    try:
        mag = max(abs(float(tcp[i])) for i in idx)
    except Exception:
        mag = 0.0
    if mag > 50.0:
        scales = [1.0]          # 数值是毫米量级 ⇒ 目标数组是毫米制
    elif mag < 5.0:
        scales = [1000.0]       # 数值是米量级   ⇒ 目标数组是米制
    else:
        scales = [1.0, 1000.0]
    log('  标定：平移下标候选=%s，量级=%.4f，scale 候选=%s'
        % (cands, mag, scales))

    # --- 闭环判定：对每个 (下标, scale) 组合试一次 ---
    # 判据：把目标平移加一个**物理上有意义**的量（10mm），
    #       再反算关节角 —— 关节角变了 ⇒ 该组合的格式与单位都对。
    #
    # ⚠️ 【2026-10-26 修正】δ 一开始取的是 0.1（单位制），
    #    即 0.1mm —— 位移太小，IK 解出来关节只动 0.005 度，
    #    低于 0.01 的判定阈值 ⇒ **标定误判为失败** ⇒ 退回兜底路径。
    #    ⇒ δ 必须是「真实机器人动得出来」的量。
    #    这里用 10（目标数组单位）⇒ 毫米制下就是 10mm。
    best = None
    for pi in cands:
        for sc in scales:
            test = list(tcp)
            try:
                test[pi[0]] = float(test[pi[0]]) + 10.0
            except Exception:
                continue
            try:
                j2 = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(test), None)
                if j2 is None or len(j2) < len(cal.joints):
                    continue
                j2 = [float(x) for x in j2]
            except Exception as e:
                log('  标定：GetJointsValueFromTcpTarget(下标%s, scale%s) err: %s'
                    % (pi, sc, str(e).split('\n')[0][:80]))
                continue
            delta = 0.0
            for i in range(len(cal.joints)):
                d = abs(cal.joints[i] - j2[i])
                if d > delta:
                    delta = d
            log('  标定：下标=%s scale=%-7s → 关节角变化 %.4f 度  %s'
                % (pi, sc, delta, 'OK' if delta > 0.001 else '无效'))
            if delta > 0.001:
                best = (pi, sc)
                break
        if best:
            break

    if best is None:
        cal.note = 'no (index, scale) combination changed joints'
        log('  标定失败：没有任何 (下标,scale) 组合能让关节角变化')
        return cal

    cal.pos_idx = best[0]
    cal.scale = best[1]
    cal.ok = True
    cal.note = ('len=%d pos_idx=%s scale=%s (%s)'
                % (cal.length, cal.pos_idx, cal.scale,
                   '毫米制' if cal.scale == 1.0 else '米制'))
    log('  ★ 标定成功：%s' % cal.note)
    return cal


def build_tcp_target(cal, xyz_mm):
    """
    按标定结果构造 TCP 目标数组。

    ★★【单位定义（钉死，不许含糊）】
       `cal.scale` = **目标数组里 1 个单位代表多少毫米**。
         · scale = 1.0    ⇒ 目标数组用**毫米** ⇒ 目标值 = 毫米值 ÷ 1
         · scale = 1000.0 ⇒ 目标数组用**米**   ⇒ 目标值 = 毫米值 ÷ 1000
       公式恒为：`目标值 = 毫米值 ÷ cal.scale`

    ⚠️⚠️ 【2026-10-26 二次修正】之前这里把「单位标签」和「除数」混为一谈：
       明明判定出「目标数组是毫米制」，却用 `毫米值 ÷ 1000` 去构造目标
       ⇒ 坐标被缩小 1000 倍 ⇒ 机器人几乎不动
       ⇒ 现场表现就是「点了启动没反应」。
       ⇒ 现在语义唯一，并用测试锁死：
          首个 TCP 目标必须等于 (-387.1412, 1354.0158, 250)（基座系毫米值）。

    ★ 只改平移分量，**姿态沿用当前值** ——
      姿态没有可靠来源（需要示教），沿用当前姿态最稳。
    """
    target = list(cal.base_tcp)
    i0, i1, i2 = cal.pos_idx
    # cal.scale = 目标数组 1 单位对应的毫米数
    #   scale=1.0   ⇒ 目标数组是毫米 ⇒ 目标值 = 毫米值 / 1
    #   scale=1000.0⇒ 目标数组是米   ⇒ 目标值 = 毫米值 / 1000
    target[i0] = float(xyz_mm[0]) / cal.scale
    target[i1] = float(xyz_mm[1]) / cal.scale
    target[i2] = float(xyz_mm[2]) / cal.scale
    return target


# ------------------------------------------------------------------ 运动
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


def _call_with_timeout(mgr, fn, label, timeout_s=20.0):
    """
    在**后台线程**里调驱动 API，主线程轮询关节角。

    【为什么必须放线程里】
    2026-10-27 14:29 实测：`MoveTcpTarget` 之后日志停了 13 分钟，
    机器人没动 ⇒ 它**阻塞**了。
    而 Sim IPT 的仿真循环跑在 **GUI 消息循环**里 ——
    脚本在 GUI 线程同步执行 ⇒ 脚本等仿真推进、GUI 等脚本返回 ⇒ 死等。
    ⇒ 把调用挪到线程，主线程 `time.sleep` 让出消息循环，
       仿真才有机会推进。

    返回 (是否完成, 是否检测到关节变化)
    """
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
        d = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）' % (label, d, time.time() - t0))
                flush_log()
                # 变化了就认为驱动成功，但线程可能还在跑 —— 不等它
                return True, True
        if state['done']:
            break
    if state['err'] is not None:
        log('    %s 异常: %s' % (label, str(state['err']).split('\n')[0][:120]))
    else:
        log('    %s %s（耗时 %.1fs，关节变化 %.4f 度）'
            % (label, '已返回' if state['done'] else '超时未返回',
               time.time() - t0, best))
    flush_log()
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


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


def _call_with_timeout(mgr, fn, label, timeout_s=20.0):
    """
    在**后台线程**里调驱动 API，主线程轮询关节角。

    【为什么必须放线程里】
    2026-10-27 14:29 实测：`MoveTcpTarget` 之后日志停了 13 分钟，
    机器人没动 ⇒ 它**阻塞**了。
    而 Sim IPT 的仿真循环跑在 **GUI 消息循环**里 ——
    脚本在 GUI 线程同步执行 ⇒ 脚本等仿真推进、GUI 等脚本返回 ⇒ 死等。
    ⇒ 把调用挪到线程，主线程 `time.sleep` 让出消息循环，
       仿真才有机会推进。

    返回 (是否完成, 是否检测到关节变化)
    """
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
        d = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）' % (label, d, time.time() - t0))
                flush_log()
                # 变化了就认为驱动成功，但线程可能还在跑 —— 不等它
                return True, True
        if state['done']:
            # ★ 线程已结束 ⇒ **再读一次关节角**。
            #   线程刚结束时，关节变化可能还没被上一轮轮询看到
            #   （mock 里 ReachJoints 立即返回 + 改关节角，
            #     主线程下一次轮询才看得到）
            #   ⇒ 不补这一次读，会误判「没动」⇒ 白试后面的候选。
            d2 = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
            if d2 > best:
                best = d2
            if best > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）'
                    % (label, best, time.time() - t0))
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
    # ★ 线程已结束 ⇒ join 一下，避免残留线程被误判为「死循环」
    if state['done']:
        try:
            th.join(0.5)
        except Exception:
            pass
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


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


def _call_with_timeout(mgr, fn, label, timeout_s=20.0):
    """
    在**后台线程**里调驱动 API，主线程轮询关节角。

    【为什么必须放线程里】
    2026-10-27 14:29 实测：`MoveTcpTarget` 之后日志停了 13 分钟，
    机器人没动 ⇒ 它**阻塞**了。
    而 Sim IPT 的仿真循环跑在 **GUI 消息循环**里 ——
    脚本在 GUI 线程同步执行 ⇒ 脚本等仿真推进、GUI 等脚本返回 ⇒ 死等。
    ⇒ 把调用挪到线程，主线程 `time.sleep` 让出消息循环，
       仿真才有机会推进。

    返回 (是否完成, 是否检测到关节变化)
    """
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
        d = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）' % (label, d, time.time() - t0))
                flush_log()
                # 变化了就认为驱动成功，但线程可能还在跑 —— 不等它
                return True, True
        if state['done']:
            # ★ 线程已结束 ⇒ **再读一次关节角**。
            #   线程刚结束时，关节变化可能还没被上一轮轮询看到
            #   （mock 里 ReachJoints 立即返回 + 改关节角，
            #     主线程下一次轮询才看得到）
            #   ⇒ 不补这一次读，会误判「没动」⇒ 白试后面的候选。
            d2 = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
            if d2 > best:
                best = d2
            if best > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）'
                    % (label, best, time.time() - t0))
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
    # ★ 线程已结束 ⇒ join 一下，避免残留线程被误判为「死循环」
    if state['done']:
        try:
            th.join(0.5)
        except Exception:
            pass
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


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


def _call_with_timeout(mgr, fn, label, timeout_s=20.0):
    """
    在**后台线程**里调驱动 API，主线程轮询关节角。

    【为什么必须放线程里】
    2026-10-27 14:29 实测：`MoveTcpTarget` 之后日志停了 13 分钟，
    机器人没动 ⇒ 它**阻塞**了。
    而 Sim IPT 的仿真循环跑在 **GUI 消息循环**里 ——
    脚本在 GUI 线程同步执行 ⇒ 脚本等仿真推进、GUI 等脚本返回 ⇒ 死等。
    ⇒ 把调用挪到线程，主线程 `time.sleep` 让出消息循环，
       仿真才有机会推进。

    返回 (是否完成, 是否检测到关节变化)
    """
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
        d = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）' % (label, d, time.time() - t0))
                flush_log()
                # 变化了就认为驱动成功，但线程可能还在跑 —— 不等它
                return True, True
        if state['done']:
            # ★ 线程已结束 ⇒ **再读一次关节角**。
            #   线程刚结束时，关节变化可能还没被上一轮轮询看到
            #   （mock 里 ReachJoints 立即返回 + 改关节角，
            #     主线程下一次轮询才看得到）
            #   ⇒ 不补这一次读，会误判「没动」⇒ 白试后面的候选。
            d2 = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
            if d2 > best:
                best = d2
            if best > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）'
                    % (label, best, time.time() - t0))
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
    # ★ 线程已结束 ⇒ join 一下，避免残留线程被误判为「死循环」
    if state['done']:
        try:
            th.join(0.5)
        except Exception:
            pass
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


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


def _call_with_timeout(mgr, fn, label, timeout_s=20.0):
    """
    在**后台线程**里调驱动 API，主线程轮询关节角。

    【为什么必须放线程里】
    2026-10-27 14:29 实测：`MoveTcpTarget` 之后日志停了 13 分钟，
    机器人没动 ⇒ 它**阻塞**了。
    而 Sim IPT 的仿真循环跑在 **GUI 消息循环**里 ——
    脚本在 GUI 线程同步执行 ⇒ 脚本等仿真推进、GUI 等脚本返回 ⇒ 死等。
    ⇒ 把调用挪到线程，主线程 `time.sleep` 让出消息循环，
       仿真才有机会推进。

    返回 (是否完成, 是否检测到关节变化)
    """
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
        d = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）' % (label, d, time.time() - t0))
                flush_log()
                # 变化了就认为驱动成功，但线程可能还在跑 —— 不等它
                return True, True
        if state['done']:
            # ★ 线程已结束 ⇒ **再读一次关节角**。
            #   线程刚结束时，关节变化可能还没被上一轮轮询看到
            #   （mock 里 ReachJoints 立即返回 + 改关节角，
            #     主线程下一次轮询才看得到）
            #   ⇒ 不补这一次读，会误判「没动」⇒ 白试后面的候选。
            d2 = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
            if d2 > best:
                best = d2
            if best > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）'
                    % (label, best, time.time() - t0))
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
    # ★ 线程已结束 ⇒ join 一下，避免残留线程被误判为「死循环」
    if state['done']:
        try:
            th.join(0.5)
        except Exception:
            pass
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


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


def _call_with_timeout(mgr, fn, label, timeout_s=20.0):
    """
    在**后台线程**里调驱动 API，主线程轮询关节角。

    【为什么必须放线程里】
    2026-10-27 14:29 实测：`MoveTcpTarget` 之后日志停了 13 分钟，
    机器人没动 ⇒ 它**阻塞**了。
    而 Sim IPT 的仿真循环跑在 **GUI 消息循环**里 ——
    脚本在 GUI 线程同步执行 ⇒ 脚本等仿真推进、GUI 等脚本返回 ⇒ 死等。
    ⇒ 把调用挪到线程，主线程 `time.sleep` 让出消息循环，
       仿真才有机会推进。

    返回 (是否完成, 是否检测到关节变化)
    """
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

    def _join_quiet():
        """线程结束后 join 一下 —— 否则残留线程会被误判为「死循环」。

        ⚠️【2026-10-27 16:45】**必须在每条 return 路径上调用**。
           之前只在最后那条路径 join，而「驱动成功」的早退路径
           （关节有变化）**没 join** ⇒ 线程残留 ⇒
           测试报「脚本已自行退出」失败 ⇒ 排查绕了半天。
        """
        if state['done']:
            try:
                th.join(0.5)
            except Exception:
                pass

    t0 = time.time()
    best = 0.0
    while time.time() - t0 < timeout_s:
        time.sleep(0.15)
        d = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）' % (label, d, time.time() - t0))
                flush_log()
                # 变化了就认为驱动成功，但线程可能还在跑 —— 不等它
                _join_quiet()
                return True, True
        if state['done']:
            # ★ 线程已结束 ⇒ **再读一次关节角**。
            #   线程刚结束时，关节变化可能还没被上一轮轮询看到
            #   （mock 里 ReachJoints 立即返回 + 改关节角，
            #     主线程下一次轮询才看得到）
            #   ⇒ 不补这一次读，会误判「没动」⇒ 白试后面的候选。
            d2 = _joints_delta(mgr, J0_SNAPSHOT[0] if J0_SNAPSHOT else [])
            if d2 > best:
                best = d2
            if best > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）'
                    % (label, best, time.time() - t0))
                flush_log()
                _join_quiet()
                return True, True
            break
    if state['err'] is not None:
        log('    %s 异常: %s' % (label, str(state['err']).split('\n')[0][:120]))
    else:
        log('    %s %s（耗时 %.1fs，关节变化 %.4f 度）'
            % (label, '已返回' if state['done'] else '超时未返回',
               time.time() - t0, best))
    flush_log()
    # ★ 线程已结束 ⇒ join 一下，避免残留线程被误判为「死循环」
    _join_quiet()
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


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

    # 1) ReachJoints —— ★ 实测唯一可用的（0.2s）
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
        RobotUtil.ReachJoints(mgr, mkarr(REL_HOME_JOINTS), None)
        log('  ReachJoints(回原点) 已返回')
        flush_log()
        return True
    except Exception as e:
        log('  回原点 err: %s: %s'
            % (type(e).__name__, str(e).split('\n')[0][:120]))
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


def move_tcp_dragframe(mgr, Common, xyz_mm, label):
    """
    兜底路径：`Common.DragTcpFromDragFrame`。

    ⚠️★ **单位是毫米，不要除 1000**！
       官方示例的 `/1000` 是给 `rj`（HedraSim）通道用的，那套是米；
       `Lab3dCore.Common` 这套吃毫米。
       除 1000 ⇒ 坐标缩小 1000 倍 ⇒ 机器人几乎不动
       ⇒ 现场表现就是「点了启动没反应」。

    ⚠️ 参考系：第三参数传 `Base_1`（基座系），
       因为本脚本的 PICK_XYZ / PLACE_XYZ 就是基座系坐标。
    """
    log('[motion] %s (DragFrame 兜底) 目标(基座系)=%s' % (label, fmt(xyz_mm)))
    flush_log()
    try:
        # ★ 参考系：必须用 `GetCurrentToolRelFrame(mgr)`。
        #   探针4 实测它返回 **Base_1**（基座系）—— 正好是本脚本要用的系。
        #   ⚠️ 不要用 `oset.FindPartByName('Base_1')`：
        #      探针4 实测 **返回 None**（FindPartByName 只认全路径名，
        #      而坐标系 part 的全路径是 'IRB 2600-12/1.85::Base_1'），
        #      拿不到就退成 None（世界系）⇒ 坐标系错 ⇒ 机器人跑偏。
        rel = None
        try:
            rel = Common.GetCurrentToolRelFrame(mgr)
        except Exception as e:
            log('  GetCurrentToolRelFrame err: %s' % str(e).split('\n')[0][:70])
        log('  参考系(rel) = %s'
            % (getattr(rel, 'PartName', 'None(world)') if rel is not None
               else 'None(world)'))

        log('  即将调用 GetTcpDragFrame...')
        flush_log()
        frame = Common.GetTcpDragFrame(mgr, 'Tool_1', rel)
        if frame is None or len(frame) < 16:
            log('  GetTcpDragFrame 返回异常: %s' % fmt(frame))
            flush_log()
            return False
        frame = list(frame)
        log('  当前拖拽帧平移 = [%s, %s, %s]'
            % (fmt([frame[12]]), fmt([frame[13]]), fmt([frame[14]])))
        # ★ 毫米直接写，不除 1000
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


# ------------------------------------------------------------------ 抓取
def find_mount_point(mgr, oset, Common):
    """
    找抓取时工件该挂到哪个 part。

    ⚠️⚠️ 探针 3 显示 `Tool_1` ~ `Tool_16` 的 `GetPositionInWorld()`
       **全部相同**（都是 [678.5034, -266.5836, 1460.0]）
       ⇒ 这些工具坐标系**当前都挂在默认位姿、没挂到机器人末端**。
       若把工件挂到不随机器人运动的 part，视觉上就是「工件不跟着走」，
       **抓取是假的**。

    ⇒ 优先级：
       1. RobotUtil.GetCurrentTool(mgr) —— 官方认定的当前工具
       2. 机器人子树里名字含 Flange/TCP/Tool 的 part
       3. ToolFrameList 里名字含 tool 的（排除 base）
       4. 都没有 → 退回 None（不抓取，只报告）

    ★★【探针4 实测（2026-10-27）—— 这段现在的真实情况】
      · `GetCurrentTool(mgr)` → **Tool_1**（可用！官方认定的当前工具坐标系）
      · `GetCurrentBase(mgr)`  → **Base_1**
      · `GetToolToFlangePos(mgr,'Tool_1')` = **单位矩阵**
        ⇒ Tool_1 与法兰**完全重合** ⇒ 抓取时挂到 Tool_1 = 挂到法兰，物理正确 ✔
      · ⚠️ `oset.FindPartByName('Tool_1')` / `('Base_1')` / `('Flange')`
        **全部返回 None**（FindPartByName 只认全路径名）
      · ⚠️ 机器人父子树里**没有** Flange / TCP / Tool_* 节点
        （只有 Axis1~Axis6 + Base_1~Base_16 + Root）
        ⇒ 场景里**没有**现成的法兰 part 可挂
        ⇒ **唯一正确的挂载点就是 GetCurrentTool 返回的 Tool_1**
    """
    # 1. 官方 API（探针4 实测可用，返回 Tool_1）
    try:
        import Lab3dCore
        RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
        t = RobotUtil.GetCurrentTool(mgr)
        if t is not None:
            nm = getattr(t, 'PartName', str(t))
            log('  末端挂载点 [官方GetCurrentTool] = %s' % nm)
            return t
    except Exception as e:
        log('  GetCurrentTool err: %s' % str(e).split('\n')[0][:80])

    # 2. 常见名字 —— ⚠️ 必须用**全路径名**（FindPartByName 只认全路径）
    for nm in ('IRB 2600-12/1.85::Flange', 'IRB 2600-12/1.85::TCP',
               'IRB 2600-12/1.85::Tool_1', 'Flange', 'TCP', 'Tool_1'):
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is not None:
            try:
                par = p.Parent.PartName if p.Parent else 'None'
            except Exception:
                par = '?'
            log('  末端挂载点 [按名 %s] parent=%s' % (nm, par))
            return p

    # 3. RobotManager 自己的工具坐标系清单（排除基座）
    try:
        lst = mgr.get_ToolFrameList()
        for i in range(len(lst)):
            tf = lst[i]
            nm = getattr(tf, 'PartName', '?')
            if 'base' not in nm.lower():
                log('  末端挂载点 [ToolFrameList] %s' % nm)
                return tf
    except Exception as e:
        log('  get_ToolFrameList err: %s' % str(e).split('\n')[0][:70])

    return None


def grab(wp, mount):
    """抓取：把工件父节点改成末端挂载点。"""
    if wp is None:
        log('  grab 缺工件')
        return False
    if mount is None:
        log('  grab 无挂载点 —— 跳过（工件会留在原处）')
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
    放下：把工件父节点改回落点。

    ⚠️【探针4 实测】工件 `Cuboid_1` 的**原父节点是 None**（不是「工作台」）
       ⇒ 挂回 None 等于「扔回场景根」，位置会乱。
    ⇒ 因此**落点优先用工位**（`工作台`），
      只有工位拿不到时才退回原父节点。
    """
    if wp is None:
        log('  release 缺工件')
        return False
    if parent is None:
        log('  release 无落点 —— 跳过（工件保持在末端）')
        return False
    try:
        wp.SetParent(parent)
        log('  release: %s parent -> %s'
            % (wp.PartName, getattr(parent, 'PartName', '?')))
        return True
    except Exception as e:
        log('  release err: %s' % str(e).split('\n')[0][:120])
        return False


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



# ------------------------------------------------------------------ 主流程
def main():
    log('=== AIPLC 搬运脚本启动 %s ===' % time.strftime('%H:%M:%S'))
    log('脚本版本: %s' % SCRIPT_VERSION)
    _sc = _selfcheck()
    log('自检: %s' % _sc)
    # ⚠️ 只有**明确检测到旧代码**才拦；无法自检时**继续跑**，
    #    不能因为检查手段不可用就把主流程卡死。
    if _sc.startswith('STALE'):
        flush_log()
        result[0] = _sc
        return
    # ⚠️ **第一时间落盘**。
    #   脚本里几个 Sim IPT 的 API 调用若长时间阻塞，
    #   后面所有日志都写不出来 ⇒ 现场只看到「点了没反应」，
    #   完全无从判断卡在哪一步。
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

    # ---- 场景自检 ----
    wp = oset.FindPartByName(WORKPIECE_NAME)
    station = oset.FindPartByName(STATION_NAME)
    log('工件=%s 工位=%s'
        % (wp.PartName if wp is not None else None,
           station.PartName if station is not None else None))
    if wp is None:
        log('!! 缺工件 %s' % WORKPIECE_NAME)
        flush_log()
        result[0] = 'FAIL no workpiece'
        return
    try:
        log('工件 IsGrasp = %s' % wp.GetProperty('IsGrasp'))
    except Exception as e:
        log('工件 IsGrasp 读取失败: %s' % e)

    # 仿真状态
    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        log('仿真 IsSimulating=%s HasStoped=%s'
            % (S.IsSimulating, S.HasStoped))
    except Exception as e:
        log('仿真状态读取失败: %s' % e)

    cur = read_joints(mgr)
    log('当前关节角 = %s' % fmt(cur))
    orig_parent = wp.Parent
    log('工件原父节点=%s'
        % (orig_parent.PartName if orig_parent is not None else 'None'))

    # ---- 落点（放下时的父节点）----
    # ⚠️【探针4 实测】工件原父节点是 **None** ⇒ 挂回 None = 扔回场景根，位置乱。
    # ⇒ 落点**优先用工位**（`工作台`），工位拿不到才退回原父节点。
    drop_target = station if station is not None else orig_parent
    log('放下落点 = %s'
        % (getattr(drop_target, 'PartName', 'None') if drop_target is not None
           else 'None'))

    mount = find_mount_point(mgr, oset, Common)
    log('末端挂载点 = %s'
        % (getattr(mount, 'PartName', 'None') if mount is not None else 'None'))

    # ---- TCP 目标格式自标定 ----
    log('')
    log('--- TCP 目标格式/单位自标定（纯计算，不产生运动）---')
    cal = calibrate_tcp(mgr, RobotUtil)
    log('标定结果: ok=%s %s' % (cal.ok, cal.note))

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

    # ---- 读命令通道（单次执行模式）----
    # ⚠️ **不能是 while True 死循环** —— 会堵死 Sim IPT 的 GUI 主线程，
    #    界面直接卡住（实测：进程 Responding=True 但 CPU 持续 100%）。
    #    持续闭环由**平台侧 ↔ 自研从站的六步握手**承担。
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
        log('  末端挂载点 = %s'
            % (getattr(mount, 'PartName', 'None') if mount is not None else 'None'))
        log('  当前关节角 = %s' % fmt(cur))
        log('  TCP 标定 = %s' % cal.note)
        flush_log()
        result[0] = 'idle code=%d trigger=%s cal=%s' % (code, trigger, cal.ok)
        return

    # ---- 有命令：执行一次完整动作链 ----
    log('')
    log('>>> 收到命令码 %d' % code)
    ok = False
    try:
        if code == CMD_PICK_PLACE:
            # ① 移到工件正上方
            pick_up = (PICK_XYZ[0], PICK_XYZ[1], APPROACH_Z)
            pick_at = (PICK_XYZ[0], PICK_XYZ[1], PICK_XYZ[2] + GRASP_DZ)
            place_up = (PLACE_XYZ[0], PLACE_XYZ[1], APPROACH_Z)
            place_at = (PLACE_XYZ[0], PLACE_XYZ[1], PLACE_XYZ[2] + PLACE_DZ)

            ok1 = _move(mgr, RobotUtil, Common, cal,
                        pick_up, '移动到工件上方')
            ok2 = _move(mgr, RobotUtil, Common, cal,
                        pick_at, '下降到抓取位')
            ok3 = grab(wp, mount)
            ok4 = _move(mgr, RobotUtil, Common, cal,
                        pick_up, '抓取后抬升')
            ok5 = _move(mgr, RobotUtil, Common, cal,
                        place_up, '移动到工位上方')
            ok6 = _move(mgr, RobotUtil, Common, cal,
                        place_at, '下降到放置位')
            ok7 = release(wp, drop_target)
            # ★★ 反馈码必须在「回原点」之前回写（2026-10-27 16:19 实测修正）
            #   之前顺序：release -> 回原点 -> 写反馈码。
            #   回原点用 MoveJoints 会阻塞 ⇒ 一卡住反馈码永远发不出去。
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
            if not ok8:
                log('  [!] 回原点未生效（不影响搬运成功判定）')
            ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6 and ok7
        elif code == CMD_GO_HOME:
            ok = _move_home(mgr, RobotUtil)
        else:
            log('  未知命令码 %d，仅回写反馈' % code)
    except Exception as e:
        log('  执行异常: %s' % str(e).split('\n')[0][:140])

    # 读回关节角，证明真的动了
    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    after = read_joints(mgr)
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

    # 反馈码已在「回原点之前」写过；这里不重复写（避免覆盖正确值）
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
    result[0] = 'done cmd=%d ok=%s' % (code, ok)


def _move(mgr, RobotUtil, Common, cal, xyz_mm, label):
    """
    统一的移动入口：优先官方 MoveTcpTarget（自带仿真开关），
    失败退回 Common.DragTcpFromDragFrame。
    """
    if cal is not None and cal.ok:
        if move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):
            return True
        log('  ⚠️ MoveTcpTarget 失败，退回 DragTcpFromDragFrame')
    if Common is not None:
        return move_tcp_dragframe(mgr, Common, xyz_mm, label)
    return False




try:
    main()
except Exception as e:
    log('!! 致命异常: %s' % e)
    flush_log()
    result[0] = 'FATAL: %s' % e
