# -*- coding: utf-8 -*-
"""
极简 Modbus TCP 客户端（**Python 2 / 3 双兼容**）

✅ 【2026-10-25 修正】本文件原写「Python 2 专用」，
   现已把 2 处 `except Exception, e` 改为 `except Exception as e`，
   **真正做到 Py2 / Py3 双兼容**。
   为什么要改：改成双兼容后，搬运脚本的 Modbus 通信层
   就能在**本地 Py3 环境**下用 mock 做完整控制流测试 ——
   不用每次都开 Sim IPT GUI 才能验证逻辑。
   `except X as e` 在 Python 2.6+ 与 3.x 都是合法语法，两边都不受影响。

为什么自己写而不用 pymodbus：
  Sim IPT 内置的是 IronPython 2.7，跑在 Sim IPT 进程内，
  装不了现代 pymodbus（3.x 不支持 Py2，2.x 早已停止维护）。
  而 Modbus TCP 的报文结构本身很简单：7 字节 MBAP 头 + PDU，
  手写几十行更可控，也省掉依赖问题。

它解决的核心问题：
  Sim IPT 官方脚本用 getModbus()/setModbus() 读写命令通道，
  但这两个函数在本机不存在（HedraSim.dll 缺失），
  导致闭环反馈码恒为 0。
  本模块用原生 socket 实现等价能力 —— 脚本由此能自己轮询命令码、
  自己回写反馈码，形成真正的双向闭环。

协议（Modbus TCP）：
  请求 MBAP = transaction_id(2) protocol_id(2) length(2) unit_id(1)
  长度字段 = 1(单位号) + PDU 长度
  响应 MBAP 同构，最后 1 字节是 unit_id

支持功能码：
  FC01 读线圈 / FC03 读保持寄存器 / FC05 写单线圈 / FC06 写单寄存器
"""

import socket
import struct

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
