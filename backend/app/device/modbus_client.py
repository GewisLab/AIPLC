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

import functools
import logging
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

from backend.app.device import config
from backend.app.device.codec import decode_real
from backend.app.device.device_profile import (
    ROLE_PLC,
    ROLE_ROBOT,
    DeviceProfile,
    describe_profiles,
    profile_store
)

logger = logging.getLogger(__name__)


class ModbusError(Exception):
    """Modbus 通信异常（连接失败、从站返回异常等）。"""


def _profile_atomic(fn):
    """让「档案派生」的读/写整体原子化。

    【为什么需要 —— 2026-10-22 review 修正】
    switch_profile 会**同时**换掉三样东西：
        self._profile（地址表 / 字节序）
        self._slave_id（站号）
        self._client（底层连接）

    而 _timed 是在**锁内**解析 self._client 的。
    如果地址、字节序这些**档案派生的值**在锁外算好再传进去，
    就可能出现「拿着**旧地址**去访问**新连接**」：
    读回来的寄存器是按新地址表的语义解释的，
    而解码用的偏移量是按旧地址表算的 —— **静默读到错数据**。

    所以这类方法必须**整体持锁**：从算地址到解出数据，
    用的都是同一时刻的同一套档案值。

    锁是 RLock，内部再调 _timed / connect 不会自死锁。
    """
    @functools.wraps(fn)
    def _wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return _wrapper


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
        # 【issue #8 · H1 修复 2026-10-21】
        # 这把锁原来建了但**从未使用**。PyModbus 的 TCP 客户端不是线程安全的，
        # 采集线程（10Hz）与 FastAPI 写接口可能同时收发，
        # 会导致报文交错、响应错配或通信状态异常。
        #
        # 用 RLock（可重入）而不是 Lock：
        # 生命周期操作之间存在嵌套调用路径
        # （例如 _install_client 内部会 close 旧客户端，
        #   而 _timed 内部又会取 self._lock），
        # 普通 Lock 在这种嵌套下会自死锁。
        self._lock = threading.RLock()   # 同一设备的操作串行化

        # 【2026-10-28 修复 review：延迟统计的专用锁】
        #
        # 【它防的是什么 —— 说准确，别夸大】
        # 防止「read 桶与 write 桶的快照来自**不同时刻**」。
        # get_latency_stats 要分别 list() 两个 deque，
        # 两次调用之间若夹进一次 append，两个数就不自洽
        # （例如 read_count + write_count 与 count 对不上）。
        #
        # 【它**不**防什么 —— 评审说的这两条经实测不成立】
        # ① **不会**抛 "deque mutated during iteration"：
        #    那需要 Python 层逐项迭代（for x in deque）才触发 mutation 检查；
        #    list(deque) 走 C 层单次调用，且 GIL 保证其 C 层循环
        #    不会被另一个 Python 线程的 append 打断。
        #    实测 30 万次并发 list()：0 次抛错。
        # ② **不会**产生「同一 deque 的撕裂快照」：
        #    list() 本身是原子的，单个 deque 的快照永远自洽。
        #
        # 【那为什么还要这把锁】
        # 上面第 3 条（两个 deque 时刻不同）虽然窗口只有亚微秒、
        # 概率极低，但**后果明确**（指标自相矛盾 = 答辩失据）。
        # 临界区只有两次 list()，微秒级，代价几乎为零 ——
        # 用几乎为零的代价把「低概率口径不一致」变成「结构上不可能」，
        # 这笔交易划算。
        #
        # 【为什么不用 self._lock】
        # self._lock 保护的是 **socket 操作** —— 持锁期间做网络 I/O，
        # 设备无响应时会耗满 config.TIMEOUT（3 秒）。
        # 用它保护统计快照 ⇒ **读统计的请求会阻塞设备 I/O**，
        # 把「统计一致性」问题换成了「响应延迟」问题。
        self._lat_lock = threading.Lock()
        # 延迟样本分读写两个桶（2026-10-21 拆分，issue #8 延续）。
        #
        # 为什么原来必须拆：master 版的 _latencies 是**读写混合**的单一缓冲，
        # 而赛题里「指令下发 <=100ms」与「状态回传 <=200ms」是**两个独立**取证项。
        # 一次 150ms 的写线圈会让 max_ms=150，于是「状态回传达标」被判false——
        # 可状态回传本身很快，指标是被一次无关的写操作冤枉的。反过来亦然。
        # 混在一起算等于拿一个指标证明另一个，自证材料不可信。
        #
        # 为什么用 deque 而不是 list + 手动截断：
        #   list 的 `self._x = self._x[-200:]` 是**非原子**的重绑定，
        #   多线程下（采集线程 + 事件循环线程都调 _timed）
        #   正在 append 到旧列表的那次采样会被丢掉。
        #   而 max_ms 正是「状态回传 <=200ms」的唯一判据——
        #   采样丢失会让 max_ms 偏小、指标"变好看"了。
        #   这比超标准更危险：是**指标可信度**问题。
        #   deque(maxlen=200) 的截断是原子的（内部环形数组），append 永不丢失。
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

    def _create_client(self, host: str, port: int):
        """
        构造一个**新的**底层 pymodbus 客户端（不做任何 I/O）。

        单独拆出来有两个原因：
          ① 构造本身不做 TCP 握手，很快，可以放在锁外；
          ② **可被测试打桩** —— 测试要能替换成假客户端，
             否则会真的去连 127.0.0.1:502。

        真正慢的是 `client.connect()`（TCP 握手，config.TIMEOUT = 3 秒），
        所以调用方必须把 connect 放在锁外。
        """
        from pymodbus.client import ModbusTcpClient

        # pymodbus 3.x 里 slave 参数已改名为 device_id，这里统一在底层传
        return ModbusTcpClient(host, port=port, timeout=config.TIMEOUT)

    def _install_client(self, new_client, target: tuple, connected: bool) -> None:
        """
        原子换装底层客户端（**调用方必须已持有 self._lock**）。

        【issue #8 · H5 加固 2026-10-22 —— 慢操作在锁外，快操作在锁内】
        这里只做「关旧的 + 装新的 + 改状态」，
        全部是内存操作，耗时在微秒级。
        采集线程最多等这几微秒，不会被 TCP 握手（秒级）拖住。

        换装在锁内完成，保证采集线程要么看到完整的旧档案+旧连接，
        要么看到完整的新档案+新连接，不会撞上中间态。
        """
        host, port, slave_id = target
        old = self._client
        self._client = new_client
        self._host, self._port, self._slave_id = host, port, slave_id
        self._connected = connected
        self._connected_target = f"{host}:{port}#{slave_id}"
        if old is not None and old is not new_client:
            try:
                old.close()
            except Exception:
                pass

    def _rebuild_client(self, target: Optional[tuple] = None) -> None:
        """
        （重）创建底层 pymodbus 客户端。

        换设备或改IP 后必须重建——pymodbus 的连接参数在构造时固定。

        【issue #8 · H5 修复 2026-10-21】
        持锁执行：这里会 close 旧客户端并替换 self._client，
        必须与采集线程的读操作互斥。
        调用方 connect() / switch_profile() 也持同一把锁（RLock，可重入）。

        【issue #8 · H5 加固 2026-10-22】
        本方法**只负责换装，不负责连接**——
        真正慢的 TCP 握手由调用方在锁外完成
        （见 switch_profile 的两阶段实现）。
        """
        with self._lock:
            host, port, slave_id = target or self._resolve_target()
            new_client = self._create_client(host, port)
            self._install_client(new_client, (host, port, slave_id), connected=False)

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

        【issue #8 · H5 修复 2026-10-21】
        换装底层 socket 必须与采集线程的读操作互斥，
        否则采集线程可能正拿着旧客户端读，而这里把它 close 掉了。

        【issue #8 · H5 加固 2026-10-22 —— 慢操作在锁外，快操作在锁内】
        TCP 握手最长要等 config.TIMEOUT = 3 秒。
        原来整个 connect() 都持着 self._lock，
        这 3 秒里采集线程的每一次读都被卡住 → 采集全面停摆。
        现在拆成两阶段：
          阶段一（锁外）：建新客户端 + TCP 握手（慢，允许阻塞 3 秒）
          阶段二（锁内）：原子换装（快，微秒级）
        """
        if self._connected:
            return True

        with self._lock:
            # 双检：等锁期间可能已被别的线程连上
            if self._connected:
                return True

            host, port, slave_id = self._resolve_target()
            target = (host, port, slave_id)
            if self._connected_target != f"{host}:{port}#{slave_id}":
                logger.info("连接目标变化 %s → %s:%s#%s，重建连接",
                            self._connected_target, host, port, slave_id)

        # ---------- 阶段一：锁外建连（慢，允许阻塞 3 秒）----------
        new_client = self._create_client(host, port)
        ok = False
        try:
            ok = bool(new_client.connect())
        except Exception as e:
            logger.error("连接异常 %s:%s#%s：%s", host, port, slave_id, e)
            ok = False

        # ---------- 阶段二：锁内原子换装（快，微秒级）----------
        with self._lock:
            # 【2026-10-22 review 加固 —— 必须复核「目标是否已被换掉」】
            #
            # 原来这里只查了 `self._connected`（是否已连上），
            # 但**没查目标还是不是阶段一解析的那个**。
            # 于是有这条竞态：
            #
            #   线程A: connect() → 锁外对 target=T1 握手（慢，最多 3 秒）
            #   线程B: switch_profile(T2) → 锁内换装
            #           → _profile=T2，_client=T2 的客户端
            #   线程A: 阶段二拿到锁 → _connected 是 False（T2 连失败了）
            #           → _install_client(T1 的客户端, T1, ok)
            #
            # 结果：**_profile 指向 T2，_client 却是 T1 的客户端** ——
            # 档案与连接不匹配，正是 issue #8 要消灭的那类错配。
            #
            # 修法：阶段二在锁内**重新解析一次目标**，
            # 与阶段一解析出的 target 比对；
            # 不一致说明期间被 switch_profile 换掉了 → 丢弃本次结果。
            current = self._resolve_target()
            if current != target:
                # 目标已被换掉 —— 丢弃本次连接结果，
                # 不要把旧目标的客户端装回去。
                try:
                    new_client.close()
                except Exception:
                    pass
                logger.info(
                    "连接目标在握手期间已变为 %s:%s#%s，丢弃本次 %s:%s#%s 的连接结果",
                    current[0], current[1], current[2],
                    host, port, slave_id)
                return self._connected
            if self._connected:
                # 期间已有别的线程连上了 —— 丢弃本次结果，
                # 不要把别人刚建好的连接换掉。
                try:
                    new_client.close()
                except Exception:
                    pass
                return True
            self._install_client(new_client, target, ok)

        if ok:
            logger.info("已连接设备「%s」%s", self.name, self._connected_target)
        else:
            logger.error(
                "连接失败 %s（设备：%s）—— 请确认："
                "1) 从站是否已启动（双击 1_start_slave.bat）；"
                "2) IP:端口#站号是否与现场一致；3) 防火墙是否拦截",
                self._connected_target, self.name)
        return ok

    def follow_current_profile(self) -> None:
        """
        让本客户端**跟随当前档案**（_profile 置 None）。

        【为什么需要这个方法 —— 2026-10-23 新增】
        场景：页面点「连接」某台设备 → /api/connection/connect
        走的是 `device_manager.client_for(p)`（**按档案的独立客户端**），
        而不是主采集客户端 `device_client`。
        连上之后如果不同步当前档案，主客户端仍按旧档案采集，
        页头的 target/name 也还显示旧设备
        （它们从 profile_store.current() 解析）。

        `_profile = None` 的语义就是「跟随当前档案」
        （见 __init__ 第 109 行注释与 _resolve_target 的实现），
        所以这里只需把它置 None 即可 —— 下一个采集周期
        就会读到新的当前档案并按新地址重建连接。

        ⚠️ 不在这里直接重建连接：重建要 TCP 握手（最多 3 秒），
        放在 API 线程里会拖慢响应；采集线程下一轮自己会处理。
        """
        with self._lock:
            if self._profile is not None:
                logger.info("主采集客户端改为跟随当前档案：%s",
                            profile_store.current())
            self._profile = None

    def disconnect(self) -> None:
        """
        断开连接，释放 socket。

        【issue #8 · H5 修复 2026-10-21】
        持锁执行：close() 会让采集线程手里的 socket 失效，
        必须等它这轮的读操作结束再关。
        """
        with self._lock:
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

        【issue #8 · H5 修复 2026-10-21】
        切换过程要与采集线程的读操作互斥：
        采集线程要么在切换前完成这轮读，要么在切换完成后开始，
        不会拿到「已被关闭的旧客户端」或「档案与客户端不匹配」的中间态。

        【issue #8 · H5 加固 2026-10-22 —— 两阶段：慢操作在锁外，快操作在锁内】
        原来的写法是**全程持一把锁**：

            with self._lock:
                self.disconnect()
                self._profile = profile
                self._rebuild_client(...)   # ← 内部会 close 旧客户端
                return self.connect()       # ← TCP 握手，config.TIMEOUT = 3 秒

        问题在于 `connect()` 里的 TCP 握手最长要等 **3 秒**，
        而这段时间**锁一直被占着** →
        采集线程的每一次读（_timed 里要拿同一把锁）都被卡住 3 秒。
        切到一个**离线档案**（IP 不通）时最典型：
        握手要等满 3 秒才超时失败，
        这 3 秒里整个设备的采集全面停摆（不只是这一台，是这台设备的所有读）。

        修法：拆成两个阶段。

        阶段一（**锁外**）：构造新客户端并做 TCP 握手。
            握手期间旧连接还活着，采集线程照常读旧设备，完全不受影响。
            旧客户端此时**还没被 close**，所以不会读到已关闭的 socket。

        阶段二（**锁内**）：原子换装。
            关旧 client、装新 client、落档案与目标地址、置连接状态。
            全是内存操作，微秒级，采集线程最多等这几微秒。

        这样即使新档案离线（握手要等满 3 秒），
        采集线程也**不会**被卡住 —— 它继续读旧设备，直到新连接就绪才切换。
        """
        target = (profile.host, profile.port, profile.slave_id)

        # ---------- 阶段一：锁外建连（慢，允许阻塞 3 秒）----------
        new_client = self._create_client(profile.host, profile.port)
        connected = False
        try:
            connected = bool(new_client.connect())
        except Exception as e:
            logger.error("连接异常 %s:%s#%s：%s",
                         profile.host, profile.port, profile.slave_id, e)
            connected = False

        # ---------- 阶段二：锁内原子换装（快，微秒级）----------
        with self._lock:
            self._profile = profile
            self._install_client(new_client, target, connected)

        if connected:
            logger.info("已切换设备「%s」→ %s", self.name, self._connected_target)
        else:
            logger.error(
                "切换到 %s:%s#%s 失败（设备：%s）—— 请确认该从站是否在线",
                profile.host, profile.port, profile.slave_id, self.name)
        return connected

    @property
    def connected(self) -> bool:
        """当前是否处于已连接状态。"""
        return self._connected

    # ================= 内部工具 =================

    def _ensure_connected(self) -> bool:
        """
        确保连接可用，不可用则尝试重连一次。

        ⚠️ 【2026-10-26 修复】原来只看 `self._connected` 标志位，
        而那个标志**只在 disconnect() 里被清**。
        socket 被对端关闭（从站重启、进程被杀、网络抖动）时，
        标志仍是 True ⇒ 永远不重连。

        实测踩过：从站被重启后，后端仍报
        `connected=true / sample_hz=10.5 / errors=0`，
        而 `total_samples` 死死停住 —— **看起来一切正常，
        实际早就没在采集了**。答辩现场出现这情况等于演示数据是假的。

        ⇒ 现在改成**主动探测**：标志为 True 时也要检查 socket
          是否还活着；死了就清标志并重连。
          pymodbus 的 client 暴露了 `connected` 属性，
          但它在部分版本上不可靠 ⇒ 用「发一个轻量读」来实测。
        """
        if self._connected and self._socket_alive():
            return True
        if self._connected:
            # 标志是假的 —— 清掉它，让下面的 connect() 真正重建
            logger.warning("检测到连接已失效（标志仍为 True），将重连")
            self._connected = False
        return self.connect()

    def _socket_alive(self) -> bool:
        """
        轻量探测 socket 是否还活着。

        为什么不看 `client.connected`：
        pymodbus 各版本对这个属性的实现不一致（有的只看 socket 非空，
        有的会发心跳），在「对端已关闭但本地未察觉」时仍可能返回 True。

        ⇒ 用「发一个 FC03 读 1 个寄存器」实测：
          成功说明连接真的活着；
          失败说明 socket 已被对端关闭。

        ⚠️ 【2026-10-26】走 `_timed` 而不是直接调 client，理由两条：
        ① `_timed` 是**所有底层 I/O 的唯一出口**，
           它在**锁内**解析 client 引用与 device_id ——
           直接调 client 会违反「调用点不自己传 device_id」的不变量
           （切档瞬间会用到旧站号；test_concurrency 有断言守着）。
        ② 但探测报文**不是业务 I/O**，不能混进延迟指标
           （`_latencies` 是「指令 ≤100ms / 回传 ≤200ms」的取值来源）
           ⇒ 用 `record_latency=False` 关掉记录。

        探测只读 1 个寄存器、1 个报文，开销可忽略
        （采集循环里每帧多一次往返，约 0.1ms）。
        """
        try:
            self._timed('read_holding_registers',
                        address=0, count=1, device_id=None,
                        kind="read", record_latency=False)
            return True
        except Exception:
            return False

    def _timed(self, method_name: str, *args, kind: str = "read",
               on_send=None, resolve=None, record_latency=True, **kwargs):
        """
        执行一次 Modbus 操作并记录耗时。

        这是验证「指令下发 <=100ms、状态回传 <=200ms」指标的关键：
        每次调用都会把耗时毫秒数记进 _latencies 环形缓冲。

        【issue #8 · H1 修复 2026-10-21】
        这里是**所有底层 I/O 的唯一出口** —— 读、写、置位走的都是这里。
        所以锁加在这一处，一处覆盖全部报文收发，
        不用逐个方法改（逐个方法改容易漏，也会造成锁粒度不一致）。

        【issue #8 · H5 加固 2026-10-22 —— 必须在锁内解析客户端引用】
        原来这里收的是 **bound method**：

            self._timed('read_holding_registers', ...)   # ← 锁外绑定

        Python 在**求值实参时**就完成了 `self._client.read_holding_registers`
        的绑定 —— 也就是在**锁外**读了一次 `self._client`，
        并把那个**旧客户端**的方法绑死了。

        于是存在这样的窗口：
            线程A: 读 self._client（旧的）→ 绑定成 bound method
            线程B: switch_profile() → disconnect() → close(旧客户端)
            线程A: 拿锁 → 调用绑好的旧方法 → socket 已被关闭 → ModbusError

        锁**完全挡不住**这一下，因为被关掉的正是它要用的那个对象。
        实测复现（4 读线程 + 1 切换线程）：**1200 次 socket closed 错误**。

        修法：**收方法名而不是 bound method**，
        在锁内 getattr(self._client, method_name) 解析 ——
        这样拿到的永远是**当前有效**的客户端，
        而 close 与使用之间被锁严格串行化，窗口彻底关闭。

        【issue #8 · H4 修正 2026-10-22 —— on_send 在锁内采样】
        `on_send` 是**可选回调**，在**锁内、紧邻实际调用之前**触发，
        用来记录「报文真正发出的时刻」。

        为什么需要它：H4 的指标口径 `timing_spread_ms`
        要的是「各设备**实际发出**指令的时刻差」。
        如果在调用方（锁外）采样，锁等待时间会被算进去 ——
        某台设备正被采集线程占着锁时，它的 send_at 会**提前**，
        口径失真。实测：锁被 2ms 周期地持有时，
        锁外采样最多提前 **1.5ms**，锁内采样为 **0**。

        keyword-only 参数（放在 `*args` 之后）——
        不会混进 **kwargs，不会被透传给底层 write_coil。

        【issue #8 · 修正 2026-10-22 —— 计时与站号都在锁内】
        ① **t0 移进锁内**：原来 t0 在锁外采样，
           等锁的时间被算进 _latencies —— 那是**排队耗时**不是 I/O 耗时。
           现在 t0 在锁内、紧邻实际调用前采样，与 on_send 同一口径。
        ② **device_id 锁内自动填**：原来调用点写 `device_id=self._slave_id`，
           而**实参在调用前求值** —— 那是锁外读的 _slave_id。
           切档案时 _slave_id / _client / _profile 会一起变，
           于是可能拿着**旧站号**去访问**新连接**。
           现在调用点传 device_id=None（或干脆不传），
           由 _timed 在锁内取当前的 self._slave_id。

        【2026-10-22 review 加固 —— resolve：地址等实参也必须在锁内解析】
        上面两个问题都源于同一件事：**实参在进函数之前就求值了**。
        device_id 已经改成锁内自动填，但**地址**（address）此前仍是
        调用方在外面算好的：

            addr = cli._map("coils", act["coil"])   # ← 锁外读档案地址表
            cli._timed('write_coil', address=addr, ...)

        `_map()` 读的是 `self._profile.address_map` ——
        切档案时档案与地址表会一起被换掉。于是存在这样的窗口：
            线程A: 锁外算出 addr（**旧档案**的地址）
            线程B: switch_profile() → 换档案 → 换连接
            线程A: 拿锁 → 用**旧地址**写**新连接** → 写到了错误的线圈

        锁挡不住这一下，因为被换掉的是地址表本身。
        修法：新增 keyword-only 参数 `resolve` ——
        它是一个**回调**，在**锁内**被调用，返回要合并进 kwargs 的字典。
        调用方把「怎么算地址」交给 _timed，由它在锁内执行：

            cli._timed('write_coil',
                       resolve=lambda: {"address": cli._map("coils", act["coil"])},
                       ...)

        这样地址、站号、客户端引用三者**同源同刻**，
        不会再出现「旧地址写新连接」。

        【2026-10-26 新增 keyword-only 参数 record_latency】
        默认 True（照旧记录耗时）。
        置 False 时**不写 `_latencies`** ——
        用于「连接存活探测」这类**非业务 I/O** 的报文：
        `_latencies` 是「指令下发 ≤100ms / 状态回传 ≤200ms」的取值来源，
        把探测报文混进去会让指标失真。
        """
        t0 = None
        try:
            # 持锁执行底层调用：同一时刻只允许一个线程碰这个 socket。
            # 锁是 RLock，所以 connect() 等内部再调用 _timed 也不会自死锁。
            with self._lock:
                # ⚠️ 顺序很重要：先 resolve（锁内解析地址等实参），
                # **再**解析客户端引用。
                # 因为 resolve 里可能会触发档案切换（换档案 → 换连接），
                # 若先取了 func 再 resolve，拿到的就是**已被换掉的旧客户端**
                # （socket 已关闭 → SocketClosedError）。
                # 现在的顺序保证：地址、站号、客户端引用三者同源同刻。
                #
                # ⚠️ 地址等实参也要在锁内解析（见上面 resolve 的说明）：
                # 调用方若在外面算好 address，切档案瞬间就会
                # 「用旧档案的地址写新连接」。resolve 回调在锁内执行。
                if resolve is not None:
                    resolved = resolve()
                    if resolved:
                        kwargs.update(resolved)
                # ⚠️ 必须在锁内解析：self._client 可能刚被 _rebuild_client 换掉
                func = getattr(self._client, method_name)
                # ⚠️ 站号也要在锁内取：调用方若写 device_id=self._slave_id，
                # 那个实参是在**锁外**求值的 —— 切档瞬间会拿到旧站号。
                # 传 None（或不传）时，这里用**当前**的 _slave_id。
                if kwargs.get("device_id") is None:
                    kwargs["device_id"] = self._slave_id
                # 锁内、紧邻实际调用前 —— 这才是「报文真正发出」的时刻
                if on_send is not None:
                    on_send()
                # t0 同样在锁内采样：等锁的时间是**排队耗时**，
                # 不该混进 I/O 耗时指标。
                t0 = time.perf_counter()
                result = func(*args, **kwargs)
        finally:
            if t0 is None:
                # 进锁前就出错了（getattr 失败等），没有有效的计时起点
                t0 = time.perf_counter()
            # 【语义合并 —— 2026-10-27 rebase】
            # 主仓库（HEAD）：`record` 开关 + 单一 `_latencies` 缓冲
            # 本 PR：读写**分桶**（_latencies_read / _latencies_write）
            #
            # 两者的目标不冲突，都要保留：
            # · `record_latency=False`（主仓库）——
            #   socket 存活探测不是业务 I/O，不能混进延迟指标
            # · `kind` 分桶（本 PR）——
            #   「指令下发 ≤100ms」与「状态回传 ≤200ms」是**两项独立指标**，
            #   混算等于自证不可信
            if record_latency:
                elapsed_ms = (time.perf_counter() - t0) * 1000
                self._record_latency(elapsed_ms, kind)

        # 异常响应也算一次操作，要记录成功/失败
        if result is not None and hasattr(result, "isError") and result.isError():
            raise ModbusError(str(result))
        return result

    def _record_latency(self, elapsed_ms: float, kind: str) -> None:
        """
        把一次操作的耗时记进对应的桶。

        【2026-10-21 读写分桶】
        kind="read"  -> _latencies_read   （状态回传 <=200ms 判据）
        kind="write" -> _latencies_write  （指令下发 <=100ms 判据）
        kind="all"   -> 两边都记（用于不区分读写的一般性统计）

        为什么必须拆：见 __init__ 里 _latencies_read/_latencies_write 的注释。
        核心一句话——**两项指标在赛题里各自独立，混算等于自证不可信。**
        """
        # 【2026-10-28 修复 review：append 必须在锁内】
        # 原来这里是**裸 append**（无锁）——
        # 因为调用点（_timed 的 finally）时 with self._lock 已退出。
        # 无锁 append 与 get_latency_stats 的无锁遍历并发时，
        # 快照可能落在一次 append 的中间。
        with self._lat_lock:
            if kind in ("read", "all"):
                self._latencies_read.append(elapsed_ms)
            if kind in ("write", "all"):
                self._latencies_write.append(elapsed_ms)

    # ================= 读传感器 =================

    @_profile_atomic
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
                'read_holding_registers',
                kind="read",
                address=base_addr, count=span)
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
                    'read_holding_registers',
                    kind="read",
                    address=addr, count=2)
                out[key] = round(
                    decode_real(rr.registers[:2], self._byte_order()), 2)
            except KeyError:
                continue
        return out

    @_profile_atomic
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
            'read_holding_registers',
            kind="read",
            address=base, count=count)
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

    @_profile_atomic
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
                'read_holding_registers',
                kind="read",
                address=addr_v, count=4)
            regs = rr.registers
            bo = self._byte_order()
            vel = round(decode_real(regs[0:2], bo), 2)
            acc = round(decode_real(regs[2:4], bo), 2)
        else:
            rv = self._timed(
                'read_holding_registers',
                kind="read",
                address=addr_v, count=2)
            ra = self._timed(
                'read_holding_registers',
                kind="read",
                address=addr_a, count=2)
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

    @_profile_atomic
    def read_material_arrived(self) -> bool:
        """
        读 Coil 0 物料到位信号。

        返回 True 表示物料已到位。
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读取物料信号")

        rr = self._timed(
            'read_coils',
            kind="read",
            address=self._map("coils", "material_arrived"), count=1)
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
            'read_holding_registers',
            kind="read",
            address=address, count=1)
        return int(rr.registers[0])

    @_profile_atomic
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
            'read_coils',
            kind="read",
            address=address, count=1)
        return bool(rr.bits[0])

    # ================= 其余功能码（补齐官方宣称的 8 个）=================
    # 【为什么补这三个（2026-10-29）】
    # docs/比赛要求对照清单.md 写的是「8 个功能码全通过
    # （FC01/02/03/04/05/06/15/16）」，但通讯层实际只封装了
    # FC01/03/05/06/16 五个 —— FC02/04/15 在协议层本来就能用，
    # 只是没有对应方法。文档与代码对不上时，答辩现场一调就露。
    # 现在补齐，让「8 个全通过」这句话有代码支撑。
    #
    # 用途说明：FC02/FC04 读的是**只读区**（离散输入 / 输入寄存器），
    # 工业现场常把「限位、急停、设备报警位」放这里 —— 它们不该被写，
    # 用 FC01/FC03 读会读到可写区，语义不对。FC15 一次写多个线圈，
    # 适合「同时置位多个执行标志」，避免分多次写出现中间态。

    def read_discrete_inputs(self, address: int, count: int = 1) -> List[bool]:
        """
        读离散输入（FC02）—— 只读开关量区。

        典型用途：限位开关、急停按钮、变频器故障位。
        与线圈（FC01）的区别：离散输入**外部只读**，程序不能写它，
        所以用 FC01 去读这些信号在语义上是错的。
        """
        if not self._ensure_connected():
            raise ModbusError(
                f"未连接到设备「{self.name}」，无法读离散输入")
        rr = self._timed('read_discrete_inputs',
                         address=address, count=count)
        return [bool(b) for b in rr.bits[:count]]

    def read_input_registers(self, address: int, count: int = 1) -> List[int]:
        """
        读输入寄存器（FC04）—— 只读数值区。

        典型用途：设备实测温度、电流等「只上报不可设」的量。
        与保持寄存器（FC03）的区别同 FC02/FC01：
        输入寄存器是设备侧只读的测量值。
        """
        if not self._ensure_connected():
            raise ModbusError(
                f"未连接到设备「{self.name}」，无法读输入寄存器")
        rr = self._timed('read_input_registers',
                         address=address, count=count)
        return list(rr.registers[:count])

    def write_coils(self, address: int, values: List[bool]) -> bool:
        """
        写一段线圈（FC15）—— 一次置位/复位多个开关量。

        为什么要它而不是循环调 write_coil：一次事务写完，
        从站要么全收到、要么全没收到，不会出现「前两个标志已动、
        第三个还没动」的中间态被设备读到 —— 现场最怕这种半截状态。
        """
        if not self._ensure_connected():
            raise ModbusError(
                f"未连接到设备「{self.name}」，无法写线圈段")
        payload = [bool(v) for v in values]
        self._timed('write_coils', address=address, values=payload)
        logger.info("设备「%s」写线圈段 address=%s -> %s",
                    self.name, address, payload)
        return True

    @_profile_atomic
    def read_coil_named(self, key: str) -> bool:
        """
        按业务名读线圈（走该设备的地址映射）。

        与 read_material_arrived 的分工：后者是写死 Coil 0 的业务语义，
        本方法是通用的按名读线圈，用于读取任意开关量信号（如执行标志）。
        """
        if not self._ensure_connected():
            raise ModbusError(f"未连接到设备「{self.name}」，无法读线圈")

        rr = self._timed(
            'read_coils',
            kind="read",
            address=self._map("coils", key), count=1)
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
            'write_coil',
            kind="write",
            address=address, value=value)
        logger.info("设备「%s」写线圈 address=%s -> %s",
                    self.name, address, value)
        return True

    @_profile_atomic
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
            'write_register',
            kind="write",
            address=address, value=int(value))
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
            'write_registers',
            kind="write",
            address=address, values=payload)
        logger.info("设备「%s」写寄存器段 address=%s -> %s",
                    self.name, address, payload)
        return True

    @_profile_atomic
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

        【2026-10-21 读写分桶】
        上面 4 个字段仍表示「全部操作」的汇总（向后兼容，页面与既有测试不受影响），
        另外补充两组按读写分列的字段：
            read_*仅统计读操作 —— 「状态回传 <=200ms」判据用这组
            write_*   仅统计写操作 —— 「指令下发 <=100ms」判据用这组

        为什么必须分列：两项指标在赛题里是各自独立的取证项。
        读写混算时，一次 150ms 的写线圈会把 max_ms 抬到 150，
        于是「状态回传达标」被判 false —— 可状态回传本身很快，
        指标是被一次无关的写操作冤枉的（反向亦然）。
        """
        # 【2026-10-27 修正 —— 同一个快照，避免两处统计口径不一致】
        # 原来这里对同一个 deque 做了**多次独立**读取：
        #     all_samples = list(self._latencies_read) + list(self._latencies_write)
        #     ... _stat(self._latencies_read, "avg") ...
        # 每次 list()/sum()/max() 都是一次独立遍历，
        # 而采集线程正在并发 append —— 两次遍历之间的数据可能已经变了。
        # 结果是同一个响应里，「全部操作」与「仅读操作」两组统计
        # 可能来自**不同的数据快照**，互相矛盾（比如 count 加起来对不上）。
        #
        # 修法：先各取**一份快照**，后续统计全部基于快照做。
        # 【为什么需要 _lat_lock】
        # 这里要分别 list() 两个 deque，**两次调用之间**若夹进一次
        # append，两个数就来自不同时刻（口径不自洽）。
        # 放进同一把锁 ⇒ 两个快照严格同刻。
        #
        # 【补充事实 —— 别把它想得太严重】
        # list(deque) 本身是原子的（C 层单次调用，GIL 保证其循环
        # 不会被另一个 Python 线程的 append 打断），
        # 所以单个 deque 的快照不会撕裂、也不会抛
        # "deque mutated during iteration"（实测 30 万次并发 0 次抛错）。
        # 这把锁防的是**两个 deque 之间的时刻差**，不是单桶的原子性。
        # 【2026-10-28 修复 review：快照必须在锁内取】
        # 与 _record_latency 的 append 用**同一把锁** ——
        # 保证「快照」与「append」互斥，不会取到撕裂的数据。
        # 临界区只有两次 list()，微秒级。
        with self._lat_lock:
            read_snapshot = list(self._latencies_read)
            write_snapshot = list(self._latencies_write)
        all_samples = read_snapshot + write_snapshot
        return {
            # ---- 全部操作（向后兼容，旧字段语义不变）----
            "avg_ms": self._stat(all_samples, "avg"),
            "max_ms": self._stat(all_samples, "max"),
            "min_ms": self._stat(all_samples, "min"),
            "count": len(all_samples),
            # ---- 仅读操作（「状态回传 <=200ms」判据）----
            "read_avg_ms": self._stat(read_snapshot, "avg"),
            "read_max_ms": self._stat(read_snapshot, "max"),
            "read_min_ms": self._stat(read_snapshot, "min"),
            "read_count": len(read_snapshot),
            # ---- 仅写操作（「指令下发 <=100ms」判据）----
            "write_avg_ms": self._stat(write_snapshot, "avg"),
            "write_max_ms": self._stat(write_snapshot, "max"),
            "write_min_ms": self._stat(write_snapshot, "min"),
            "write_count": len(write_snapshot),
        }

    @staticmethod
    def _stat(seq, which: str) -> float:
        """对deque/list 取 avg/max/min，空序列返回 0.0。"""
        if not seq:
            return 0.0
        if which == "avg":
            return round(sum(seq) / len(seq), 2)
        if which == "max":
            return round(max(seq), 2)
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
        # 【issue #8 · L2 修复 2026-10-21】
        # _stats 的复合读改写（+= / append / 截断）需要独立的锁。
        # 不用 self._lock：那个锁是保护 _clients 字典的，
        # 统计更新如果抢它，会把「设备列表操作」和「计数」耦合在一起，
        # 粒度不一致还容易把持锁时间拉长。
        self._stats_lock = threading.Lock()
        self._stats = {
            "connect_ok": 0,
            "connect_fail": 0,
            "coordinated_total": 0,
            "timing_errors": [],
        }

    # ----------------------------------------------------------------
    # 【2026-10-22 review 修正 —— 惰性兜底属性】
    #
    # 背景：L2 加固给 DeviceManager 引入了独立的 `_stats_lock`，
    # 而 `coordinated_send()` / `get_stats()` 会**无条件**用到它。
    # 只要有人**手工构造** DeviceManager（绕过 __init__），
    # 这两个方法就会直接崩：
    #
    #     mgr = DeviceManager.__new__(DeviceManager)   # 绕过 __init__
    #     mgr.coordinated_send(actions)
    #     -> AttributeError: 'DeviceManager' object has no attribute '_stats_lock'
    #
    # 测试里为了绕过「__init__ 会真连设备」而用 `__new__` 造桩，
    # 于是每加一个 __init__ 里建的属性，桩就得跟着补一次 ——
    # 这次补了 `_stats_lock`，下次加 `_xxx_lock` 又要再补一遍，
    # 漏补就是**整个测试文件崩掉**（而且崩在用例之外，很难定位）。
    #
    # 修法：把「__init__ 里建、但方法无条件依赖」的属性，
    # 统一用 __getattr__ 惰性补齐 ——
    # 正常路径（走 __init__）完全不受影响，
    # 手工构造的桩第一次用到时才补上，**不会崩**。
    #
    # 为什么要用 __getattr__ 而不是「在每个方法里写 getattr 默认值」：
    #   - 后者要在**每个**使用点写一遍，漏一个就崩；
    #   - __getattr__ 只在属性**确实不存在**时触发，
    #     正常实例早已在 __init__ 里建好，压根不会进这里。
    def __getattr__(self, name):
        """惰性补齐「__init__ 里建、但方法无条件依赖」的属性。

        只处理这两个 —— 其它属性缺失仍然是真 bug，
        应该照常抛 AttributeError，不能被这里悄悄掩盖。
        """
        # 注意：__getattr__ 只在**正常查找失败**时调用，
        # 所以这里不能访问 self 的其它属性（会递归）。
        if name == "_stats_lock":
            lock = threading.Lock()
            self.__dict__["_stats_lock"] = lock
            return lock
        if name == "_stats":
            stats = {
                "connect_ok": 0,
                "connect_fail": 0,
                "coordinated_total": 0,
                "timing_errors": [],
            }
            self.__dict__["_stats"] = stats
            return stats
        raise AttributeError(
            f"{type(self).__name__!r} object has no attribute {name!r}")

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
                with self._stats_lock:
                    self._stats["connect_ok"] += 1
            else:
                with self._stats_lock:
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

        【issue #8 · H4 修复 2026-10-21 —— 测量口径澄清】
        原来的实现只记录每台设备的**完成时刻**（at_ms），
        算 spread = max - min。

        问题：这个值把**串行 I/O 的累积耗时**也算进去了 ——
        第 1 台写完（含网络往返）之后第 2 台才开始写，
        所以第 2 台的 at_ms 天然比第 1 台大。
        测到的是「串行写操作的完成时刻差」，
        **不是**「各设备实际开始动作的时间差」。

        前一台设备的网络延迟/超时/响应慢，都会累积到后续设备的时间戳里。
        所以原来的数字不能用来证明「多设备动作时序误差 ≤50ms」。

        修复：**改为并行下发** + 分别记录两个时刻 ——
          1. `timing_spread_ms`：**实际发出时刻**的最大值 - 最小值
             （命令下发离散度 —— 这是我们能测、也确实测准的）
          2. `done_spread_ms`：完成时刻的最大值 - 最小值
             （含各设备自身响应耗时，**只作参考，不能当指标**）
        并在返回值里用 `metric_scope` 明确写出测的是什么。

        ⚠️ 只改记法不够：原来**串行**下发时，
        第 1 台写完（含量 RTT）之后第 2 台才开始，
        所以第 2 台的"发出时刻"天然晚了一个 RTT ——
        实测设备B 慢 120ms 时 send 离散度也是 121ms，与 done 几乎一样。
        真正的解法是**并行下发**（各设备独立客户端 + 独立锁，互不阻塞）。

        诚实边界：
          本函数测量的是**命令下发时序**，不是**物理动作同步误差**。
          后者需要设备侧时间戳、硬件触发或外部测量设备才能验证。
          答辩口径：「命令下发时序离散度 ≤Xms（要求≤50ms）；
          物理动作同步靠 Sim IPT 实机验证」。

        实现要点：
          1. **先连接所有设备**（连接耗时不计入时序，
             因为现场「动作时序」指的是设备收到指令的时间差，
             不是指令发起的时间差）
          2. **并行下发**，各设备独立客户端独立锁
          3. 分别记录发出与完成时刻，两个口径分别给结论，不混用
        """
        if not actions:
            return {"ok": False, "error": "没有要下发的指令"}

        # ---- 第1 步：确保所有目标设备在线（不计入时序）----
        # 【bug 修复 2026-10-21】这里必须把 action 一起存进 targets。
        # 原来的写法是第 1 步循环用变量 a，第 2 步循环又用 a，
        # 而第 1 步循环结束后 a 指向【最后一个】action ——
        # 于是第 2 步给**所有**设备下发的都是最后一个 action 的指令。
        # 实测复现：actions=[A:robot_running, B:gripper_close] 时，
        # 设备 A 收到的是 gripper_close 而不是自己的 robot_running。
        # 多设备协同是决赛要求（官方 2.2.3「动作时序精准匹配」），
        # 错发指令会让这个演示直接失效。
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

        # ---- 第 2 步：并行下发 ----
        # 【issue #8 · H4 修复 2026-10-21 —— 改为并行】
        # 原来这里是**串行**的，即使记录"发出时刻"也会被污染：
        # 第 1 台的 write_coil 返回之前，第 2 台根本没开始，
        # 所以第 2 台的"发出时刻"天然晚了一个 RTT。
        # 实测：设备B 慢 120ms → 串行下 send 离散度也是 121ms，
        # 跟 done_spread 几乎一样 —— 换个记法没解决问题。
        #
        # 真正的问题在"串行"本身。改成并行下发：
        #   - 每个设备有独立客户端（client_for 按档案 id 缓存）
        #   - 每个客户端有自己的锁，互不阻塞
        #   - ThreadPoolExecutor 提交后各线程几乎同时进入 write_coil
        # 这样"实际发出时刻"的离散度才真正反映下发同步性，
        # 而单台设备慢只影响它自己的完成时刻。
        #
        # 诚实边界（不变）：这测的是**命令下发时序**，
        # 不是物理动作同步误差。后者需设备侧时间戳/硬件触发/外部测量设备。
        base = time.perf_counter()
        marks: list[dict] = []
        errors: list[str] = []

        # 【2026-10-22 冲突解决残留清理】
        # 合并 H4（并行下发）与 H5（锁内解析）时，旧的**串行**下发块
        # 被留在了 _send_one 之前 —— 它会先执行并把 marks 填成旧格式
        # （没有 send_at_ms），导致后面算时序误差时 KeyError。
        # 现在只保留并行版。

        def _send_one(p, cli, act):
            """下发一条指令，返回该设备的时刻记录。"""
            # 【H4 修正 2026-10-22】send_at 改为**在 cli 的锁内**采样。
            #
            # 原来是在这里（锁外）采样 time.perf_counter()，
            # 然后才进 cli._timed() 拿锁 —— 两者之间隔着：
            #   1. 等待 cli 的锁（该设备正被采集线程占用时会等几 ms）
            #   2. getattr 解析客户端引用
            # 这段时间会被算进「实际发出时刻」之前，
            # 导致 send_at **系统性提前**，指标口径 timing_spread_ms 失真。
            #
            # 现在用 _timed 的 on_send 回调：
            # 它在**锁内、紧邻 write_coil 实际调用之前**触发，
            # 采到的就是「报文真正发出的时刻」。
            send_at = [0.0]        # 用列表包一下，供闭包回填
            # 【2026-10-22 review 加固 —— 地址也必须在锁内解析】
            # 原来这里写的是：
            #     addr = cli._map("coils", act["coil"])      ← 锁外
            #     cli._timed('write_coil', address=addr, ...)
            # `_map()` 读的是 cli._profile.address_map，
            # 而 switch_profile() 会在锁内把档案连同地址表一起换掉。
            # 于是切档瞬间会出现：
            #     线程A: 锁外算出 addr（旧档案的地址）
            #     线程B: switch_profile() → 换档案 + 换连接
            #     线程A: 进锁 → 用**旧地址**写**新连接** → 写错线圈
            # 锁挡不住，因为被换掉的是地址表本身。
            # 现在把「怎么算地址」交给 _timed，由它在**锁内**执行：
            # 地址、站号、客户端引用三者同源同刻。
            #
            # 【H5 加固 2026-10-22】传方法名而不是 bound method ——
            # 跨客户端调用（cli 不是 self），要在 cli 自己的锁内
            # 解析它当前的客户端引用，否则切档案时可能用到已关闭的旧客户端。
            #
            # device_id 同样**不显式传** —— 实参会锁外求值；
            # 传 None 让 _timed 在锁内取 cli 当前的 _slave_id。
            cli._timed('write_coil',
            kind="write",
                       resolve=lambda: {
                           "address": cli._map("coils", act["coil"])},
                       value=bool(act["value"]),
                       device_id=None,
                       on_send=lambda: send_at.__setitem__(
                           0, time.perf_counter()))
            done_at = time.perf_counter()
            return {
                "id": p.id,
                "name": p.name,
                "role": p.role,
                "coil": act["coil"],
                "value": bool(act["value"]),
                "send_at_ms": round((send_at[0] - base) * 1000, 3),
                "at_ms": round((done_at - base) * 1000, 3),
                "io_ms": round((done_at - send_at[0]) * 1000, 3),
            }

        with ThreadPoolExecutor(max_workers=max(1, len(targets))) as pool:
            futures = {pool.submit(_send_one, p, cli, act): (p, cli, act)
                       for p, cli, act in targets}
            for fut, (p, cli, act) in futures.items():
                try:
                    marks.append(fut.result(timeout=30))
                except Exception as e:
                    errors.append(f"{p.name}: {e}")

        # ---- 第 3 步：算两个口径的时序误差 ----
        if len(marks) >= 2:
            send_times = [m["send_at_ms"] for m in marks]
            done_times = [m["at_ms"] for m in marks]
            # 口径 1（指标口径）：命令下发的离散度
            send_spread = max(send_times) - min(send_times)
            # 口径 2（参考）：含串行 I/O 累积的完成时刻差
            done_spread = max(done_times) - min(done_times)
        else:
            send_spread = 0.0
            done_spread = 0.0

        # 【issue #8 · L2 修复 2026-10-21】统计更新持锁
        with self._stats_lock:
            self._stats["coordinated_total"] += 1
            self._stats["timing_errors"].append(round(send_spread, 3))
            if len(self._stats["timing_errors"]) > 100:
                self._stats["timing_errors"] = self._stats["timing_errors"][-100:]

        logger.info("多设备协同下发 %d 台，命令下发离散度 %.3fms（完成时刻差 %.3fms，含串行 I/O 累积）",
                    len(marks), send_spread, done_spread)
        return {
            "ok": not errors,
            "devices": marks,
            "device_count": len(marks),
            # 指标口径：命令下发时序离散度
            "timing_spread_ms": round(send_spread, 3),
            "limit_ms": 50,
            "meets_limit": send_spread <= 50,
            # 参考口径：完成时刻差（含串行 I/O 累积，不作指标）
            "done_spread_ms": round(done_spread, 3),
            "metric_scope": "命令下发时序离散度（各设备实际发出时刻的最大差）",
            "metric_limit_note": (
                "本值测的是命令下发时序，不是物理动作同步误差。"
                "物理动作同步需设备侧时间戳/硬件触发/外部测量设备验证。"),
            "errors": errors,
            "metric_desc": "官方表3：多设备动作时序误差 <=50ms（命令下发口径）",
        }

    def get_stats(self) -> dict:
        """
        调度统计，供答辩取证。

        【issue #8 · H4 修复 2026-10-21】
        timing_* 系列现在是**命令下发时序离散度**（各设备实际发出时刻的最大差），
        不是物理动作同步误差 —— 口径见 coordinated_send 的说明。
        """
        # 【issue #8 · L2 修复 2026-10-21】读取也要持锁取快照 ——
        # 否则可能读到「append 了但还没截断」的中间状态。
        with self._stats_lock:
            errs = list(self._stats["timing_errors"])
            connect_ok = self._stats["connect_ok"]
            connect_fail = self._stats["connect_fail"]
            coordinated_total = self._stats["coordinated_total"]
        return {
            "connect_ok": connect_ok,
            "connect_fail": connect_fail,
            "coordinated_total": coordinated_total,
            "timing_last_ms": errs[-1] if errs else None,
            "timing_max_ms": max(errs) if errs else None,
            "timing_avg_ms": round(sum(errs) / len(errs), 3) if errs else None,
            "limit_ms": 50,
            "all_within_limit": all(e <= 50 for e in errs) if errs else None,
            "metric_scope": "命令下发时序离散度（各设备实际发出时刻的最大差）",
            "metric_limit_note": (
                "命令下发时序，不等于物理动作同步误差；"
                "后者需设备侧时间戳/硬件触发/外部测量设备验证。"),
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
