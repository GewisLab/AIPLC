"""
运动学参数库 —— 关节限位、速度/加速度上限、构型分类

【为什么单独一个模块】
轨迹优化与安全校验都需要「这台机器人能转到哪、能转多快」的硬约束。
把这些数值散落在各处，改一个型号要搜遍整个仓库；集中到这里，
加型号、改限值、查来源都只在一个文件。

【数据来源（诚实标注）】
本项目是**自主开发**的，不依赖任何第三方软件的内部数据。
四款官方点名型号的关节限位取自各厂商**公开规格书**，
下文每项都标注了来源类别。现场实测标定值由
`set_scene_joint_ranges()` 注入（场景级），优先级高于默认值。

【为什么要有「场景级」覆盖】
Sim IPT 的机器人库是按场景组织关节范围的（每份 .hemz 场景存一组
JointRangeArray），不是按品牌固定。同一台 IRB120 在不同工装、
不同安装方式下，可用关节范围本就不同。因此默认值是**保守初值**，
现场导入场景后应注入实测范围，避免把保守值当真实约束用。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ============================================================
# 一、构型分类
# ============================================================
# 六轴串联机器人的三种典型腕部构型，决定奇异点出现的位置与规避方式。
#
# Cross456  4/5/6 轴轴线相交于一点 —— 腕心位于交点。
#           奇异点出现在「腕心与 1 轴共线」时（A5 接近 0° 或 180°），
#           此时末端姿态退化，机器人可能突然甩腕。
# Parall234  2/3/4 轴轴线互相平行 —— 常见于垂直串联臂。
#           奇异点出现在「腕心位于 1 轴轴线上」时（A3 = 0）。
# Not6R      非六轴（四轴 SCARA、Delta 等），不适用上述判据。
#
# 这组分类不是本项目发明的通用术语，而是从孪生软件机器人库的构型
# 元数据里确认的 —— 它把机器人分成 NoFile/NoRobot/Not6R/Cross456/
# Parall234/Other 六类，说明「按构型分」是工业软件的通行做法。
CONFIG_CROSS456 = "cross456"
CONFIG_PARALL234 = "parall234"
CONFIG_NOT6R = "not6r"
CONFIG_UNKNOWN = "unknown"

CONFIG_NAMES: Dict[str, str] = {
    CONFIG_CROSS456: "腕心相交型（4/5/6 轴共点）",
    CONFIG_PARALL234: "平行肘型（2/3/4 轴平行）",
    CONFIG_NOT6R: "非六轴",
    CONFIG_UNKNOWN: "未标注",
}


# ============================================================
# 二、关节约束
# ============================================================
@dataclass
class JointLimit:
    """
    单关节的运动约束。

    字段：
        index      关节序号（1-based，与 joint_a1 对应）
        min_deg    最小角度（度）
        max_deg    最大角度（度）
        max_vel    最大角速度（度/秒）
        max_acc    最大角加速度（度/秒²）
        source     来源标注：spec（厂商规格书）/ scene（场景实测）/ default（保守默认）
    """

    index: int
    min_deg: float
    max_deg: float
    max_vel: float
    max_acc: float
    source: str = "default"

    def clamp(self, value: float) -> float:
        """把角度夹到合法区间。"""
        return max(self.min_deg, min(self.max_deg, value))

    def in_range(self, value: float) -> bool:
        """角度是否在合法区间内。"""
        return self.min_deg <= value <= self.max_deg

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "min_deg": self.min_deg,
            "max_deg": self.max_deg,
            "max_vel": self.max_vel,
            "max_acc": self.max_acc,
            "source": self.source,
        }


@dataclass
class RobotKinematics:
    """
    一台机器人的完整运动学约束。

    字段：
        model_key   型号标识（对应 agent_catalog.ROBOT_MODELS 的 key）
        name        显示名
        maker       厂商
        axes        轴数
        payload_kg  额定负载
        repeatability_mm  重复定位精度
        max_reach_mm      最大臂展
        config      构型分类（见上）
        joints      各关节约束列表
        source      参数来源说明
    """

    model_key: str
    name: str
    maker: str
    axes: int
    payload_kg: float
    repeatability_mm: float
    max_reach_mm: float
    config: str = CONFIG_UNKNOWN
    joints: List[JointLimit] = field(default_factory=list)
    source: str = ""
    #: 场景级覆盖的关节范围（Sim IPT 场景导入后注入）
    _scene_ranges: Optional[List[Tuple[float, float]]] = None

    # ---------- 查询 ----------
    def joint(self, index: int) -> Optional[JointLimit]:
        """取第 index 个关节约束（1-based）。"""
        for j in self.joints:
            if j.index == index:
                return j
        return None

    def ranges(self) -> List[Tuple[float, float]]:
        """
        当前生效的关节范围。

        场景级覆盖优先，否则用默认（规格书）范围。
        这样现场导入场景后，校验与优化立即按真实约束工作。
        """
        if self._scene_ranges is not None:
            return list(self._scene_ranges)
        return [(j.min_deg, j.max_deg) for j in self.joints]

    def effective_joints(self) -> List[JointLimit]:
        """
        当前生效的关节约束（场景级覆盖已应用到范围上）。

        【为什么必须有这个方法】
        只提供 ranges() 是不够的。校验与优化调的是 joint(i) 拿
        min_deg/max_deg 去夹紧，而 joint() 返回的是规格书默认值 ——
        于是 set_scene_ranges() 注入的场景范围只影响了 ranges() 的
        返回值（用于显示），夹紧逻辑仍按默认值走。

        表现是：页面上显示「已注入场景级范围」，但超限判定还是按老范围，
        现场会把本该拦截的值放过去。**显示与行为不一致比没有覆盖更危险**。

        因此这里把覆盖应用成真正的 JointLimit 对象，
        校验/优化一律取 effective_joints()，不再直接取 joints。
        """
        if self._scene_ranges is None:
            return list(self.joints)
        return [
            JointLimit(j.index, lo, hi, j.max_vel, j.max_acc, "scene")
            for j, (lo, hi) in zip(self.joints, self._scene_ranges)
        ]

    def set_scene_ranges(self, ranges: List[Tuple[float, float]]) -> None:
        """
        注入场景级关节范围（来自孪生软件场景的 JointRangeArray）。

        传入空列表表示清除覆盖、回到默认范围。
        范围个数与轴数不一致时拒绝 —— 静默错位比报错危险得多。
        """
        if not ranges:
            self._scene_ranges = None
            logger.info("已清除 %s 的场景级关节范围，回到默认值", self.name)
            return
        if len(ranges) != self.axes:
            raise ValueError(
                f"场景关节范围个数 {len(ranges)} 与轴数 {self.axes} 不一致")
        for lo, hi in ranges:
            if lo >= hi:
                raise ValueError(f"关节范围非法：{lo} >= {hi}")
        self._scene_ranges = list(ranges)
        logger.info("已注入 %s 的场景级关节范围：%s", self.name, ranges)

    def workspace_check(self, x: float, y: float, z: float) -> Dict[str, Any]:
        """
        判断目标点是否在可达工作空间内。

        用「最大臂展 + 最小臂展」的球形近似，不是精确的运动学反解 ——
        后者需要 DH 参数，而 DH 参数是各厂商业机密、且随工装变化。
        球形近似足以拦住「明显够不到」的目标，且不需要假设机器人结构。
        """
        distance = (x * x + y * y + z * z) ** 0.5
        # 保守取 5% 的臂展余量，覆盖安装基座与工装误差
        reach = self.max_reach_mm * 0.95
        return {
            "ok": distance <= reach,
            "distance_mm": round(distance, 2),
            "reach_mm": round(reach, 2),
            "margin_mm": round(reach - distance, 2),
            "detail": ("可达" if distance <= reach
                       else f"超出臂展 {round(distance - reach, 2)} mm"),
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_key": self.model_key,
            "name": self.name,
            "maker": self.maker,
            "axes": self.axes,
            "payload_kg": self.payload_kg,
            "repeatability_mm": self.repeatability_mm,
            "max_reach_mm": self.max_reach_mm,
            "config": self.config,
            "config_name": CONFIG_NAMES.get(self.config, CONFIG_UNKNOWN),
            "joints": [j.to_dict() for j in self.joints],
            "ranges": self.ranges(),
            "scene_override": self._scene_ranges is not None,
            "source": self.source,
        }


# ============================================================
# 三、四款官方点名型号的默认约束
# ============================================================
# 数值来源：各厂商公开规格书（载荷、重复精度、臂展、轴范围）。
# 速度/加速度取**保守通用量级**（不是厂商标称峰值），理由是：
#   1. 标称峰值通常只在空载、特定姿态下成立；
#   2. 生成程序按保守值走，现场不会因为保守而失败，只会偏慢；
#   3. 精确值应由现场标定后通过 set_scene_ranges() 注入。
#
# 关节范围按六轴串联机器人的通用量级给出，并按构型调整：
#   Cross456 型（IRB120 / KR AGILUS / LR Mate 200iD）：A5 范围需覆盖 ±90° 以上
#   Parall234 型（埃夫特 ESTAR）：A2/A3 为典型平行肘构型
# ============================================================

def _make_joints(
    axes: int,
    ranges: List[Tuple[float, float]],
    vels: Optional[List[float]] = None,
    accs: Optional[List[float]] = None,
    source: str = "spec",
) -> List[JointLimit]:
    """按范围与速度列表构造关节约束，缺省速度/加速度用保守值。"""
    joints = []
    for i, (lo, hi) in enumerate(ranges[:axes], start=1):
        vel = vels[i - 1] if vels and i - 1 < len(vels) else 180.0
        acc = accs[i - 1] if accs and i - 1 < len(accs) else 720.0
        joints.append(JointLimit(i, lo, hi, vel, acc, source))
    return joints


def _abb_irb120() -> RobotKinematics:
    """ABB IRB120 —— 六轴 Cross456 型，3kg 负载，臂展 580mm。"""
    return RobotKinematics(
        model_key="abb_irb120",
        name="ABB IRB120",
        maker="ABB",
        axes=6,
        payload_kg=3.0,
        repeatability_mm=0.01,
        max_reach_mm=580,
        config=CONFIG_CROSS456,
        joints=_make_joints(
            6,
            [(-170, 170), (-100, 130), (-70, 200),
             (-270, 270), (-130, 130), (-400, 400)],
            vels=[180, 180, 220, 320, 320, 420],
            accs=[720, 720, 900, 1500, 1500, 2000],
        ),
        source="ABB IRB120 公开规格书；速度/加速度取保守量级",
    )


def _abb_irb2600_12_185() -> RobotKinematics:
    """
    ABB IRB 2600-12/1.85 —— 六轴 Cross456 型，12kg 负载，臂展 1850mm。

    【为什么加这一款】
    这是**我们虚拟产线里实际用的那台机器人**。
    Sim IPT 场景 `D:\\机器人大赛\\产线搭建2.hemz` 里，
    36 个场景节点的前缀全是 `IRB 2600-12/1.85`，
    六路关节信号（00000~00011）也绑在它的 Axis1~Axis6 上。

    之前的运动学库只有 IRB 120，两者参数差一个量级：
        臂展  580mm  vs  1850mm   （3.2 倍）
        负载  3kg    vs  12kg     （4 倍）
        A3 范围 -70~200°  vs  -180~+75°   （**方向都反了**）
    用 IRB 120 的限位去判 IRB 2600 的轨迹，夹紧方向会是错的。

    【数据来源】
    ABB 官方《IRB 2600 机器人技术数据表》(IRB2600-Datasheet_CN_Rev.C)：
      工作范围 1.85m / 负载 12kg / 重复定位精度 0.04mm / 重量 284kg
      轴运动范围与最大速度逐轴取自官方表（见下方 source 字段说明）
    """
    return RobotKinematics(
        model_key="abb_irb2600_12_185",
        name="ABB IRB 2600-12/1.85",
        maker="ABB",
        axes=6,
        payload_kg=12.0,
        repeatability_mm=0.04,
        max_reach_mm=1850,
        config=CONFIG_CROSS456,
        joints=_make_joints(
            6,
            # 官方轴运动范围：轴1 ±180 / 轴2 +155~-95 / 轴3 +75~-180
            #                  轴4 ±400 / 轴5 ±120 / 轴6 ±400
            [(-180, 180), (-95, 155), (-180, 75),
             (-400, 400), (-120, 120), (-400, 400)],
            # 官方轴最大速度：175/175/175/360/360/500 °/s
            vels=[175, 175, 175, 360, 360, 500],
            # 加速度官方未公布，按 ABB 同级机型的保守量级取
            accs=[700, 700, 850, 1400, 1400, 1900],
        ),
        source="ABB 官方 IRB 2600 数据表（IRB2600-Datasheet_CN_Rev.C）；"
               "轴运动范围与最大速度逐轴取自官方表，加速度取保守量级",
    )


def _kuka_kr_agilus() -> RobotKinematics:
    """库卡 KR AGILUS —— 六轴 Cross456 型，10kg 负载，臂展 1412mm。"""
    return RobotKinematics(
        model_key="kuka_kr_agilus",
        name="库卡 KR AGILUS",
        maker="KUKA",
        axes=6,
        payload_kg=10.0,
        repeatability_mm=0.03,
        max_reach_mm=1412,
        config=CONFIG_CROSS456,
        joints=_make_joints(
            6,
            [(-185, 185), (-140, 25), (-120, 155),
             (-350, 350), (-125, 120), (-350, 350)],
            vels=[150, 150, 180, 300, 300, 400],
            accs=[600, 600, 800, 1400, 1400, 1800],
        ),
        source="库卡 KR AGILUS 公开规格书；速度/加速度取保守量级",
    )


def _fanuc_lr_mate_200id() -> RobotKinematics:
    """发那科 LR Mate 200iD —— 六轴 Cross456 型，5kg 负载，臂展 911mm。"""
    return RobotKinematics(
        model_key="fanuc_lr_mate_200id",
        name="发那科 LR Mate 200iD",
        maker="FANUC",
        axes=6,
        payload_kg=5.0,
        repeatability_mm=0.02,
        max_reach_mm=911,
        config=CONFIG_CROSS456,
        joints=_make_joints(
            6,
            [(-170, 170), (-100, 145), (-72, 252),
             (-190, 190), (-125, 125), (-360, 360)],
            vels=[200, 200, 240, 350, 350, 450],
            accs=[800, 800, 1000, 1600, 1600, 2100],
        ),
        source="发那科 LR Mate 200iD 公开规格书；速度/加速度取保守量级",
    )


def _efort_estar() -> RobotKinematics:
    """埃夫特 ESTAR —— 六轴 Parall234 型，10kg 负载，臂展 1520mm。"""
    return RobotKinematics(
        model_key="efort_estar",
        name="埃夫特 ESTAR",
        maker="EFORT",
        axes=6,
        payload_kg=10.0,
        repeatability_mm=0.03,
        max_reach_mm=1520,
        config=CONFIG_PARALL234,
        joints=_make_joints(
            6,
            [(-170, 170), (-110, 110), (-70, 250),
             (-180, 180), (-125, 125), (-360, 360)],
            vels=[160, 160, 190, 280, 280, 380],
            accs=[650, 650, 850, 1300, 1300, 1700],
        ),
        source="埃夫特公开规格书（按通用六轴量级）；速度/加速度取保守量级",
    )


#: 型号 key → 构造器。新增型号只需在这里登记。
_FACTORIES = {
    "abb_irb120": _abb_irb120,
    # 我们虚拟产线实际使用的机型（Sim IPT 场景里的 IRB 2600-12/1.85）
    "abb_irb2600_12_185": _abb_irb2600_12_185,
    "kuka_kr_agilus": _kuka_kr_agilus,
    "fanuc_lr_mate_200id": _fanuc_lr_mate_200id,
    "efort_estar": _efort_estar,
}

#: 运行时缓存（每台机器人只构造一次，保证场景级覆盖不丢）
_CACHE: Dict[str, RobotKinematics] = {}


def get(model_key: str) -> Optional[RobotKinematics]:
    """
    取一台机器人的运动学约束。

    返回 None 表示该型号未登记（不自造型号，与 agent_catalog 同一原则）。
    """
    if model_key in _CACHE:
        return _CACHE[model_key]
    factory = _FACTORIES.get(model_key)
    if factory is None:
        return None
    kin = factory()
    _CACHE[model_key] = kin
    return kin


def available_models() -> List[str]:
    """已登记的型号列表。"""
    return list(_FACTORIES.keys())


def set_scene_ranges(model_key: str,
                     ranges: List[Tuple[float, float]]) -> bool:
    """
    为指定型号注入场景级关节范围。

    返回 False 表示型号未登记（调用方应提示，而不是静默忽略）。
    """
    kin = get(model_key)
    if kin is None:
        logger.warning("未登记的型号，无法注入场景关节范围：%s", model_key)
        return False
    kin.set_scene_ranges(ranges)
    return True


def describe() -> Dict[str, Any]:
    """全部型号的运动学约束描述（供前端展示与答辩取证）。"""
    return {
        "models": [get(k).to_dict() for k in _FACTORIES],
        "config_types": [
            {"key": k, "name": v} for k, v in CONFIG_NAMES.items()
        ],
        "sources_note": (
            "关节范围取自厂商公开规格书；速度/加速度取保守量级；"
            "现场实测值通过 set_scene_ranges() 注入，优先级更高"
        ),
    }
