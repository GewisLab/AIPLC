"""
PLC 侧工艺配方（Recipe）—— 让「换工艺」时 PLC 程序也真的变

【要解决什么问题】
用户反馈：「更换一个命令后，生成的 plc 和机器人程序只有前面的几行代码变化」。
机器人侧已由 action_plan 修好（6 种工艺各走各的步骤序列）。
但 PLC 侧依然是**一套固定握手梯图**：
    启动按钮 → 启保停 → 工件到位上升沿 → 写速度/负载 → 置位启动请求
    → 等完成反馈 + 超时报警 → 复位
这套逻辑跟「做什么工艺」无关，所以涂胶、焊接、换刀、移动生成出来逐字相同。

【为什么不能简单给 PLC 也塞一份工艺动作序列】
PLC 不执行工艺动作 —— **动作是机器人做的**。让 PLC 生成一套假的
"虚拟轴运动"既不符合工程实际，也编译不过真实设备。
真正的工业做法是：**PLC 作为主站，向机器人下发「工艺配方」**：
    1) 写工艺号（D202 = 1..7）
    2) 写工艺参数（D203..D206），含义随工艺变化：
         涂胶   → 胶量 / 胶宽 / 离工件高度 / 轨迹类型
         焊接   → 焊接电流 / 焊接时间 / 焊接速度
         换刀   → 目标工具号 / 换刀速度 / 抬升高度
         移动   → 目标 X / Y / Z
         取放   → 夹持力 / 抬升高度
    3) 置位启动请求，等完成反馈
这样 PLC 程序在「参数地址分配、写入内容、报警联锁条件」上都随工艺不同，
且完全符合真实产线的主从架构。

【一处实现现状，别被行 1) 误导（2026-10-29 实测）】
PLC 侧确实写出了工艺号（MOV K4 D202）。但**机器人侧的程序目前不读这个号**：
四款机器人模板（abb_rapid/kuka_krl/fanuc_tp/efort.j2）里没有 GI 读取、
没有 SELECT/CASE 分支。实际做法是「换工艺就重新生成整份该工艺专属的机器人程序」，
而非「一份通用程序在运行时按工艺号选分支」。
要补后者，需在四份模板里各加「读 GI → 分支」，属可选增强，赛题不要求。

【本模块职责】
给定 action + 参数，算出**该工艺要下发哪些寄存器、写什么值、
需要哪些额外安全联锁**。模板只负责把结果排成各品牌的指令写法。
"""

from __future__ import annotations

from dataclasses import dataclass, field


# ============================================================
# 一、工艺号（PLC 与机器人靠它语义对齐；机器人侧暂未实现读取，见文件头说明）
# ============================================================
# 编号必须与机器人侧 action 一一对应，绝不允许两边各编一套。
ACTION_CODE = {
    "pick_place":  1,
    "pick":        2,
    "place":       3,
    "glue":        4,
    "tool_change": 5,
    "weld":        6,
    "move":        7,
}

# 工艺中文名（写进 PLC 注释，便于现场对照）
ACTION_CN = {
    "pick_place":  "取放/搬运",
    "pick":        "取件",
    "place":       "放件",
    "glue":        "涂胶",
    "tool_change": "机械手更换",
    "weld":        "焊接",
    "move":        "移动",
}


@dataclass
class RecipeWord:
    """一个配方寄存器。"""

    offset: int          # 相对基址 D203 的偏移（0 起）
    name: str            # 参数名，写进注释
    label: str           # 中文说明
    value: float         # 写入值
    unit: str = ""       # 单位
    scale: float = 1.0   # 缩放（如胶量 0.5mL → 存 500，避免 PLC 只有整数）


@dataclass
class Recipe:
    """某工艺对应的完整配方。"""

    action: str
    code: int                              # 工艺号
    name: str                              # 中文名
    words: list[RecipeWord] = field(default_factory=list)
    # 该工艺特有的安全联锁：(符号名, 中文说明)
    # ⚠️ 只给**符号名**，不给具体地址 —— 各品牌渲染器自己映射到本品牌地址，
    # 否则会出现 FX5U 用了 X008（八进制非法）这类只有单一品牌才踩的坑。
    interlocks: list[tuple[str, str]] = field(default_factory=list)

    @property
    def word_count(self) -> int:
        return len(self.words)


# ============================================================
# 二、各工艺的配方定义
# ============================================================
def _w(offset: int, name: str, label: str, value, unit: str = "",
       scale: float = 1.0) -> RecipeWord:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = 0.0
    return RecipeWord(offset, name, label, v, unit, scale)

    # 注：`value` 为原始工程量，渲染时按 scale 换算成 PLC 整数。


def build_recipe(action: str, params: dict | None = None,
                 lift_mm: float = 15.0, tool_id: int = 2,
                 speed: float = 50.0, payload_g: float = 0.0,
                 shape: str = "line") -> Recipe:
    """
    按工艺生成 PLC 侧配方（含工艺号、参数寄存器、专属联锁）。

    params: 上游解析出的参数（可能缺项，缺失用工艺默认值）。
    """
    p = dict(params or {})
    act = action if action in ACTION_CODE else "pick_place"

    def g(key, default):
        v = p.get(key, default)
        try:
            return float(v)
        except (TypeError, ValueError):
            return float(default)

    words: list[RecipeWord] = []
    interlocks: list[tuple[str, str]] = []

    # ---------------- 取放 / 搬运 ----------------
    if act == "pick_place":
        words = [
            _w(0, "grip_f", "夹持力", g("grip_f", 30), "N"),
            _w(1, "lift", "抬升高度", lift_mm, "mm"),
        ]
        interlocks = [
            ("part_at_pick", "取料位工件到位"),
            ("place_free", "放料位空闲"),
        ]

    # ---------------- 取件 ----------------
    elif act == "pick":
        words = [
            _w(0, "grip_f", "夹持力", g("grip_f", 30), "N"),
            _w(1, "lift", "抬升高度", lift_mm, "mm"),
        ]
        interlocks = [("part_at_pick", "取料位工件到位")]

    # ---------------- 放件 ----------------
    elif act == "place":
        words = [
            _w(0, "lift", "下降深度", lift_mm, "mm"),
        ]
        interlocks = [("place_free", "放料位空闲")]

    # ---------------- 涂胶 ----------------
    elif act == "glue":
        # 胶量 0.5mL 若按整数存会变 0，故放大 1000 倍存 mg 级
        words = [
            _w(0, "amount", "胶量", g("amount", 0.5), "mL", scale=1000),
            _w(1, "width", "胶宽", g("width", 3), "mm", scale=10),
            _w(2, "height", "离工件高度", lift_mm, "mm"),
            _w(3, "shape", "轨迹类型(0直线/1圆弧)",
              1 if str(shape).lower() == "circle" else 0, ""),
        ]
        interlocks = [
            ("part_present", "工件到位"),
            ("glue_level_ok", "胶桶液位正常"),
        ]

    # ---------------- 机械手更换 ----------------
    elif act == "tool_change":
        words = [
            _w(0, "tool_id", "目标工具号", tool_id, "号"),
            _w(1, "height", "抬升高度", lift_mm, "mm"),
        ]
        interlocks = [
            ("tool_seated", "换刀位工具在位"),
            ("spindle_stopped", "主轴已停止"),
        ]

    # ---------------- 焊接 ----------------
    elif act == "weld":
        words = [
            _w(0, "current", "焊接电流", g("current", 100), "A"),
            _w(1, "time", "焊接时间", g("time", 0.5), "s", scale=100),
            _w(2, "speed", "焊接速度", speed, "mm/s"),
        ]
        # ⚠️ X/Y 是**八进制**地址，X008/X009 不合法（八进制无 8、9）。
        # 现场尚未占用 X010（完成反馈）之后的点，用 X011 而非 X008。
        interlocks = [
            ("part_present", "工件到位"),
            ("gas_pressure_ok", "保护气压力正常"),
        ]

    # ---------------- 移动 ----------------
    else:  # move
        words = [
            _w(0, "x", "目标 X", g("x", 300), "mm"),
            _w(1, "y", "目标 Y", g("y", 0), "mm"),
            _w(2, "z", "目标 Z", g("z", 100), "mm"),
        ]
        interlocks = []

    return Recipe(act, ACTION_CODE[act], ACTION_CN[act],
                  words, interlocks)


def recipe_summary(action: str) -> str:
    """一行摘要，用于程序头注释。"""
    r = build_recipe(action)
    parts = ["%s=%g%s" % (w.name, w.value, w.unit) for w in r.words]
    return "工艺号 %d(%s) 参数: %s" % (r.code, r.name, ", ".join(parts))


# ============================================================
# 三、符号名 → 各品牌物理地址
# ============================================================
# ⚠️ FX5U/H3U 的 X 输入是**八进制**地址（X000..X007, X010..X017），
# 出现 X008/X009 会被 GX Works3 直接判为非法地址。
# 因此这里只从 X010 之后继续分配，绝不写 X008/X009。
_FX5U_INTERLOCK = {
    "part_at_pick":    "X003",   # 取料位工件到位（沿用原有）
    "part_present":    "X003",   # 工件到位（沿用原有）
    "place_free":      "X004",   # 放料位空闲
    "glue_level_ok":   "X005",   # 胶桶液位
    "tool_seated":     "X006",   # 换刀位工具在位
    "spindle_stopped": "X007",   # 主轴停止
    "gas_pressure_ok": "X011",   # 保护气压力（跳过八进制非法的 X008/X009）
}

# 西门子 S7：%I0.0 起连续分配，无八进制限制
# ⚠️ 不能与 FC 已有的 StartPB/StopPB/SafetyDoor/PartPresent/RobotDone
#    这五个 %I0.0~%I0.4 撞地址，否则同一物理点被声明两次，TIA 编译报冲突。
_S7_INTERLOCK = {
    # part_present 表示「工件到位」，与 FC 的 PartPresent 是同一点，直接复用
    "part_present":    "%I0.3",
    "part_at_pick":    "%I0.3",
    "place_free":      "%I0.5",
    "glue_level_ok":   "%I0.6",
    "tool_seated":     "%I0.7",
    "spindle_stopped": "%I1.0",
    "gas_pressure_ok": "%I1.1",
}


def _dedupe_by_addr(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """同一物理地址只保留一次（避免 TIA 里重复声明同一 %I 点）。"""
    seen, out = set(), []
    for addr, note in items:
        if addr in seen:
            continue
        seen.add(addr)
        out.append((addr, note))
    return out


def interlock_addr(symbol: str, brand: str) -> str:
    """
    把联锁符号名翻译成指定品牌的物理地址。

    brand: "fx5u" / "h3u" / "s7"
    未知符号原样返回，便于上游发现漏配。
    """
    if brand in ("fx5u", "h3u"):
        return _FX5U_INTERLOCK.get(symbol, symbol)
    if brand == "s7":
        return _S7_INTERLOCK.get(symbol, symbol)
    return symbol


def interlocks_for(action: str, brand: str) -> list[tuple[str, str]]:
    """返回 [(物理地址, 中文说明)]，供模板直接渲染成 AND/IF 条件。"""
    r = build_recipe(action)
    items = [(interlock_addr(sym, brand), note) for sym, note in r.interlocks]
    # 同一物理点只声明一次（FX 侧多工艺共用 X003；S7 侧复用 %I0.3）
    return _dedupe_by_addr(items)


# 已在 FC 接口里固定声明的物理点（S7），配方不应再重复占用
S7_RESERVED = {"%I0.0", "%I0.1", "%I0.2", "%I0.3", "%I0.4"}

# 固定点 → FC 里已有的接口变量名（复用它，不再另声明）
_S7_RESERVED_VAR = {
    "%I0.0": ("StartPB", "启动按钮"),
    "%I0.1": ("StopPB", "停止按钮"),
    "%I0.2": ("SafetyDoorClosed", "安全门"),
    "%I0.3": ("PartPresent", "工件到位"),
    "%I0.4": ("RobotDone", "机器人完成反馈"),
}


def s7_extra_interlocks(action: str) -> list[tuple[str, str]]:
    """
    S7 侧真正需要**新增声明**的联锁（剔除已固定的 5 个输入点）。

    涂胶的「工件到位」= PartPresent（%I0.3），已经在 FC 里，不该再声明一次。
    """
    return [(a, n) for a, n in interlocks_for(action, "s7")
            if a not in S7_RESERVED]


def s7_cond_list(action: str) -> list[dict]:
    """
    生成 SCL 的联锁条件列表，供模板直接拼进 IF 表达式。

    返回 [{"var": "#PartPresent" 或 "#Interlock1", "note": 中文}]。
    —— 已固定点复用 FC 现有变量；新增点按新增顺序编号 Interlock1..N，
       编号与 `s7_extra_interlocks()` 的列表顺序严格一致。
    """
    out, new_idx = [], 0
    for addr, note in interlocks_for(action, "s7"):
        if addr in _S7_RESERVED_VAR:
            var, base = _S7_RESERVED_VAR[addr]
            out.append({"var": "#" + var, "note": note,
                        "reserved": True, "addr": addr})
        else:
            new_idx += 1
            out.append({"var": "#Interlock%d" % new_idx, "note": note,
                        "reserved": False, "addr": addr})
    return out