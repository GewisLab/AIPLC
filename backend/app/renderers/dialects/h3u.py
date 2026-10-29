"""
品牌方言层：FX5U（三菱）与 H3U（汇川）并列定义。

【设计原则】
H3U 与 FX5 系列指令集高度兼容，因此**不复制新模板**，而是：
- 指令表主体（六要素）完全一致，由 renderers/templates/fx5u_il.j2 统一渲染；
- 两种品牌的差异只体现在两层：
    1) 头部注释块（品牌 / 型号 / 编程环境） —— 由 dialect.brand/model/env 注入；
    2) 软元件校验范围（X/Y 八进制、M/S/T/D 上限、特殊继电器） —— 由 dialect 校验。

【指令白名单】
BASE_INSTRS 为两品牌共用的核心指令（六要素主体只用这些）。
H3U 在白名单中**额外**加入 ILD/ILDI/IMPS/IMRD/IMPP/BOUT 等汇川特有指令，
但这些指令不进入六要素主体，以保证跨品牌程序主体逐行一致。
"""

from __future__ import annotations

from dataclasses import dataclass, field


# ============================================================
# 一、共用核心指令（六要素主体只用这些）
# ============================================================
BASE_INSTRS = frozenset({
    "LD", "LDI", "LDP", "LDF",
    "AND", "ANI", "OR", "ORI",
    "OUT", "SET", "RST", "PLS", "PLF",
    "MOV", "ZRST", "END",
})

# 汇川 H3U 特有指令（加入白名单，但不用于六要素主体）
H3U_EXTRA_INSTRS = frozenset({
    "ILD", "ILDI", "IMPS", "IMRD", "IMPP", "BOUT",
})


# ============================================================
# 二、方言定义
# ============================================================
@dataclass
class Dialect:
    """
    一个 PLC 品牌的方言描述。渲染器与校验器都从这里取差异项，
    模板本身不含任何品牌分支。
    """
    key: str                     # brand 标识，如 "mitsubishi_fx5u" / "inovance_h3u"
    brand: str                   # 头部注释：品牌
    model: str                   # 头部注释：型号
    env: str                     # 头部注释：编程环境
    instructions: frozenset      # 指令白名单
    # 软元件范围（用于校验，地址必须在范围内）
    x_y_octal_max: int          # X/Y 八进制最大值（0o377 = 255 点）
    m_max: int                   # M 通用继电器上限（特殊继电器单独放行）
    s_max: int                   # S 步进继电器上限
    t_max: int                   # T 定时器上限（T0~T199 为 100ms 基准，视品牌而定）
    d_max: int                   # D 数据寄存器上限
    special_m: tuple            # 特殊继电器（如 M8002/M8000/M8013），直接沿用、跳过范围检查
    modbus_config: str           # 对应的 config/modbus_map_<suffix>.json 文件名后缀
    # 100ms 基准定时器的编号上限（用于注释/语义，可选）
    t_100ms_max: int = 199


class FX5UDialect(Dialect):
    """三菱 FX5U（GX Works3）。"""

    def __init__(self):
        super().__init__(
            key="mitsubishi_fx5u",
            brand="三菱 Mitsubishi",
            model="FX5U",
            env="GX Works3",
            instructions=BASE_INSTRS,
            x_y_octal_max=0o377,   # X/Y 八进制 0~377（0~255 点）
            m_max=7679,             # M0~M7679 通用
            s_max=4095,             # S0~S4095
            t_max=511,              # T0~T511
            d_max=7999,             # D0~D7999
            special_m=("M8000", "M8002", "M8013"),
            modbus_config="fx5u",
            t_100ms_max=199,
        )


class H3UDialect(Dialect):
    """汇川 H3U（AutoShop）。指令集与 FX5 高度兼容，软元件范围略大。"""

    def __init__(self):
        super().__init__(
            key="inovance_h3u",
            brand="汇川 Inovance",
            model="H3U",
            env="AutoShop",
            instructions=BASE_INSTRS | H3U_EXTRA_INSTRS,
            x_y_octal_max=0o377,   # X/Y 八进制 0~377（0~255 点）
            m_max=7999,             # M0~M7999 通用（比 FX5U 大）
            s_max=4095,             # S0~S4095
            t_max=595,              # T0~T595（T0~T199 为 100ms 基准）
            d_max=7999,             # D0~D7999
            special_m=("M8000", "M8002", "M8013"),
            modbus_config="h3u",
            t_100ms_max=199,
        )


# brand 标识 → 方言实例
DIALECTS = {
    "mitsubishi_fx5u": FX5UDialect,
    "inovance_h3u": H3UDialect,
}


def get_dialect(brand: str = "mitsubishi_fx5u") -> Dialect:
    """
    按 brand 标识取方言实例。未知 brand 回退到 FX5U（保持历史兼容）。
    """
    cls = DIALECTS.get(brand, FX5UDialect)
    return cls()
