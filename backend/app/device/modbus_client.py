"""
Modbus 设备通信层 —— 封装 pymodbus，提供业务语义方法

这个文件是「后端」与「现场设备」之间的唯一通道。
上层业务逻辑（services）和接口层（api）都只调用这里的方法，
不直接碰 pymodbus，这样将来换协议、换库只改这一个文件。

职责：
  1. 连接管理（连接、断开、重连）
  2. 读传感器：温度 / 电压 / 电流（REAL 双寄存器，自动解码）
  3. 写控制：机器人启停 / 夹爪闭合（线圈）
  4. 读物料到位信号
  5. 统计每次操作的耗时，用于验证大赛的三个性能指标
"""

import logging
import time
from typing import Optional

from backend.app.device import config
from backend.app.device.codec import decode_real

logger = logging.getLogger(__name__)


class ModbusDeviceClient:
    """
    Modbus TCP 客户端封装（单例模式）

    用法：
        client = ModbusDeviceClient()
        client.connect()
        data = client.read_sensors()
        client.write_coil(config.ADDR_ROBOT_RUNNING, True)
        client.disconnect()
    """

    # 类级单例：整个后端共用一个连接，避免反复建链
    _instance: Optional["ModbusDeviceClient"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        """初始化，只跑一次。"""
        if getattr(self, "_initialized", False):
            return
        from pymodbus.client import ModbusTcpClient

        # pymodbus 3.x 里 slave 参数已改名为 device_id，这里统一在底层传
        self._client = ModbusTcpClient(
            config.HOST, port=config.PORT, timeout=config.TIMEOUT
        )
        self._connected = False
        # 耗时统计：记录最近若干次操作耗时（毫秒）
        self._latencies: list[float] = []
        self._initialized = True
        logger.info("ModbusDeviceClient 初始化完成: %s:%s",
                    config.HOST, config.PORT)

    # ================= 连接管理 =================

    def connect(self) -> bool:
        """
        建立到从站的 TCP 连接。

        返回 True 表示连上了，False 表示失败。
        失败时会在日志里写明可能原因，方便现场排查。
        """
        if self._connected:
            return True

        ok = self._client.connect()
        self._connected = ok
        if ok:
            logger.info("已连接到 Modbus 从站 %s:%s", config.HOST, config.PORT)
        else:
            logger.error(
                "连接失败 %s:%s —— 请确认："
                "1) 从站模拟器是否已启动；"
                "2) 端口是否为 %s；3) 防火墙是否拦截",
                config.HOST, config.PORT, config.PORT
            )
        return ok

    def disconnect(self) -> None:
        """断开连接，释放 socket。"""
        self._client.close()
        self._connected = False
        logger.info("已断开与 Modbus 从站的连接")

    @property
    def connected(self) -> bool:
        """当前是否处于已连接状态。"""
        return self._connected

    # ================= 内部工具 =================

    def _ensure_connected(self) -> bool:
        """确保连接可用，不可用则尝试重连一次。"""
        if self._connected:
            return True
        return self.connect()

    def _timed(self, func, *args, **kwargs):
        """
        执行一次 Modbus 操作并记录耗时。

        这是验证「指令下发 <=100ms、状态回传 <=200ms」指标的关键：
        每次调用都会把耗时毫秒数记进 _latencies 环形缓冲。
        """
        t0 = time.perf_counter()
        try:
            result = func(*args, **kwargs)
        finally:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._latencies.append(elapsed_ms)
            # 只保留最近 200 条，防止内存无限增长
            if len(self._latencies) > 200:
                self._latencies = self._latencies[-200:]

        # 异常响应也算一次操作，要记录成功/失败
        if result is not None and hasattr(result, "isError") and result.isError():
            raise ModbusError(str(result))
        return result

    # ================= 读传感器 =================

    def read_sensors(self) -> dict:
        """
        一次读取三个传感器值（温度/电压/电流）。

        实现方式：一次 FC03 读 6 个寄存器，再按REAL 规则拆成三组。
        好处：只用1 个报文就能拿全三个值，减少通信次数、满足高频采集指标。

        返回：
            {"temp_1": 25.5, "voltage_1": 220.0, "current_1": 3.75}
        异常：
            连接失败或 Modbus 异常时抛 ModbusError
        """
        if not self._ensure_connected():
            raise ModbusError("未连接到从站，无法读取传感器")

        # 一次读 6 个寄存器：HR0~1 温度、HR2~3 电压、HR4~5 电流
        rr = self._timed(
            self._client.read_holding_registers,
            address=config.ADDR_TEMP, count=6, device_id=config.SLAVE_ID
        )
        regs = rr.registers

        return {
            "temp_1": round(decode_real(
                regs[config.ADDR_TEMP: config.ADDR_TEMP + 2],
                config.BYTE_ORDER), 2),
            "voltage_1": round(decode_real(
                regs[config.ADDR_VOLTAGE: config.ADDR_VOLTAGE + 2],
                config.BYTE_ORDER), 2),
            "current_1": round(decode_real(
                regs[config.ADDR_CURRENT: config.ADDR_CURRENT + 2],
                config.BYTE_ORDER), 2),
            "raw_registers": regs,
        }

    # ================= 读物料信号 =================

    def read_material_arrived(self) -> bool:
        """
        读 Coil 0 物料到位信号。

        返回 True 表示物料已到位。
        """
        if not self._ensure_connected():
            raise ModbusError("未连接到从站，无法读取物料信号")

        rr = self._timed(
            self._client.read_coils,
            address=config.ADDR_MATERIAL_ARRIVED, count=1,
            device_id=config.SLAVE_ID
        )
        return bool(rr.bits[0])

    # ================= 写控制 =================

    def write_coil(self, address: int, value: bool) -> bool:
        """
        写单个线圈（FC05）。

        参数：
            address : 线圈地址，取 config.ADDR_ROBOT_RUNNING / ADDR_GRIPPER_CLOSE
            value   : True=ON， False=OFF
        返回：True 表示写成功
        """
        if not self._ensure_connected():
            raise ModbusError("未连接到从站，无法写线圈")

        self._timed(
            self._client.write_coil,
            address=address, value=value, device_id=config.SLAVE_ID
        )
        logger.info("写线圈 address=%s -> %s", address, value)
        return True

    def set_robot_running(self, running: bool) -> bool:
        """机器人启停。指标：指令下发 <=100ms。"""
        return self.write_coil(config.ADDR_ROBOT_RUNNING, running)

    def set_gripper_close(self, closed: bool) -> bool:
        """夹爪闭合 / 张开。"""
        return self.write_coil(config.ADDR_GRIPPER_CLOSE, closed)

    # ================= 性能统计 =================

    def get_latency_stats(self) -> dict:
        """
        返回最近的操作耗时统计，用于前端展示与指标验证。

        返回字段：
            avg_ms  平均耗时
            max_ms  最大耗时
            min_ms  最小耗时
            count   样本数
        """
        if not self._latencies:
            return {"avg_ms": 0.0, "max_ms": 0.0, "min_ms": 0.0, "count": 0}
        return {
            "avg_ms": round(sum(self._latencies) / len(self._latencies), 2),
            "max_ms": round(max(self._latencies), 2),
            "min_ms": round(min(self._latencies), 2),
            "count": len(self._latencies),
        }

    def sample_once(self) -> dict:
        """
        执行一次完整采样：读传感器 + 读物料信号，并测量总耗时。

        用于「采集 >=10Hz」指标的验证：
        外部按固定间隔调用，统计每秒能采多少次。
        """
        t0 = time.perf_counter()
        sensors = self.read_sensors()
        material = self.read_material_arrived()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        return {
            "sensors": sensors,
            "material_arrived": material,
            "elapsed_ms": round(elapsed_ms, 2),
            "timestamp": time.time(),
        }


class ModbusError(Exception):
    """Modbus 通信异常（连接失败、从站返回异常等）。"""


# 模块级单例，供全项目复用
device_client = ModbusDeviceClient()