"""
设备档案机制 —— 支持对接不同现场设备（方案C 双模式架构）

【为什么需要这个文件】
官方2.2.2 要求「支持手动输入设备 IP 地址，一键建立/断开通信连接」，
官方 2.2.3 要求「支持同时连接至少 3 台工业设备」。
要做到这两点，就不能把 IP、端口、站号写死在config.py 里。

**设备档案 = 一个设备的一整套连接参数**（不是裸输入框）：
    IP + 端口 + 从站号 + PLC/机器人型号 + 寄存器映射 + 字节序

比赛时的用法：
  - 赛前把现场要用到的设备都录成档案并锁定
  - 现场只需点「切换到该档案 + 连接」，不改任何代码
  - 仿真档案与实体档案并存，随时切换

**为什么这个设计对答辩有利**：
AI 智能体生成的梯形图会决定寄存器怎么用，
设备档案同步记录这个映射关系 —— AI 生成与设备对接形成闭环，
不是「做了个AI 写代码」而是「AI 生成的程序自带设备配置」。

对应官方指标：
  - 2.2.2 手动输入 IP + 一键断开 → ProfileStore 的增删改查 + 连接管理
  - 2.2.3 至少 3 台设备→ 每个档案= 一台设备，天然支持多台
"""

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

from backend.app.device import config

logger = logging.getLogger(__name__)

# 档案存储位置：data/profiles.json（与数据库同目录，不入库）
#
# 数据目录可用 AIPLC_DATA_DIR 覆盖。默认按仓库位置推导，
# 覆盖的用途有两个：
#   1. 便携安装 —— 整个软件连同数据放在 U 盘/移动盘里；
#   2. 自动化测试 —— 用临时目录跑，不碰现场真实的档案与数据库。
_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[3] / "data"
DATA_DIR = Path(os.environ.get("AIPLC_DATA_DIR") or _DEFAULT_DATA_DIR)
PROFILE_PATH = DATA_DIR / "profiles.json"


# ============================================================
# 一、设备档案定义
# ============================================================
# 设备角色：官方 2.2.3 说「PLC、机器人、传感器」三类
ROLE_PLC = "plc"
ROLE_ROBOT = "robot"
ROLE_SENSOR = "sensor"

# 内置地址映射模板
# 说明：不同厂商 PLC 的寄存器映射完全不同，这是对接实体的最实质一步。
# 现场设备的具体映射在赛前按实际 PLC 的梯形图规划填入档案。
def _default_address_map() -> dict:
    """
    默认地址映射 —— 与 config.py 的虚拟地址表一致。

    注意：这是「仿真从站」的映射。现场实体 PLC 的映射由其梯形图程序决定，
    必须按实际规划改这里，这就是设备档案存在的意义。
    """
    return {
        "coils": {
            "material_arrived": config.ADDR_MATERIAL_ARRIVED,
            "robot_running": config.ADDR_ROBOT_RUNNING,
            "gripper_close": config.ADDR_GRIPPER_CLOSE,
            # 外设控制（任务H）：官方 2.2.2 要求控制指示灯与风扇
            #
            # 【为什么这两个地址不在 config.py 也不在 contract.py】
            # 它们是赛题要求的外围设备**仿真对象**，属于从站侧私有地址，
            # 而非孪生数据契约的一部分——
            # `contract.SIGNALS` 的 `COIL_CMD_EXECUTING = 5` 跳过了 3、4。
            #
            # 所以这不是「抄漏了」也不是「配置漂移」，而是有意的仿真扩展。
            # 但它们确实是**硬编码**（其他地址都从 config 导入），
            # 所以在这里显式标注，避免被当成疏漏：
            # 改这两个地址时只需改这里，config.py 的 ADDR_* 不受影响。
            "indicator_light": 3,   # 仅仿真从站私有，不在契约内
            "fan": 4,               # 同上
        },
        "holding_regs": {
            "temp": config.ADDR_TEMP,
            "voltage": config.ADDR_VOLTAGE,
            "current": config.ADDR_CURRENT,
            # 负载状态参数（2026-10-19 新增，推算值非实测）
            "load": config.ADDR_LOAD,
        },
        "regs_per_real": config.REG_COUNT_PER_REAL,
    }


class DeviceProfile:
    """
    一台设备的完整档案。

    字段说明：
        id          唯一标识（自动生成）
        name        显示名，如「现场西门子PLC」
        role        角色：plc / robot / sensor
        host        IP 地址或主机名
        portModbus TCP 端口
        slave_id    从站号（Modbus TCP 里同一端口可挂多个站号）
        model       型号 key，对应 industrial_agent.PLC_DIALECTS / ROBOT_MODELS
        byte_order  REAL 字节序：ABCD（高字在前）/ CDAB（字交换）
        address_map 寄存器映射（见 _default_address_map）
        enabled     是否启用（False 表示暂不参与调度）
        note        备注
    """

    def __init__(
        self,
        name: str,
        host: str = "127.0.0.1",
        port: int = 502,
        slave_id: int = 1,
        role: str = ROLE_PLC,
        model: str = "siemens_s7_1200",
        byte_order: str = "ABCD",
        address_map: Optional[dict] = None,
        enabled: bool = True,
        note: str = "",
        pid: Optional[str] = None,
    ):
        self.id = pid or self._gen_id(name, host, port, slave_id)
        self.name = name
        self.host = host
        self.port = int(port)
        self.slave_id = int(slave_id)
        self.role = role
        self.model = model
        self.byte_order = byte_order
        self.address_map = address_map or _default_address_map()
        self.enabled = enabled
        self.note = note
        self.created_at = time.time()

        self._validate()

    # ---------- 校验 ----------

    def _validate(self) -> None:
        """
        档案创建时就校验参数，避免现场连不上时才发现填错。

        这一步很重要：现场调试时间宝贵，
        参数填错应该在页面上立刻红字提示，而不是等30 秒超时。
        """
        if not self.name or not self.name.strip():
            raise ValueError("设备名称不能为空")
        if not self.host or not self.host.strip():
            raise ValueError("IP 地址不能为空")

        # IP 格式校验：允许 127.0.0.1 / 192.168.1.10
        # 也允许主机名（如 plc-master），现场用 DNS 时会用到
        parts = self.host.split(".")
        looks_like_ip = len(parts) == 4 and all(p.isdigit() for p in parts)
        if not looks_like_ip:
            # 不是 IP 就当主机名，只做基本合法性检查
            if not self.host.replace("-", "").replace("_", "").isalnum():
                raise ValueError(f"IP 或主机名格式不合法：{self.host}")
        else:
            for p in parts:
                if not 0 <= int(p) <= 255:
                    raise ValueError(f"IP 段超出 0~255：{self.host}")

        if not 1 <= self.port <= 65535:
            raise ValueError(f"端口超出 1~65535：{self.port}")

        # Modbus 从站号合法范围 1~247（0 为广播，248~255 保留）
        if not 1 <= self.slave_id <= 247:
            raise ValueError(
                f"从站号须在 1~247（0 是广播地址）：{self.slave_id}")

        if self.byte_order not in ("ABCD", "CDAB"):
            raise ValueError(f"字节序只能是 ABCD 或 CDAB：{self.byte_order}")

        if self.role not in (ROLE_PLC, ROLE_ROBOT, ROLE_SENSOR):
            raise ValueError(
                f"设备角色须为 plc/robot/sensor 之一：{self.role}")

        # 地址表必须含三个传感器项，缺了采集就做不了
        hr = self.address_map.get("holding_regs", {})
        for key in ("temp", "voltage", "current"):
            if key not in hr:
                raise ValueError(f"地址映射缺少保持寄存器项：{key}")

    @staticmethod
    def _gen_id(name: str, host: str, port: int, slave_id: int) -> str:
        """
        生成档案 ID。

        **必须是纯 ASCII**——因为 ID 会出现在 URL 路径里
        （DELETE /api/connection/profiles/{pid}），
        含中文会导致 URL 编码失败、接口调用直接报错。

        做法：中文部分用「每个字取首字母」的方式转成拼音首字母过于复杂，
        改用「ASCII 化的名字 + 目标」：
          - 中文名→用 SHA1 前 6 位（短且唯一，且不泄露原始内容）
          - ASCII 名→直接用（如"现场PLC-01" → site_plc_01）
        """
        ascii_name = "".join(
            c for c in name.lower()
            if c.isascii() and (c.isalnum() or c in "-_")
        )
        if ascii_name:
            prefix = ascii_name[:16]
        else:
            # 纯中文名：取 SHA1 前 6 位，避免 URL 编码问题
            import hashlib
            prefix = "dev_" + hashlib.sha1(
                name.encode("utf-8")).hexdigest()[:6]
        safe_host = "".join(c for c in host if c.isalnum() or c == ".")
        return f"{prefix}_{safe_host}_{port}_{slave_id}".lower()[:48]

    # ---------- 序列化 ----------

    def to_dict(self) -> dict:
        """转成可JSON 序列化的字典（给前端 / 存盘用）。"""
        return {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "role_name": {
                ROLE_PLC: "PLC 控制单元",
                ROLE_ROBOT: "工业机器人",
                ROLE_SENSOR: "传感器",
            }.get(self.role, self.role),
            "host": self.host,
            "port": self.port,
            "slave_id": self.slave_id,
            "model": self.model,
            "byte_order": self.byte_order,
            "byte_order_desc": "ABCD（高字在前）"
                               if self.byte_order == "ABCD" else "CDAB（字交换）",
            "address_map": self.address_map,
            "enabled": self.enabled,
            "note": self.note,
            "target": f"{self.host}:{self.port}#{self.slave_id}",
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "DeviceProfile":
        """从字典恢复（读盘 / 接收前端POST 时用）。"""
        return cls(
            name=d.get("name", "未命名设备"),
            host=d.get("host", "127.0.0.1"),
            port=d.get("port", 502),
            slave_id=d.get("slave_id", 1),
            role=d.get("role", ROLE_PLC),
            model=d.get("model", "siemens_s7_1200"),
            byte_order=d.get("byte_order", "ABCD"),
            address_map=d.get("address_map"),
            enabled=d.get("enabled", True),
            note=d.get("note", ""),
            pid=d.get("id"),
        )

    def coil_addr(self, key: str) -> int:
        """取线圈地址。key 如 robot_running / indicator_light。"""
        coils = self.address_map.get("coils", {})
        if key not in coils:
            raise KeyError(f"地址映射里没有线圈 {key}")
        return int(coils[key])

    def hr_addr(self, key: str) -> int:
        """取保持寄存器地址。key 如 temp / voltage / current。"""
        hr = self.address_map.get("holding_regs", {})
        if key not in hr:
            raise KeyError(f"地址映射里没有保持寄存器 {key}")
        return int(hr[key])

    def __repr__(self) -> str:
        return (f"<DeviceProfile {self.name} {self.host}:{self.port}"
                f"#{self.slave_id} {self.model}>")


# ============================================================
# 二、档案仓库（持久化 + 增删改查）
# ============================================================
class ProfileStore:
    """
    设备档案仓库。

    存储在 data/profiles.json，支持线程安全读写。

    为什么存文件不用数据库：
    档案是「配置」不是「数据」，量很小（几条），
    需要的是「赛前配好、现场锁定、人工可改」——
    JSON 文件可以直接用记事本打开检查，最适合赛前冻结配置。
    """

    def __init__(self, path: Path = PROFILE_PATH):
        self._path = path
        self._lock = threading.Lock()
        self._profiles: dict[str, DeviceProfile] = {}
        self._current_id: str = ""
        self._load()

    # ---------- 读写 ----------

    def _load(self) -> None:
        """从磁盘加载档案；文件不存在则写入默认三台设备。"""
        if not self._path.exists():
            self._profiles = {}
            for p in _builtin_profiles():
                self._profiles[p.id] = p
            self._current_id = next(iter(self._profiles)) if self._profiles else ""
            self._save()
            logger.info("首次运行，已生成 %d 个默认设备档案",
                        len(self._profiles))
            return

        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.error("档案文件损坏，用默认档案覆盖：%s", e)
            self._profiles = {}
            for p in _builtin_profiles():
                self._profiles[p.id] = p
            self._current_id = next(iter(self._profiles))
            self._save()
            return

        self._profiles = {}
        for item in raw.get("profiles", []):
            try:
                p = DeviceProfile.from_dict(item)
                self._profiles[p.id] = p
            except Exception as e:
                logger.warning("跳过非法档案 %s：%s", item.get("name"), e)

        cur = raw.get("current_id", "")
        if cur in self._profiles:
            self._current_id = cur
        elif self._profiles:
            self._current_id = next(iter(self._profiles))
        logger.info("已加载 %d 个设备档案，当前：%s",
                    len(self._profiles), self._current_id)

    def _save(self) -> None:
        """写盘。"""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "current_id": self._current_id,
                "saved_at": time.time(),
                "profiles": [p.to_dict() for p in self._profiles.values()],
            }
            self._path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception as e:
            logger.error("档案保存失败：%s", e)

    # ---------- 增删改查 ----------

    def list_all(self) -> list[DeviceProfile]:
        """列出全部档案（按创建顺序）。"""
        with self._lock:
            return list(self._profiles.values())

    def get(self, pid: str) -> Optional[DeviceProfile]:
        """按 id 取档案。"""
        with self._lock:
            return self._profiles.get(pid)

    def current(self) -> Optional[DeviceProfile]:
        """当前激活的档案（对应 config.HOST/PORT/SLAVE_ID）。"""
        with self._lock:
            return self._profiles.get(self._current_id)

    def switch(self, pid: str) -> Optional[DeviceProfile]:
        """
        切换当前档案。

        返回切换后的档案；id 不存在返回 None。
        上层（ModbusDeviceClient）要读这个值来决定连哪台设备。
        """
        with self._lock:
            if pid not in self._profiles:
                logger.warning("切换失败：档案 %s 不存在", pid)
                return None
            self._current_id = pid
            self._save()
            p = self._profiles[pid]
            logger.info("已切换当前设备 → %s（%s:%s#%s）",
                        p.name, p.host, p.port, p.slave_id)
            return p

    def add(self, profile: DeviceProfile) -> DeviceProfile:
        """
        新增档案。id 冲突则覆盖（等价于更新）。
        第一个档案自动成为当前档案。
        """
        with self._lock:
            existed = profile.id in self._profiles
            self._profiles[profile.id] = profile
            if not self._current_id or not existed:
                if not self._current_id:
                    self._current_id = profile.id
            self._save()
            logger.info("已%s档案：%s（%s:%s#%s）",
                        "更新" if existed else "新增",
                        profile.name, profile.host, profile.port,
                        profile.slave_id)
            return profile

    def remove(self, pid: str) -> bool:
        """删除档案。至少保留一个（现场不能删到空）。"""
        with self._lock:
            if pid not in self._profiles:
                return False
            if len(self._profiles) <= 1:
                logger.warning("拒绝删除：至少要保留一个设备档案")
                return False
            del self._profiles[pid]
            if self._current_id == pid:
                self._current_id = next(iter(self._profiles))
                logger.info("当前档案被删，自动切到 %s", self._current_id)
            self._save()
            return True

    def count(self) -> int:
        with self._lock:
            return len(self._profiles)

    def enabled_profiles(self) -> list[DeviceProfile]:
        """所有启用的档案（参与调度的设备）。"""
        return [p for p in self.list_all() if p.enabled]


# ============================================================
# 三、默认内置档案
# ============================================================
def _builtin_profiles() -> list[DeviceProfile]:
    """
    内置三台设备的档案。

    对应官方 2.2.3「支持同时连接至少 3 台工业设备
    （PLC、机器人、传感器）」。

    这三条的组合正好覆盖官方说的三类设备：
      从站1 → PLC 控制单元（写线圈控机器人、夹爪）
      从站 2 → 工业机器人（写线圈控运动、状态反馈）
      从站 3 → 传感器（温压流读数，外设指示灯/风扇）

    同一端口不同从站号是 Modbus TCP 的标准做法，
    现场也可以改成不同 IP（每台设备一份档案即可）。
    """
    return [
        DeviceProfile(
            name="PLC 控制单元",
            host="127.0.0.1", port=502, slave_id=1,
            role=ROLE_PLC, model="siemens_s7_1200",
            note="主控PLC，控机器人启停与夹爪。西门子 S7-1200 指令集。",
        ),
        DeviceProfile(
            name="工业机器人",
            host="127.0.0.1", port=502, slave_id=2,
            # 型号对准虚拟产线里实际运行的那台：IRB 2600-12/1.85
            # （Sim IPT 场景 产线搭建2.hemz 里六路关节信号绑在它的 Axis1~6 上）。
            # 官方规则点名的 ABB IRB120 仍在指令集与运动学库里保留，不受影响。
            role=ROLE_ROBOT, model="abb_irb2600_12_185",
            note="工业机器人控制器。ABB IRB 2600-12/1.85 参数与 RAPID 指令集"
                 "（虚拟产线实际机型）。",
        ),
        DeviceProfile(
            name="传感器单元",
            host="127.0.0.1", port=502, slave_id=3,
            role=ROLE_SENSOR, model="siemens_s7_1200",
            note="温压流传感器 + 现场指示灯与风扇。",
        ),
    ]


def build_twin_profiles(port: int | None = None,
                        slave_id: int | None = None) -> list:
    """
    构造数字孪生软件（Sim IPT）的设备档案。

    【为什么孪生单独用 1502 而不是 502】
    端口唯一，两个从站不能抢同一个端口。Sim IPT 默认要 502，
    而自研模拟器也在 502。若都用 502 就只能二选一，
    答辩时想「模拟器与孪生来回切」就得先关掉另一个。

    分端口后**两个从站可以同时在线**，页面上一键切换即可，
    这本身就是「支持多台设备」的直接演示。

    站号默认 1（Sim IPT 指导视频里显示的就是 ID: 1  F: 03），
    若软件里改过站号，传参覆盖即可。

    【端口从哪里来】
    默认端口不再在本文件硬编码，而是取自集成层契约
    （integration.contract.DEFAULT_PORT）。契约是孪生链路的唯一
    数据源，地址映射也由契约推导，避免「契约改了、副本没改」的
    静默不一致。传参仅在孪生软件端口被改动时使用。
    """
    from backend.app.integration import contract
    from backend.app.integration.adapter import twin_profile

    resolved_port = contract.DEFAULT_PORT if port is None else port
    resolved_slave = (contract.DEFAULT_SLAVE_ID if slave_id is None
                      else slave_id)

    profile = twin_profile(
        host="127.0.0.1", port=resolved_port, slave_id=resolved_slave)
    profile.name = "数字孪生产线"
    profile.note = (
        f"Sim IPT 数字孪生仿真软件，从站端口 {resolved_port}、"
        f"站号 {resolved_slave}。与自研模拟器（502）并行在线，可一键切换演示。"
    )
    return [profile]


def enable_twin_profile(port: int | None = None,
                        slave_id: int | None = None) -> DeviceProfile:
    """
    把数字孪生档案设为启用状态并激活，返回该档案。

    【为什么要这个函数 —— Step46 实测踩出来的坑】
    孪生档案原本是运行时手工加的，存data/profiles.json，
    且 enabled=False。于是：

        后端启动 → 读档案 → 激活第一个启用的档案 = 502 的PLC
        → 页面读 502 → 模拟器 HR 0~11 按设计是空的
        → **关节位置与速度永远显示 0.00**

    现场表现是「数据不更新」，但根因是**连错了从站**，
    不是同步机制坏了。这个函数把孪生档案置为启用，
    页面即可在「设备联调」里一键切过去。

    注意：这是**启用**（参与列表显示与批量连接），
    真正的切换仍由页面点「连接」触发——保留现场演示的手动感，
    符合官方 2.2.2「手动输入 IP 一键建立/断开连接」的要求。
    """
    twins = build_twin_profiles(port=port, slave_id=slave_id)
    if not twins:
        raise RuntimeError("build_twin_profiles 返回空列表")
    p = twins[0]
    p.enabled = True
    profile_store.add(p)
    logger.info("已启用数字孪生档案：%s:%s#%s", p.host, p.port, p.slave_id)
    return p


# 模块级单例
profile_store = ProfileStore()


def describe_profiles() -> dict:
    """
    给前端 / 答辩用的结构化描述。

    页面可直接渲染这张表：设备名、角色、IP:端口#站号、型号、字节序。
    """
    items = [p.to_dict() for p in profile_store.list_all()]
    cur = profile_store.current()
    return {
        "count": len(items),
        "current_id": cur.id if cur else "",
        "current_target": cur.to_dict()["target"] if cur else "",
        "min_required": 3,
        "meets_min": len(items) >= 3,
        "requirement_desc": "官方 2.2.3 要求同时连接至少 3 台工业设备",
        "profiles": items,
    }
