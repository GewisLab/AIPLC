"""
Modbus 设备通信层—— 封装 pymodbus，支持多设备并发

这个文件是「后端」与「现场设备」之间的唯一通道。
上层业务逻辑（services）和接口层（api）都只调用这里的方法，
不直接碰 pymodbus，这样将来换协议、换库只改这一个文件。

【Step26 改造说明】
原版是单例单设备（IP/端口/站号全部读 config.py）。
为满足官方 2.2.3「支持同时连接至少 3 台工业设备」，改为：

  1. ModbusDeviceClient 去单例化→ 一个实例 = 一台设备，
     由 DeviceProfile 决定连哪台（IP/端口/站号/地址映射）
  2. **向后兼容**：模块级仍导出 `device_client`（绑定当前档案），
     现有 data_service.py 的调用方式一行都不用改
  3. 新增 DeviceManager 管理多台设备，负责连接、并发指令、时序测量

为什么这样拆：
  - 单设备逻辑（读写线圈、解码REAL、耗时统计）本来就该复用
  - 「连哪台」是配置问题，交给档案，不该硬编码在通信层
  - 向后兼容保证改动不引入回归风险

职责：
  1. 连接管理（连接、断开、重连）
  2. 读传感器：温度 / 电压 / 电流（REAL 双寄存器，自动解码）
  3. 写控制：机器人启停 / 夹爪闭合 / 指示灯 / 风扇（线圈）
  4. 读物料到位信号
  5. 统计每次操作的耗时，用于验证大赛的三个性能指标
"""

import logging
import threading
import time
from collections import deque
from typing import List, Optional

from backend.app.device import config
from backend.app.device.codec import decode_real
from backend.app.device.device_profile import (
    ROLE_PLC,
    ROLE_ROBOT,
    DeviceProfile,
    describe_profiles,
    profile_store,
)

logger = logging.getLogger(__name__)


class ModbusError(Exception):
    """Modbus 通信异常（连接失败、从站返回异常等）。"""


class ModbusDeviceClient:
    """
    单台设备的 Modbus TCP 客户端。

    一个实例对应一台设备（由DeviceProfile 描述）。

    用法（多设备）：
        p = DeviceProfile(name="现场PLC", host="192.168.1.10", slave_id=1)
        cli = ModbusDeviceClient(p)
        cli.connect()
        data = cli.read_sensors()

    用法（单设备，向后兼容）：
        device_client.read_sensors()      # 内部绑定当前档案
    """

    def __init__(self, profile: Optional[DeviceProfile] = None):
        """
        初始化。

        参数：
            profile: 设备档案。传None 表示「跟随当前激活档案」，
                      这样 device_client 会在每次连接时读最新配置，
                      用户在页面上切换档案后无需重启后端。
        """
        from pymodbus.client import ModbusTcpClient

        self._profile = profile            # None = 跟随当前档案
        self._client: Optional[object] = None
        self._connected = False
        self._lock = threading.Lock()      # 同一设备的操作串行化
        # 延迟样本分读写两个桶（2026-10-21 拆分）。
        # 用 deque(maxlen=200) 而非 list：截断是原子的，
        # 不会出现「采样在重绑定时丢失」导致 max_ms 偏小、指标虚高的问题。
        self._latencies_read: deque = deque(maxlen=200)
        self._latencies_write: deque = deque(maxlen=200)
        self._connected_target = ""# 记录实际连到哪，便于排查
        self._rebuild_client(self._resolve_target())

    # ================= 档案解析 =================

    def _resolve_target(self) -> tuple:
        """
        解析出实际要连的 (host, port, slave_id)。

        有档案用档案的，没有就读当前激活档案，
        都没有才退回 config.py 的默认值（保证后端永远能起来）。
        """
        if self._profile is not None:
            p = self._profile
            return p.host, p.port, p.slave_id
        cur = profile_store.current()
        if cur is not None:
            return cur.host, cur.port, cur.slave_id
        return config.HOST, config.PORT, config.SLAVE_ID

    def _rebuild_client(self, target: Optional[tuple] = None) -> None:
        """
        （重）创建底层 pymodbus 客户端。

        换设备或改IP 后必须重建——pymodbus 的连接参数在构造时固定。
        """
        host, port, slave_id = target or self._resolve_target()
        from pymodbus.client import ModbusTcpClient

        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
        # pymodbus 3.x 里 slave 参数已改名为 device_id，这里统一在底层传
        self._client = ModbusTcpClient(host, port=port, timeout=config.TIMEOUT)
        self._host, self._port, self._slave_id = host, port, slave_id
        self._connected = False
        self._connected_target = f"{host}:{port}#{slave_id}"

    # ---------- 档案访问 ----------

    @property
    def profile(self) -> Optional[DeviceProfile]:
        """绑定的档案（可能为 None 表示跟随当前档案）。"""
        return self._profile

    @property
    def target(self) -> str:
        """
        当前连接目标字符串，格式 host:port#slave_id。

        实时从档案解析，而不是读上次连接的缓存——
        否则用户在页面切换档案后，状态栏会还显示旧设备的目标，
        现场会以为切换没生效（这是实测踩到的坑）。
        底层实际用的 host/port/slave_id 见 _host/_port/_slave_id。
        """
        host, port, slave_id = self._resolve_target()
        return f"{host}:{port}#{slave_id}"

    @property
    def link_target(self) -> str:
        """
        底层连接真正建立到的目标（未连接时为上次尝试值）。

        与 target 的区别：target 是「应该连哪」，link_target 是「实际连上了哪」。
        两者不一致说明连接未成功或尚未重建。
        """
        return self._connected_target

    @property
    def name(self) -> str:
        """设备显示名。"""
        if self._profile is not None:
            return self._profile.name
        cur = profile_store.current()
        return cur.name if cur else "未命名设备"

    def _map(self, kind: str, key: str) -> int:
        """
        查地址映射。

        取值顺序（从具体到通用）：
          1. 绑定档案的 address_map        —— 现场设备的真实映射
          2. 当前激活档案的 address_map     —— 换设备后无需重启
          3. 集成层契约 SIGNALS            —— 唯一数据源，旧档案自动获得新信号
          4. config.py 的兜底字典          —— 兼容更早的调用方

        为什么第 3 步不能省：
        契约新增信号（如命令通道的 minglingma）后，磁盘上已有的
        profiles.json 是旧版生成的，其 address_map 里没有这些键。
        若只在契约里加而不在这里兜底，旧档案会直接 KeyError ——
        用户看到的是「没有配置 xxx」，完全看不出是档案过期。
        让契约兜底后，旧档案无需手动迁移即可用上新信号。
        """
        p = self._profile
        if p is None:
            p = profile_store.current()
        if p is not None:
            table = p.address_map.get(kind, {})
            if key in table:
                return int(table[key])

        # 兜底：集成层契约（唯一数据源）
        contract_addr = self._contract_address(kind, key)
        if contract_addr is not None:
            return contract_addr

        # 兜底：config.py 的默认地址
        fallback = {
            ("coils", "material_arrived"): config.ADDR_MATERIAL_ARRIVED,
            ("coils", "robot_running"): config.ADDR_ROBOT_RUNNING,
            ("coils", "gripper_close"): config.ADDR_GRIPPER_CLOSE,
            ("holding_regs", "temp"): config.ADDR_TEMP,
            ("holding_regs", "voltage"): config.ADDR_VOLTAGE,
            ("holding_regs", "current"): config.ADDR_CURRENT,
            # 负载状态参数（2026-10-19 新增，推算值）
            ("holding_regs", "load"): config.ADDR_LOAD,
            # 机械臂六关节：只有 base，其余按间隔 2 推算
            ("holding_regs", "joint_a1"): config.ADDR_JOINT_BASE,
            # 原生速度/加速度（预留通道，目前 Sim IPT 未绑信号）
            ("holding_regs", "velocity"): config.ADDR_VELOCITY_BASE,
            ("holding_regs", "accel"): config.ADDR_ACCEL_BASE,
        }
        if (kind, key) in fallback:
            return fallback[(kind, key)]
        raise KeyError(f"设备 {self.name} 没有配置 {kind}.{key}")

    @staticmethod
    def _contract_address(kind: str, key: str) -> Optional[int]:
        """
        从集成层契约查一个信号的地址。

        返回 None 表示契约里没有这个信号（交给后续兜底处理）。
        契约导入失败时也返回 None —— 通信层不应因集成层问题而不可用。
        """
        try:
            from backend.app.integration import contract
        except Exception:  # noqa: BLE001 - 集成层异常不应阻断通信
            return None

        want = "coil" if kind == "coils" else "holding"
        for item in contract.SIGNALS:
            if item["kind"] == want and item["map_key"] == key:
                return int(item["address"])
        return None

    def _byte_order(self) -> str:
        """取该设备的 REAL 字节序。"""
        p = self._profile
        if p is None:
            p = profile_store.current()
        return p.byte_order if p is not None else config.BYTE_ORDER

    # ================= 连接管理 =================

    def connect(self) -> bool:
        """
        建立到从站的 TCP 连接。

        返回 True 表示连上了，False 表示失败。
        失败时会在日志里写明可能原因，方便现场排查。
        """
        if self._connected:
            return True

        host, port, slave_id = self._resolve_target()
        # 目标变了（用户切了档案或改了 IP）→ 重建再连
        if self._connected_target != f"{host}:{port}#{slave_id}":
            logger.info("连接目标变化 %s → %s:%s#%s，重建连接",
                        self._connected_target, host, port, slave_id)
            self._rebuild_client((host, port, slave_id))

        ok = False
        try:
            ok = bool(self._client.connect())
        except Exception as e:
            logger.error("连接异常 %s：%s", self._connected_target, e)
            ok = False

        self._connected = ok
        if ok:
            logger.info("已连接设备「%s」%s", self.name, self._connected_target)
        else:
            logger.error(
                "连接失败 %s（设备：%s）—— 请确认："
                "1) 从站是否已启动（双击 1_start_slave.bat）；"
                "2) IP:端口#站号是否与现场一致；3) 防火墙是否拦截",
                self._connected_target, self.name)
        return ok

    def disconnect(self) -> None:
        """断开连接，释放 socket。"""
        try:
            if self._client is not None:
                self._client.close()
        except Exception:
            pass
        self._connected = False
        logger.info("已断开设备「%s」%s", self.name, self._connected_target)

    def switch_profile(self, profile: DeviceProfile) -> bool:
        """
        换一台设备（先断后连）。

        这是「切换当前档案」的底层实现：
        页面点「连接」时调用，后端无需重启即可换设备。
        """
        self.disconnect()
        self._profile = profile
        self._rebuild_client((profile.host, profile.port, profile.slave_id))
        return self.connect()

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

    def _timed(self, func, *args, kind: str = "read", **kwargs):
        """
        执行一次 Modbus 操作并记录耗时。

        这是验证「指令下发 <=100ms、状态回传 <=200ms」指标的关键：
        每次调用都会把耗时毫秒数记进对应的环形缓冲。

        【2026-10-21 新增 kind 参数：读写分桶统计】
        原来读、写共用一个 _latencies 缓冲，导致两个指标的取值互相污染：

          - 状态回传指标判据是 max_ms <= 200ms（data_service.get_status）
            这个 max 取自混合缓冲，可能是一次**写**线圈耗时 150ms 造成的，
            于是「状态回传」被判不达标——可状态回传本身很快，
            指标是被一次无关的写操作冤枉的。
          - 反过来也成立：一次 190ms 的状态读取会污染 max_ms，
            让「指令下发」的口径变红。

        两项指标在赛题里是**各自独立**的取证项，混在一起算就等于
        拿一个指标去证明另一个，自证材料不可信。

        现在按 kind 分桶：
          kind="read"  -> _latencies_read   （状态回传用）
          kind="write" -> _latencies_write  （指令下发用）
        kind 传 "all" 时两边都记（用于不区分读写的一般性统计）。

        兼容性：get_latency_stats() 的返回结构保持不变，
        额外补充 read_* / write_* 字段，
        旧字段（avg_ms/max_ms/...）仍表示「全部操作」的汇总，
        页面与既有测试不受影响。
        """
        t0 = time.perf_counter()
        try:
            result = func(*args, **kwargs)
        finally:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._record_latency(elapsed_ms, kind)

        # 异常响应也算一次操作，要记录成功/失败
        if result is not None and hasattr(result, "isError") and result.isError():
            raise ModbusError(str(result))
        return result

    def _record_latency(self, elapsed_ms: float, kind: str) -> None:
        """
        把一次操作的耗时记进对应的桶。

        【为什么单独抽一个方法】
        截断缓冲时用 list 重绑定（self._x = self._x[-200:]）是
        **非原子**的：多线程下（采集线程 + 事件循环线程都会调_timed）
        一个线程正在 append 到旧列表、另一个完成重绑定，
        那一次采样就会丢失。

        而 max_ms 正是「状态回传 <=200ms」的唯一判据——
        采样丢失会让 max_ms 偏小，指标"变好看"了。
        这比超标准更危险：它是**指标可信度**问题。

        改用 collections.deque(maxlen=200)：
        deque 的截断是原子的（内部是环形数组），
        append 永远不会被「重绑定」丢掉，且 O(1) 无额外拷贝。
        """
        if kind in ("read", "all"):
            self._latencies_read.append(elapsed_ms)
        if kind in ("write", "all"):
            self._latencies_write.append(elapsed_ms)

    # ================= 读传感器 =================

    def read_sensors(self) -> dict:
        """
        一次读取传感器与负载状态值（温度/电压/电流/负载率）。

        实现方式：一次 FC03 读 8 个寄存器，再按 REAL 规则拆成四组。
        好处：只用 1 个报文就能拿全四个值，减少通信次数、满足高频采集指标。

        【为什么负载率走这里一起读】
        负载率与电流同属驱动侧派生量，且地址紧邻（HR 106 紧接 HR 104），
        合并进同一个报文最省。若单独读会多发 1 个报文，
        在 ≥10Hz 硬指标下不值得。

        【负载率的数据性质 —— 答辩须如实说明】
        它是**推算值**不是实测值：由关节电流相对变化量反推得出，
        原理与 ABB/KUKA 控制器内部算 LoadData 相同。
        本项目无真实传感器与 PLC 采集硬件，故不能声称「采集得到」。

        返回：
            {"temp_1": 25.5, "voltage_1": 220.0, "current_1": 3.75,
             "load_rate": 42.0, "raw_registers": [...]}
        异常：
            连接失败或 Modbus 异常时抛 ModbusError
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读取传感器")

        addr_t = self._map("holding_regs", "temp")
        addr_v = self._map("holding_regs", "voltage")
        addr_c = self._map("holding_regs", "current")
        addr_l = self._map("holding_regs", "load")

        # 四项必须连续才能一次读完；若被映射成不连续地址则退化为分开读。
        # 负载地址是后加的，若对端档案仍是旧的（没有 load 键），
        # _map 会抛 KeyError —— 此时不能连带把温压流也读失败，
        # 所以先把连续性判断做成「至少前三项连续」，负载单独兜底。
        base_addr = addr_t
        base_map = {"temp_1": addr_t, "voltage_1": addr_v,
                    "current_1": addr_c}

        if addr_v == addr_t + 2 and addr_c == addr_v + 2:
            try:
                addr_l_chk = self._map("holding_regs", "load")
            except KeyError:
                addr_l_chk = None
            # 负载紧邻时一并读；否则只读前三项，负载另读
            span = 8 if addr_l_chk == addr_c + 2 else 6

            rr = self._timed(
                self._client.read_holding_registers,
                kind="read",
                address=base_addr, count=span, device_id=self._slave_id)
            regs = rr.registers
            bo = self._byte_order()
            # ⚠️ 切片必须用**相对偏移**，不能直接用绝对地址。
            # 原写法 regs[addr_t:addr_t+2] 在 addr_t=0 时碰巧正确，
            # 但地址移到 100 之后就越界（读到空列表 → decode_real 报
            # 「收到 0 个寄存器」）。这种bug只在改地址时才暴露，
            # 属于典型的「默认值掩盖了逻辑错误」。
            out = {}
            for key, addr in base_map.items():
                off = addr - base_addr
                out[key] = round(decode_real(regs[off:off + 2], bo), 2)
            if span == 8:
                out["load_rate"] = round(
                    decode_real(regs[addr_l_chk - base_addr:
                                     addr_l_chk - base_addr + 2], bo), 2)
            out["raw_registers"] = regs
            return out

        # 非连续映射：分多次读（慢一点但正确）
        out = {}
        for key, addr in list(base_map.items()) + [("load_rate", addr_l)]:
            try:
                rr = self._timed(
                    self._client.read_holding_registers,
                    kind="read",
                    address=addr, count=2, device_id=self._slave_id)
                out[key] = round(
                    decode_real(rr.registers[:2], self._byte_order()), 2)
            except KeyError:
                continue
        return out

    def read_joints(self) -> dict:
        """
        读取机械臂六关节角度（HR 0~11）。

        【为什么单独一个方法】
        官方模块4 明文要求「实时显示机器人位置、运行速度」，
        这六项一直缺数据源。Sim IPT 的六个 write 模式信号
        会把实际关节角写回这 12 个寄存器，我们读它即可。

        六个关节连续（间隔 2），所以一次 FC03 读 12 个寄存器就够，
        和 read_sensors 一样只发 1 个报文，不影响 10Hz 采集指标。

        返回：
            {"joint_a1": 12.34, ..., "joint_a6": -5.67}
            另附 joints 数组便于直接画图。
        全 0 说明孪生软件还没连上，或信号没绑地址。
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读取关节角")

        base = self._map("holding_regs", "joint_a1")
        if base is None:
            base = config.ADDR_JOINT_BASE

        count = config.JOINT_COUNT * 2          # 6 关节 × 2 寄存器
        rr = self._timed(
            self._client.read_holding_registers,
            kind="read",
            address=base, count=count, device_id=self._slave_id)
        bo = self._byte_order()

        out: dict = {}
        angles = []
        for i in range(config.JOINT_COUNT):
            off = i * 2
            deg = round(decode_real(rr.registers[off:off + 2], bo), 2)
            out[f"joint_a{i + 1}"] = deg
            angles.append(deg)
        out["joints"] = angles
        return out

    def read_motion(self) -> dict:
        """
        读取机械臂**原生**速度与加速度信号（HR 12~15）。

        【当前状态：备用通道】
        Sim IPT 的信号表里目前只有六关节角度，没有独立的速度信号，
        所以这个方法读到的是 0。真正在用的是services/motion_calc.py
        的差分解算（速度 = 位置差/时间差）。

        为什么还留着它：
          - 若日后在 Sim IPT 里绑上原生速度信号，
            这里能读到真值，与差分解算值互为校验
          - 答辩时可以说「真值通道和解算通道都实现了，
            当前用解算通道，因为不额外占用 Modbus 报文」

        返回：
            {"velocity": 0.0, "accel": 0.0, "bound": False}
            bound=False 表示读到全0，即信号未绑定
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读取运动量")

        addr_v = self._map("holding_regs", "velocity")
        addr_a = self._map("holding_regs", "accel")

        # 两项间隔 2 才能一次读完；否则退化为分开读
        if addr_a == addr_v + 2:
            rr = self._timed(
                self._client.read_holding_registers,
                kind="read",
                address=addr_v, count=4, device_id=self._slave_id)
            regs = rr.registers
            bo = self._byte_order()
            vel = round(decode_real(regs[0:2], bo), 2)
            acc = round(decode_real(regs[2:4], bo), 2)
        else:
            rv = self._timed(
                self._client.read_holding_registers,
                kind="read",
                address=addr_v, count=2, device_id=self._slave_id)
            ra = self._timed(
                self._client.read_holding_registers,
                kind="read",
                address=addr_a, count=2, device_id=self._slave_id)
            bo = self._byte_order()
            vel = round(decode_real(rv.registers[:2], bo), 2)
            acc = round(decode_real(ra.registers[:2], bo), 2)

        return {
            "velocity": vel,
            "accel": acc,
            # 全 0 说明 Sim IPT 里这两个地址没绑信号
            "bound": not (vel == 0.0 and acc == 0.0),
        }

    # ================= 读物料信号 =================

    def read_material_arrived(self) -> bool:
        """
        读 Coil 0 物料到位信号。

        返回 True 表示物料已到位。
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读取物料信号")

        rr = self._timed(
            self._client.read_coils,
            kind="read",
            address=self._map("coils", "material_arrived"), count=1,
            device_id=self._slave_id)
        return bool(rr.bits[0])

    # ================= 读寄存器 =================

    def read_register(self, address: int) -> int:
        """
        读单个保持寄存器（FC03）。

        为什么需要它：命令握手协议里「命令反馈」是一个寄存器值，
        平台必须能单独读它才能判断命令是否被对端执行。
        与 read_sensors / read_joints 不同，那两个是「一次读一段再拆」，
        而这里只需要一个字的即时值。

        参数：
            address : 寄存器地址
        返回：寄存器值（0~65535）
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读寄存器")

        rr = self._timed(
            self._client.read_holding_registers,
            kind="read",
            address=address, count=1, device_id=self._slave_id)
        return int(rr.registers[0])

    def read_register_named(self, key: str) -> int:
        """
        按业务名读寄存器（走该设备的地址映射）。

        与 read_register 的分工：调用方用业务名（如命令反馈信号名），
        不关心具体地址；换设备时地址映射变了也不用改调用代码。
        """
        return self.read_register(self._map("holding_regs", key))

    def read_coil(self, address: int) -> bool:
        """
        读单个线圈（FC01，按地址）。

        为什么需要它：握手协议的第4 步「拉高执行标志」和第 6 步「复位通道」
        都需要读回线圈状态，才能证明标志真的被从站接收了——
        只写不读，评委问「从站到底看见没有」时无法举证。

        与 read_coil_named 的分工：那个按业务名寻址（走地址映射），
        本方法按裸地址寻址，用于协议级验证与地址映射表未覆盖的信号。
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读线圈")

        rr = self._timed(
            self._client.read_coils,
            kind="read",
            address=address, count=1, device_id=self._slave_id)
        return bool(rr.bits[0])

    def read_coil_named(self, key: str) -> bool:
        """
        按业务名读线圈（走该设备的地址映射）。

        与 read_material_arrived 的分工：后者是写死 Coil 0 的业务语义，
        本方法是通用的按名读线圈，用于读取任意开关量信号（如执行标志）。
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读线圈")

        rr = self._timed(
            self._client.read_coils,
            kind="read",
            address=self._map("coils", key), count=1,
            device_id=self._slave_id)
        return bool(rr.bits[0])

    # ================= 写控制 =================

    def write_coil(self, address: int, value: bool) -> bool:
        """
        写单个线圈（FC05）。

        参数：
            address : 线圈地址
            value   : True=ON， False=OFF
        返回：True 表示写成功
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法写线圈")

        self._timed(
            self._client.write_coil,
            kind="write",
            address=address, value=value, device_id=self._slave_id)
        logger.info("设备「%s」写线圈 address=%s -> %s",
                    self.name, address, value)
        return True

    def write_coil_named(self, key: str, value: bool) -> bool:
        """
        按业务名写线圈（走该设备的地址映射）。

        比直接给地址更安全：换设备时地址映射变了，
        但业务名 robot_running 不变，调用方不用改。
        """
        return self.write_coil(self._map("coils", key), value)

    def write_register(self, address: int, value: int) -> bool:
        """
        写单个保持寄存器（FC06）。

        为什么需要它：线圈只能表达开关量，而「命令码」「命令附加值」
        这类控制量是数值（如 minglingma=4001）。符号名寻址的命令通道
        本质是「写寄存器下发参数 + 写标志位触发执行」两步，
        缺了写寄存器就无法复刻孪生侧的命令握手协议。

        参数：
            address : 寄存器地址
            value   : 16 位整数值（0~65535）
        返回：True 表示写成功
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法写寄存器")

        self._timed(
            self._client.write_register,
            kind="write",
            address=address, value=int(value), device_id=self._slave_id)
        logger.info("设备「%s」写寄存器 address=%s -> %s",
                    self.name, address, value)
        return True

    def write_registers(self, address: int, values: List[int]) -> bool:
        """
        写一段保持寄存器（FC16）。

        用途：一次下发改写多个相邻寄存器。例如同时刷新命令码与附加值
        （若两者地址相邻），比分两次写更不容易出现「参数改了一半」的
        中间态 —— 现场最怕的就是这种被设备读到的半截状态。

        参数：
            address : 起始寄存器地址
            values  : 16 位整数列表
        返回：True 表示写成功
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法写寄存器段")

        payload = [int(v) for v in values]
        self._timed(
            self._client.write_registers,
            kind="write",
            address=address, values=payload, device_id=self._slave_id)
        logger.info("设备「%s」写寄存器段 address=%s -> %s",
                    self.name, address, payload)
        return True

    def write_register_named(self, key: str, value: int) -> bool:
        """
        按业务名写寄存器（走该设备的地址映射）。

        与 write_coil_named 同一思路：调用方用业务名，不关心具体地址，
        换设备时地址映射变了也不用改调用代码。
        """
        return self.write_register(self._map("holding_regs", key), value)

    def set_robot_running(self, running: bool) -> bool:
        """机器人启停。指标：指令下发 <=100ms。"""
        return self.write_coil_named("robot_running", running)

    def set_gripper_close(self, closed: bool) -> bool:
        """夹爪闭合 / 张开。"""
        return self.write_coil_named("gripper_close", closed)

    def set_indicator_light(self, on: bool) -> bool:
        """
        现场指示灯开关（官方 2.2.2 基础外设控制）。
        """
        return self.write_coil_named("indicator_light", on)

    def set_fan(self, on: bool) -> bool:
        """
        风扇启停（官方 2.2.2 基础外设控制）。
        """
        return self.write_coil_named("fan", on)

    # ================= 性能统计 =================

    def get_latency_stats(self) -> dict:
        """
        返回最近的操作耗时统计，用于前端展示与指标验证。

        返回字段：
            avg_ms  平均耗时
            max_ms  最大耗时
            min_ms  最小耗时
            count   样本数

        【2026-10-21 新增：读写分桶统计】
        赛题里「指令下发 <=100ms」与「状态回传 <=200ms」是**两个独立**的取证项，
        判据不能互相污染。现在额外返回：
            read_*   仅统计读操作（状态回传用）
            write_*  仅统计写操作（指令下发用）

        原有字段（avg_ms/max_ms/...）仍表示「全部操作」的汇总，
        页面与既有测试不受影响。

        【为什么原来会出问题】
        读写共用一个缓冲时，一次 150ms 的写线圈会让 max_ms = 150，
        于是「状态回传达标」被判 false——可状态回传本身很快，
        指标是被一次无关的写操作冤枉的。反过来一次慢读也会污染写指标。
        这属于自证材料的硬伤：数据接口本身给出的结论不可信。
        """
        return {
            # ---- 全部操作（向后兼容）----
            "avg_ms": self._stat_avg(self._latencies_all()),
            "max_ms": self._stat_max(self._latencies_all()),
            "min_ms": self._stat_min(self._latencies_all()),
            "count": len(self._latencies_read) + len(self._latencies_write),
            # ---- 仅读操作（状态回传 <=200ms 用）----
            "read_avg_ms": self._stat_avg(self._latencies_read),
            "read_max_ms": self._stat_max(self._latencies_read),
            "read_min_ms": self._stat_min(self._latencies_read),
            "read_count": len(self._latencies_read),
            # ---- 仅写操作（指令下发 <=100ms 用）----
            "write_avg_ms": self._stat_avg(self._latencies_write),
            "write_max_ms": self._stat_max(self._latencies_write),
            "write_min_ms": self._stat_min(self._latencies_write),
            "write_count": len(self._latencies_write),
        }

    def _latencies_all(self) -> list:
        """读+写合并的样本序列（供「全部操作」汇总字段使用）。"""
        return list(self._latencies_read) + list(self._latencies_write)

    @staticmethod
    def _stat_avg(seq) -> float:
        if not seq:
            return 0.0
        return round(sum(seq) / len(seq), 2)

    @staticmethod
    def _stat_max(seq) -> float:
        if not seq:
            return 0.0
        return round(max(seq), 2)

    @staticmethod
    def _stat_min(seq) -> float:
        if not seq:
            return 0.0
        return round(min(seq), 2)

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


# ============================================================
# 多设备管理器（官方 2.2.3：同时连接至少 3 台工业设备）
# ============================================================
class DeviceManager:
    """
    管理多台设备的连接与协同调度。

    为什么需要它：
    官方 2.2.3 要求「支持同时连接至少 3 台工业设备（PLC、机器人、传感器），
    实现多设备协同调度，确保 PLC 与机器人的动作时序精准匹配」。

    这两件事分别对应：
      - connect_all()          至少 3 台同时在线
      - coordinated_send()     多设备动作时序误差 <=50ms

    线程安全：每个设备有自己的锁，不会互相阻塞。
    """

    def __init__(self):
        self._clients: dict[str, ModbusDeviceClient] = {}
        self._lock = threading.Lock()
        self._stats = {
            "connect_ok": 0,
            "connect_fail": 0,
            "coordinated_total": 0,
            "timing_errors": [],
        }

    # ---------- 连接管理 ----------

    def client_for(self, profile: DeviceProfile) -> ModbusDeviceClient:
        """取（或建）某台设备的客户端。同档案复用同一实例。"""
        with self._lock:
            cli = self._clients.get(profile.id)
            if cli is None:
                cli = ModbusDeviceClient(profile)
                self._clients[profile.id] = cli
            return cli

    def connect_all(self) -> dict:
        """
        连接全部启用的设备档案。

        返回每台设备的连接结果——哪怕部分失败也继续，
        这样现场能看到「哪台没连上」而不是笼统的「连接失败」。
        """
        results = []
        for p in profile_store.enabled_profiles():
            t0 = time.perf_counter()
            cli = self.client_for(p)
            ok = cli.connect()
            ms = round((time.perf_counter() - t0) * 1000, 2)
            if ok:
                self._stats["connect_ok"] += 1
            else:
                self._stats["connect_fail"] += 1
            results.append({
                "id": p.id,
                "name": p.name,
                "role": p.role,
                "target": cli.target,
                "connected": ok,
                "connect_ms": ms,
                "latency": cli.get_latency_stats(),
            })
            # 串行连接会拖慢首屏，且工业现场不建议同时冲击多台设备
            # 逐台连接日志更清晰，便于排查是哪台卡住
        ok_count = sum(1 for r in results if r["connected"])
        logger.info("批量连接完成：%d/%d 台在线", ok_count, len(results))
        return {
            "total": len(results),
            "connected": ok_count,
            "meets_min": ok_count >= 3,
            "devices": results,
        }

    def disconnect_all(self) -> dict:
        """断开全部设备（一键断开，官方 2.2.2 要求）。"""
        count = 0
        with self._lock:
            clients = list(self._clients.values())
        for cli in clients:
            if cli.connected:
                cli.disconnect()
                count += 1
        logger.info("已断开 %d 台设备", count)
        return {"disconnected": count}

    def list_status(self) -> dict:
        """
        列出所有设备的在线状态 + 耗时统计。

        前端设备面板直接渲染这个，前端不用自己算。
        """
        items = []
        with self._lock:
            clients = dict(self._clients)
        for p in profile_store.list_all():
            cli = clients.get(p.id)
            if cli is None:
                items.append({
                    "id": p.id, "name": p.name, "role": p.role,
                    "target": f"{p.host}:{p.port}#{p.slave_id}",
                    "model": p.model,
                    "enabled": p.enabled,
                    "connected": False,
                    "latency": {"avg_ms": 0, "max_ms": 0, "count": 0},
                })
            else:
                items.append({
                    "id": p.id, "name": p.name, "role": p.role,
                    "target": cli.target, "model": p.model,
                    "enabled": p.enabled,
                    "connected": cli.connected,
                    "latency": cli.get_latency_stats(),
                })
        ok = sum(1 for i in items if i["connected"])
        return {
            "total": len(items),
            "connected": ok,
            "min_required": 3,
            "meets_min": ok >= 3,
            "requirement_desc": "官方 2.2.3：同时连接至少 3 台工业设备",
            "devices": items,
        }

    # ---------- 多设备协同（时序指标） ----------

    def coordinated_send(self, actions: list[dict]) -> dict:
        """
        向多台设备同时下发指令，测量动作时序误差。

        官方表3 指标：「多设备动作时序误差 <=50ms」
        官方 2.2.3：「确保 PLC 与机器人的动作时序精准匹配」

        参数 actions：
            [{"profile_id": "xxx", "coil": "robot_running", "value": True}, ...]

        实现要点：
          1. **先连接所有设备**（连接耗时不计入时序误差，
             因为现场「动作时序」指的是设备收到指令的时间差，
             不是指令发起的时间差）
          2. **用同一基准时刻** 逐个下发，记录每台的实际完成时刻
          3. 时序误差 = 各设备完成时刻的最大值 - 最小值

        这样测出来的误差反映的是「设备间响应离散度」，
        正是官方要考的东西。
        """
        if not actions:
            return {"ok": False, "error": "没有要下发的指令"}

        # ---- 第1 步：确保所有目标设备在线（不计入时序）----
        #
        # 【2026-10-21 修复：变量泄漏导致多设备下发了错误的指令】
        #   原代码：
        #       for a in actions:              # a 绑定到最后一个 action
        #           ...
        #           targets.append((p, cli))   # 只存了 (p, cli)
        #       for p, cli in targets:         # ← 这里 a 没有重新绑定！
        #           addr = cli._map("coils", a["coil"])   # 用的是残留的最后一个 action
        #
        #   后果：给 3 台设备下发时，3 台收到的**都是最后一个 action 的指令**。
        #   例如 actions 是
        #       [{PLC, robot_running, True}, {机器人, gripper_close, True}]
        #   实际执行却是「PLC 和机器人都写 gripper_close」。
        #   这直接破坏官方 2.2.3「确保 PLC 与机器人的动作时序精准匹配」的语义——
        #   协同演示看起来成功了（时序误差确实很小），
        #   但下发的根本不是各自该收的指令，属于"指标达标但行为错误"。
        #
        #   修法：把 action 与 (p, cli) 绑定成三元组一起存，
        #   下发时用 zip 配对，保证每台设备收到自己那条指令。
        targets = []
        for a in actions:
            p = profile_store.get(a.get("profile_id", ""))
            if p is None:
                return {"ok": False,
                        "error": f"设备档案不存在：{a.get('profile_id')}"}
            cli = self.client_for(p)
            if not cli.connected and not cli.connect():
                return {"ok": False,
                        "error": f"设备「{p.name}」{cli.target} 连接失败"}
            targets.append((p, cli, a))

        # ---- 第 2 步：以同一基准时刻下发 ----
        base = time.perf_counter()
        marks: list[dict] = []
        errors: list[str] = []
        for p, cli, a in targets:
            try:
                addr = cli._map("coils", a["coil"])
                cli._timed(cli._client.write_coil,
                           kind="write",
                           address=addr, value=bool(a["value"]),
                           device_id=cli._slave_id)
                marks.append({
                    "id": p.id,
                    "name": p.name,
                    "role": p.role,
                    "coil": a["coil"],
                    "value": bool(a["value"]),
                    "at_ms": round((time.perf_counter() - base) * 1000, 3),
                })
            except Exception as e:
                errors.append(f"{p.name}: {e}")

        # ---- 第 3 步：算时序误差 ----
        if len(marks) >= 2:
            times = [m["at_ms"] for m in marks]
            spread = max(times) - min(times)
        else:
            spread = 0.0

        self._stats["coordinated_total"] += 1
        self._stats["timing_errors"].append(round(spread, 3))
        if len(self._stats["timing_errors"]) > 100:
            self._stats["timing_errors"] = self._stats["timing_errors"][-100:]

        logger.info("多设备协同下发 %d 台，时序误差 %.3fms", len(marks), spread)
        return {
            "ok": not errors,
            "devices": marks,
            "device_count": len(marks),
            "timing_spread_ms": round(spread, 3),
            "limit_ms": 50,
            "meets_limit": spread <= 50,
            "errors": errors,
            "metric_desc": "官方表3：多设备动作时序误差 <=50ms",
        }

    def get_stats(self) -> dict:
        """调度统计，供答辩取证。"""
        errs = self._stats["timing_errors"]
        return {
            "connect_ok": self._stats["connect_ok"],
            "connect_fail": self._stats["connect_fail"],
            "coordinated_total": self._stats["coordinated_total"],
            "timing_last_ms": errs[-1] if errs else None,
            "timing_max_ms": max(errs) if errs else None,
            "timing_avg_ms": round(sum(errs) / len(errs), 3) if errs else None,
            "limit_ms": 50,
            "all_within_limit": all(e <= 50 for e in errs) if errs else None,
        }


# ============================================================
# 模块级导出
# ============================================================
# 单设备客户端（向后兼容：现有代码一行不用改）
#绑定 profile=None → 每次连接时读「当前激活档案」，
#   所以页面上切换档案后无需重启后端。
device_client = ModbusDeviceClient()

# 多设备管理器
device_manager = DeviceManager()


def describe_connection() -> dict:
    """
    给前端 / 答辩用的连接信息结构化描述。

    含当前连接目标、档案列表、多设备在线情况。
    """
    cur = profile_store.current()
    return {
        "protocol": "Modbus TCP",
        "current_target": device_client.target,
        "current_name": device_client.name,
        "current_profile": cur.to_dict() if cur else None,
        "connected": device_client.connected,
        "latency": device_client.get_latency_stats(),
        "profiles": describe_profiles(),
        "devices": device_manager.list_status(),
    }


# 从device_profile 导入的常量在此转出，方便上层统一引用
__all__ = [
    "ModbusDeviceClient",
    "ModbusError",
    "DeviceManager",
    "device_client",
    "device_manager",
    "describe_connection",
    "ROLE_PLC",
    "ROLE_ROBOT",
    "DeviceProfile",
    "profile_store",
    "describe_profiles",
]
