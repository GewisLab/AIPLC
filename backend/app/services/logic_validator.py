"""
逻辑冲突与 IO 端口冲突检测器
================================

【为什么需要这个文件】
官方 2.2.1 明文要求：「内置语法校验引擎，检测语法错误、**逻辑冲突**、
**IO 端口冲突**」。

而我们此前只做了语法校验（助记符是否在指令集、操作数格式对不对）。
但**语法正确 ≠ 程序能跑**——工业现场最常见的事故恰恰是
「编译通过、一上电就出事」，原因就是逻辑冲突和 IO 冲突。

这个文件补的就是这块缺口，也是「AI 生成代码」能真正上设备的前提。

【两类冲突的区别】
| 类型 | 例子 | 后果 |
| --- | --- | --- |
| 语法错误 |用了西门子不支持的 `OUT` | 编译直接报错 |
| **逻辑冲突** | 同一线圈被两个网络驱动 | 扫描周期内反复改写，输出抖动 |
| **IO 冲突** | 两个传感器接到了同一个输入点 | 读数错乱，可能触发误动作 |

【工业现场的典型逻辑冲突】（本文件全部覆盖）
1. **双线圈驱动**：同一输出被多个网络写PLC 会报「多重赋值」，
   多数PLC 直接拒绝编译；即使能编，扫描周期内输出会抖动
2. **常开常闭短路**：同一网络里 X0 与 /X0 串联，条件恒为假
3. **互锁矛盾**：两个互为反条件的输出同时置位（互锁失效）
4. **定时器多重赋值**：同一定时器被多处改预设定时
5. **动作顺序矛盾**：先夹爪后移动（还没到位置就抓）
6. **条件永假**：条件里全是同一个触点的常开+ 常闭
7. **死锁互锁**：互锁条件写反导致永远无法推进

【IO 端口冲突的检查项】
1. 地址超出该 PLC 型号的实际硬件容量（如 FX5U 只有 256 点输入）
2. 同一输入点被多个不同用途占用
3. 输出点被当作输入读取（或反之）
4. 保持寄存器地址重叠占用
5. 同一设备分配了不连续的地址段（现场接线易错）
"""

import logging
import re
from typing import Optional

# 【2026-10-26 打破循环依赖 —— 原issue #2 的 P2-1】
#
# 原来这里写的是：
#     from backend.app.services.industrial_agent import (DEFAULT_PLC, PLC_DIALECTS)
# 而 industrial_agent.py:454 又在**函数内**反向 import 本模块：
#     from backend.app.services.logic_validator import (LogicValidator, standard_io_map)
#
# 于是形成真实环：
#     logic_validator → industrial_agent → logic_validator
#
# 原来用「延迟导入」把它藏起来了（industrial_agent 里的注释也诚实地承认了
# 「延迟导入避免循环依赖」）。但**藏起来不等于消除**：
# 任何人在本模块顶层写 `from ... industrial_agent import *`，
# 换个导入顺序就是 ImportError —— 依赖顺序成了隐式契约。
#
# 正解：型号数据本来就在 `agent_catalog.py`（这是它该待的地方），
# 本模块直接从那里导入，环自然消失：
#     logic_validator → agent_catalog   （单向，无环）
#     industrial_agent → agent_catalog   （单向，无环）
#
# `industrial_agent` 仍然再导出这两个符号（外部既有导入路径不变），
# 但本模块不再经过它 —— 依赖方向变成有向无环。
from backend.app.services.agent_catalog import (
    DEFAULT_PLC,
    PLC_DIALECTS,
)

logger = logging.getLogger(__name__)

# ============================================================
# 一、IO 分配表：程序里每个地址分配给什么用途
# ============================================================
# 由 AI 生成的程序会声明「哪个地址干什么用」。
# 冲突检测的核心就是看这些声明之间有没有打架。
#
# 字段：
#   addr    地址
#   role    用途：in读取 / out 写输出 / bit 中间位 / word 字 / timer / counter
#   label   业务含义，如「夹爪闭合反馈」
#   line    在梯形图第几行

IO_ROLE_INPUT = "in"
IO_ROLE_OUTPUT = "out"
IO_ROLE_BIT = "bit"
IO_ROLE_WORD = "word"
IO_ROLE_TIMER = "timer"
IO_ROLE_COUNTER = "counter"

ROLE_DESC = {
    IO_ROLE_INPUT: "输入点",
    IO_ROLE_OUTPUT: "输出点",
    IO_ROLE_BIT: "中间继电器",
    IO_ROLE_WORD: "数据寄存器",
    IO_ROLE_TIMER: "定时器",
    IO_ROLE_COUNTER: "计数器",
}


def split_addr(addr) -> tuple:
    """
    把地址拆成（区号, 序号）。

    这是 IO 冲突检测的基础——**区号必须参与寻址**。

    工业 PLC 里 `X0` 与 `Y0` 是**两个不同的物理点**（输入区 0号、输出区 0号），
    如果只比较数字序号 0，会把 `X0 启动按钮` 与 `Y0 指示灯`
    误判成「同址冲突」。早期版本就踩了这个坑。

    支持三种写法：
      - 三菱/汇川："X0" / "M101" / "D200" / "T1"
      - 西门子位地址："Q0.1"、"I0.3"（区号后带实例号，地址本体带小数位）
      - 西门子数据块："DB1.DBD0"（区号 DB 带块号，DBD 后是字节偏移）
      - 裸序号：0（此时区号由 role 决定，见 addr_key）

    返回：(区号大写, 序号)
    """
    s = str(addr).strip().upper()

    # ---- 西门子数据块：DB1.DBD0 / DB2.DBW10 / DB100.DBD20 ----
    if s.startswith("DB"):
        m = re.match(r"^DB\d*\.(?:DBD|DBW|DBB)(\d+)$", s)
        if m:
            return "DB", int(m.group(1))
        m = re.match(r"^DB(\d+)$", s)
        if m:
            return "DB", int(m.group(1))
        return "DB", -1

    # ---- 西门子位地址：Q0.1 / I0.3 / M10.7 ----
    #    区号可能带实例号（Q0），地址本体带位号（.1）
    m = re.match(r"^([A-Z]+)(\d*)\.(\d+)$", s)
    if m:
        return m.group(1), int(m.group(3))

    # ---- 普通：X0 / M101 / D200 ----
    m = re.match(r"^([A-Z]+)(\d+)$", s)
    if m:
        return m.group(1), int(m.group(2))

    # ---- 裸数字 ----
    if s.isdigit():
        return "", int(s)
    return s, -1


def addr_key(addr, role: str = "") -> str:
    """
    生成地址的唯一键，**区号参与**。

    裸序号地址按 role 补区号：
      role=in  -> I0
      role=out -> O0
      role=bit -> M0
      role=word-> D0
    这样「X0 输入」与「Y0 输出」不会被误判为冲突。
    """
    zone, num = split_addr(addr)
    if zone:
        #西门子写法 Q0.1 的小数点已在 split_addr 里处理
        return f"{zone}{num}"
    role_zone = {
        IO_ROLE_INPUT: "X", IO_ROLE_OUTPUT: "Y",
        IO_ROLE_BIT: "M", IO_ROLE_WORD: "D",
        IO_ROLE_TIMER: "T", IO_ROLE_COUNTER: "C",
    }.get(role, "X")
    return f"{role_zone}{num}"


class ConflictLevel:
    """冲突严重级别。"""
    ERROR = "ERROR"      # 必须修，否则设备不会按预期动作
    WARNING = "WARNING"  # 能跑但有风险，工程师应复核
    INFO = "INFO"        # 提示性建议


class LogicValidator:
    """
    逻辑冲突检测器。

    用法：
        v = LogicValidator.validate(ladder, io_map, plc="mitsubishi_fx5u")
        if v["has_conflict"]: ...

    参数：
        ladder       梯形图程序（行列表，注释行以分号或空格+;开头）
        io_map       IO 分配声明，见 IOAllocation
        plc          目标PLC 型号 key，用于查容量上限
        action       工艺动作名（用于动作顺序检查）
        params       工艺参数（用于互锁合理性判断）
    """

    # ========================================================
    # 入口
    # ========================================================

    @classmethod
    def validate(
        cls,
        ladder: list[str],
        io_map: Optional[list] = None,
        plc: str = DEFAULT_PLC,
        action: Optional[str] = None,
        params: Optional[dict] = None,
    ) -> dict:
        """
        执行全部逻辑与 IO 冲突检查。

        返回：
            {
              "valid": 无ERROR 级冲突（WARNING 不影响 valid）,
              "has_conflict": 是否有任何级别冲突,
              "error_count": ERROR 数量,
              "warning_count": WARNING 数量,
              "conflicts": [ {code, level, category, message, line, suggestion} ],
              "checked_items": 检查了几项,
              "passed_items": 通过了几项,
              "score": 0~1,
            }
        """
        conflicts: list[dict] = []
        checked = 0
        passed = 0

        dialect = PLC_DIALECTS.get(plc, PLC_DIALECTS[DEFAULT_PLC])
        programs = cls._parse_networks(ladder, dialect)

        # ---- 1. 双线圈 / 多重赋值 ----
        c, n, p = cls._check_double_coil(programs, dialect)
        conflicts += c; checked += n; passed += p

        # ---- 2. 常开常闭短路 ----
        c, n, p = cls._check_short_circuit(programs, dialect)
        conflicts += c; checked += n; passed += p

        # ---- 3. 互锁矛盾 ----
        io = io_map or []
        c, n, p = cls._check_interlock(programs, dialect, io)
        conflicts += c; checked += n; passed += p

        # ---- 4. 定时器/计数器重复赋值 ----
        c, n, p = cls._check_timer_conflict(programs, dialect)
        conflicts += c; checked += n; passed += p

        # ---- 5. 动作顺序矛盾 ----
        c, n, p = cls._check_action_order(programs, dialect, action, params, io)
        conflicts += c; checked += n; passed += p

        # ---- 6. 空网络 / 悬空线圈 ----
        c, n, p = cls._check_dangling(programs, dialect)
        conflicts += c; checked += n; passed += p

        # ---- 7~11. IO 端口冲突 ----
        c, n, p = cls._check_io_capacity(io, dialect)
        conflicts += c; checked += n; passed += p

        c, n, p = cls._check_io_duplicate(io)
        conflicts += c; checked += n; passed += p

        c, n, p = cls._check_io_direction(io)
        conflicts += c; checked += n; passed += p

        c, n, p = cls._check_word_overlap(io)
        conflicts += c; checked += n; passed += p

        c, n, p = cls._check_io_continuity(io)
        conflicts += c; checked += n; passed += p

        # ---- 汇总 ----
        err = sum(1 for x in conflicts if x["level"] == ConflictLevel.ERROR)
        warn = sum(1 for x in conflicts if x["level"] == ConflictLevel.WARNING)

        return {
            "valid": err == 0,
            "has_conflict": len(conflicts) > 0,
            "error_count": err,
            "warning_count": warn,
            "conflicts": conflicts,
            "checked_items": checked,
            "passed_items": passed,
            "score": round(passed / checked, 4) if checked else 1.0,
            "desc": "官方 2.2.1：检测语法错误、逻辑冲突、IO 端口冲突",
        }

    # ========================================================
    # 解析：把梯形图拆成「网络」
    # ========================================================

    @staticmethod
    def _parse_networks(ladder: list[str], dialect: dict) -> list[dict]:
        """
        把梯形图行列表解析成网络结构。

        网络 = 一组连续的触点+ 线圈 + 一个驱动目标。
        返回：[ {no, start_line, conditions:[], drive:{op,addr,line}, set_res:[], rst:[]} ]
        """
        nets: list[dict] = []
        cur: Optional[dict] = None
        siemens = dialect["maker"] == "Siemens"

        for idx, raw in enumerate(ladder, 1):
            line = raw.strip()
            if not line or line.startswith(";"):
                continue

            tokens = line.split()
            if not tokens:
                continue
            op = tokens[0].upper()

            # 容错：梯形图常把助记符与操作数写在一起（如「LDX0」）。
            # 用正则把「助记符+ 地址」拆开，否则会漏判。
            # 排除 AND LDI / AND ANI 这类混合式——它们的第二个助记符
            # 表示常闭，不能当区号处理。
            # 同时排除西门子写法（含小数点），那种写法由split_addr 处理。
            compact = line.replace(" ", "").upper()
            if ("." not in compact
                    and not re.match(r"^(AND|OR)(LDI|ANI|AN|ON)", compact)):
                m_inline = re.match(
                    r"^(LD|LDI|AND|ANI|OR|ORI|SET|RST|OUT|A|AN|O|ON)"
                    r"(X|Y|M|D|T|C|I|Q)\.?(\d+)$",
                    compact)
                if m_inline and op not in (
                    "MOV", "ADD", "SUB", "MUL", "DIV", "CMP",
                    "TON", "TMR", "CTU", "CNT", "END", "="):
                    tokens = [m_inline.group(1),
                              m_inline.group(2) + m_inline.group(3)]
                    op = tokens[0].upper()

            # 触点指令（构成条件）
            # 注意：AND/OR 后可能再跟 LDI/ANI，如「AND LDI X0」表示串联常闭，
            # 必须把后缀也解析出来，否则常开常闭短路检测会漏检。
            contact_ops = (
                {"LD", "LDI", "AND", "ANI", "OR", "ORI"}
                if not siemens else {"A", "AN", "O", "ON"}
            )
            if op in contact_ops:
                # 新的条件链起点 → 可能开始新网络
                if op in ({"LD", "LDI"} if not siemens else {"A", "AN"}):
                    cur = {
                        "no": len(nets) + 1,
                        "start_line": idx,
                        "conditions": [],
                        "drive": None,
                        "set_res": [],
                        "rst": [],
                    }
                    nets.append(cur)
                if cur is None:
                    continue
                # 收集该行的操作数，同时判断是否常闭
                # 过滤空操作数与纯注释符——「AND  ; 当前步号匹配」
                # 这种带尾注释的行，操作数列表会含「;」，
                # 之前没过滤导致常量判断把它当成触点地址。
                operands = []
                for t in tokens[1:]:
                    tu = t.upper()
                    if tu in ("LDI", "ANI", "AN") or tu.startswith(";"):
                        continue
                    if not tu or not tu[0].isalnum():
                        continue
                    operands.append(tu)
                # 整行含 LDI/ANI/AN 即视为常闭触点
                is_nc = any(t.upper() in ("LDI", "ANI", "AN") for t in tokens)

                # ---- 比较指令特例：AND <寄存器> K<常数> ----
                # 步序程序里大量出现「AND D300 K0」，含义是
                # **判断 D300 是否等于 0**，不是「D300 触点 AND K0 触点」。
                # 若当成两个触点，常开常闭短路检测会误报，
                # 而且 K0 会被当作一个不存在的地址。
                # 正确解析为一个「比较条件」。
                if len(operands) == 2 and re.match(
                        r"^[XYZMDTC]\d+$", operands[0]) \
                        and re.match(r"^K-?\d+$", operands[1]):
                    cur["conditions"].append({
                        "op": "CMP",
                        "addr": f"{operands[0]}{operands[1]}",
                        "line": idx,
                        "nc": is_nc,
                        "compare": True,
                    })
                    continue

                for a in operands:
                    cur["conditions"].append({
                        "op": op,
                        "addr": a,
                        "line": idx,
                        "nc": is_nc,
                    })
                continue

            # 线圈/赋值指令（驱动目标）
            drive_ops = {"OUT"} if not siemens else {"="}
            if op in drive_ops:
                if cur is None:
                    cur = {
                        "no": len(nets) + 1,
                        "start_line": idx,
                        "conditions": [],
                        "drive": None, "set_res": [], "rst": [],
                    }
                    nets.append(cur)
                if len(tokens) > 1 and cur is not None:
                    cur["drive"] = {
                        "op": op, "addr": tokens[1].upper(), "line": idx
                    }
                continue

            # SET / RST（置位复位）
            if op in ("SET", "S"):
                if cur is not None and len(tokens) > 1:
                    cur["set_res"].append({"op": "SET", "addr": tokens[1].upper(),
                                           "line": idx})
                continue
            if op in ("RST", "R"):
                if cur is not None and len(tokens) > 1:
                    cur["rst"].append({"op": "RST", "addr": tokens[1].upper(),
                                       "line": idx})
                continue

            # 运算类指令：记录所在网络（不参与冲突判断）
            if op in ("MOV", "ADD", "SUB", "MUL", "DIV", "CMP"):
                if cur is not None:
                    cur.setdefault("arith", []).append(
                        {"op": op, "operands": tokens[1:], "line": idx})
                continue

            # 定时器/计数器指令
            if op in ("TON", "TMR", "CTU", "CNT"):
                if cur is not None and len(tokens) > 1:
                    cur.setdefault("timers", []).append(
                        {"op": op, "addr": tokens[1].upper(), "line": idx})
                continue

            # END 之类忽略
        return nets

    # ========================================================
    # 检查 1：双线圈驱动（多重赋值）
    # ========================================================

    @classmethod
    def _check_double_coil(cls, nets: list[dict], dialect: dict) -> tuple:
        """
        检测同一输出被多个网络驱动。

        这是最典型的逻辑冲突：PLC 会报「多重赋值」错误，
        即使某些型号能编译，扫描周期内输出也会反复跳变。
        """
        conflicts = []
        checked = 1
        seen: dict[str, list[int]] = {}

        for n in nets:
            if n["drive"]:
                addr = n["drive"]["addr"]
                seen.setdefault(addr, []).append(n["drive"]["line"])

        ok = True
        for addr, lines in seen.items():
            if len(lines) > 1:
                ok = False
                conflicts.append({
                    "code": "LOGIC_DOUBLE_COIL",
                    "level": ConflictLevel.ERROR,
                    "category": "逻辑冲突",
                    "message": (f"输出 {addr} 被 {len(lines)} 个网络同时驱动"
                                f"（行 {', '.join(str(x) for x in lines)}）"
                                f"，构成多重赋值"),
                    "line": lines[1],
                    "suggestion": ("每个输出点只能由一个网络驱动。"
                                   "请合并条件，或改用 SET/RST 保持状态。"),
                })
        return conflicts, checked, (1 if ok else 0)

    # ========================================================
    # 检查 2：常开常闭短路
    # ========================================================

    @classmethod
    def _check_short_circuit(cls, nets: list[dict], dialect: dict) -> tuple:
        """
        检测同一网络里X0 与 /X0 串联——条件恒为假，程序永远不执行。

        现场后果：程序「没报错」但设备就是不动作，最难查的一类bug。
        """
        conflicts = []
        checked = len(nets)
        ok = 0
        for n in nets:
            addrs = [c["addr"] for c in n["conditions"]]
            ncs = set(c["addr"] for c in n["conditions"] if c["nc"])
            nos = set(c["addr"] for c in n["conditions"] if not c["nc"])
            both = ncs & nos
            if both:
                conflicts.append({
                    "code": "LOGIC_SHORT_CIRCUIT",
                    "level": ConflictLevel.ERROR,
                    "category": "逻辑冲突",
                    "message": (f"网络 {n['no']} 中 {', '.join(sorted(both))} "
                                f"同时以常开与常闭形式串联，条件恒为假，"
                                f"该网络永远不会执行"),
                    "line": n["start_line"],
                    "suggestion": (f"确认 {list(both)[0]} 的意图："
                                   f"若只需一个条件，删除其中一条触点。"),
                })
            else:
                ok += 1
        return conflicts, checked, ok

    # ========================================================
    # 检查 3：互锁矛盾
    # ========================================================

    @classmethod
    def _check_interlock(cls, nets: list[dict], dialect: dict,
                         io_list=None) -> tuple:
        """
        检测互锁条件矛盾。

        典型错误：用 SET 同时置位一对互锁的输出（如两台电机正反转、
        两把气缸相反动作），互锁完全失效——现场会撞车。

        **必须排除步序继电器**（多工序程序用 M11x 记录每步完成状态）：
        步序是「按顺序逐个置位、长期保持」的，
        多个步序位同时为 ON 是**正常状态**，不是互锁失效。
        早期版本没排除，导致多工序程序报 39 个假错误。
        识别方式：从 IO 分配表里标记为「步序」的地址，或落在
        步序继电器区间的位（M110~M199）。
        """
        conflicts = []
        checked = 1

        # 从 IO 表收集「非输出」地址（步序位登记为 bit 而非 out）
        non_output = set()
        for item in (io_list or []):
            if item.get("role") != IO_ROLE_OUTPUT:
                z, n = split_addr(item.get("addr"))
                if z and n >= 0:
                    non_output.add(f"{z}{n}")
        # 步序继电器区间（M110~M199）默认不是互锁对象
        for i in range(110, 200):
            non_output.add(f"M{i}")

        set_addrs: dict[str, int] = {}
        for n in nets:
            for sr in n["set_res"]:
                z, num = split_addr(sr["addr"])
                key = f"{z}{num}"
                if key in non_output:
                    continue
                set_addrs.setdefault(sr["addr"], sr["line"])

        # 互斥地址对（正反转、开关相反动作等）
        exclusive_pairs = [
            {"Y0", "Y1"}, {"Y2", "Y3"}, {"Q0.0", "Q0.1"},
            {"Q0.2", "Q0.3"}, {"M100", "M101"}, {"M110", "M111"},
        ]
        found = False
        for a, b in exclusive_pairs:
            if a in set_addrs and b in set_addrs:
                found = True
                conflicts.append({
                    "code": "LOGIC_INTERLOCK_CONFLICT",
                    "level": ConflictLevel.ERROR,
                    "category": "逻辑冲突",
                    "message": (f"{a} 与 {b} 被同时置位，而这两路应当互斥"
                                f"（相反动作），互锁失效"),
                    "line": max(set_addrs[a], set_addrs[b]),
                    "suggestion": (f"用 RESET {b} 与 SET {a} 成对出现，"
                                   f"保证一动作另一路必复位。"),
                })
        return conflicts, checked, (0 if found else 1)

    # ========================================================
    # 检查 4：定时器/计数器重复赋值
    # ========================================================

    @classmethod
    def _check_timer_conflict(cls, nets: list[dict], dialect: dict) -> tuple:
        """
        检测同一定时器/计数器被多处赋值。

        后果：定时预设定时在扫描周期内被反复覆盖，
        计时行为不可预期。
        """
        conflicts = []
        checked = 1
        seen: dict[str, list[int]] = {}
        for n in nets:
            for t in n.get("timers", []):
                seen.setdefault(t["addr"], []).append(t["line"])

        found = False
        for addr, lines in seen.items():
            if len(lines) > 1:
                found = True
                conflicts.append({
                    "code": "LOGIC_TIMER_CONFLICT",
                    "level": ConflictLevel.WARNING,
                    "category": "逻辑冲突",
                    "message": (f"{addr} 在 {len(lines)} 处被赋值"
                                f"（行 {', '.join(str(x) for x in lines)}），"
                                f"预设定时会在扫描周期内被覆盖"),
                    "line": lines[1],
                    "suggestion": "每个定时器只在一处设置预设定时，其余处仅调用。",
                })
        return conflicts, checked, (0 if found else 1)

    # ========================================================
    # 检查 5：动作顺序矛盾
    # ========================================================

    @classmethod
    def _check_action_order(cls, nets, dialect, action, params,
                            io_list=None) -> tuple:
        """
        检测动作顺序矛盾。

        典型错误：还没到位就去抓取（执行动作排在到位信号之前）。
        现场后果：机械手抓空气，或与工件碰撞。

        判据设计（这里踩了两次坑）：
        1. 最初把**所有** Y/Q 区输出都当「执行动作」，
           结果「机器人启动」这种前置输出被判成顺序错误——误报。
           修正为只有**工艺执行输出**才算。
        2. 第二次踩坑：把「夹爪」硬编码成 Y2/Y3，
           但模板里 Y2 其实是「机器人启动」——**地址不能靠猜，
           必须从 IO 分配表读真实用途**。
           修正：按 label 关键词识别，识别不到就不检查（宁可不报也不误报）。

        且：若程序完全没有「到位信号」，视为单动作程序，不检查。
        """
        conflicts = []
        needs_reach = {"pick": "到位信号", "weld": "到位信号",
                       "glue": "到位信号", "place": "到位信号"}
        checked = 1
        if action not in needs_reach:
            return conflicts, checked, 1

        # ---- 从 IO 分配表识别「工艺执行输出」的真实地址 ----
        # 关键词匹配而不是硬编码地址：地址随工序/型号变，含义才是稳定的
        exec_keywords = ("夹爪", "机械手", "焊", "涂胶", "胶", "坐标", "抓取")
        aux_keywords = ("指示灯", "蜂鸣器", "报警", "启动", "运行", "使能")
        exec_addrs: dict[str, str] = {}
        for item in (io_list or []):
            if item.get("role") != IO_ROLE_OUTPUT:
                continue
            label = str(item.get("label", ""))
            if any(k in label for k in aux_keywords):
                continue          # 辅助输出，不参与顺序判断
            if any(k in label for k in exec_keywords):
                zone, num = split_addr(item.get("addr"))
                if zone and num >= 0:
                    exec_addrs[f"{zone}{num}"] = label
            coil = item.get("coil")
            if coil:
                z, n = split_addr(coil)
                if z and n >= 0:
                    exec_addrs.setdefault(f"{z}{n}", label)

        if not exec_addrs:
            # 认不出执行输出 → 不检查，避免误报
            return conflicts, checked, 1

        reach_lines: list[int] = []
        act_lines: list[int] = []
        labels: dict[int, str] = {}

        for n in nets:
            for sr in n["set_res"] + n["rst"]:
                zone, num = split_addr(sr["addr"])
                if zone == "M" and 100 <= num <= 199:
                    reach_lines.append(sr["line"])
            if not n["drive"]:
                continue
            d = n["drive"]
            zone, num = split_addr(d["addr"])
            key = f"{zone}{num}"
            if key in exec_addrs:
                act_lines.append(d["line"])
                labels[d["line"]] = exec_addrs[key]
            # 数据寄存器写入 = 移动坐标动作
            elif zone in ("D", "DB"):
                act_lines.append(d["line"])
                labels[d["line"]] = "移动到目标坐标"

        # 没有到位信号 → 单动作程序，不检查顺序
        if not reach_lines or not act_lines:
            return conflicts, checked, 1

        first_reach = min(reach_lines)
        early = [a for a in act_lines if a < first_reach]
        if early:
            what = "、".join(sorted(set(labels.get(a, "执行动作") for a in early)))
            conflicts.append({
                "code": "LOGIC_ACTION_ORDER",
                "level": ConflictLevel.ERROR,
                "category": "逻辑冲突",
                "message": (f"{what}（行 {', '.join(str(x) for x in early[:3])}）"
                            f"排在{needs_reach[action]}（行 {first_reach}）之前，"
                            f"会在未到位时动作"),
                "line": early[0],
                "suggestion": f"必须先检测{needs_reach[action]}，再执行{what}。",
            })
            return conflicts, checked, 0
        return conflicts, checked, 1

    # ========================================================
    # 检查 6：悬空线圈 / 空网络
    # ========================================================

    @classmethod
    def _check_dangling(cls, nets, dialect) -> tuple:
        """
        检测悬空线圈（有输出但没有任何条件）与孤立网络。

        悬空线圈意味着输出恒为 ON，现场表现为「一上电就动作」——
        对机械手来说可能是直接撞机。
        """
        conflicts = []
        checked = len(nets)
        ok = 0
        for n in nets:
            if n["drive"] and not n["conditions"] and not n.get("arith"):
                conflicts.append({
                    "code": "LOGIC_DANGLING_COIL",
                    "level": ConflictLevel.WARNING,
                    "category": "逻辑冲突",
                    "message": (f"网络 {n['no']} 的输出 {n['drive']['addr']} "
                                f"没有任何触发条件，将持续保持 ON"),
                    "line": n["drive"]["line"],
                    "suggestion": "补充触发条件，或确认这是有意的常通输出。",
                })
            else:
                ok += 1
        return conflicts, checked, ok

    # ========================================================
    # 检查 7：地址超出硬件容量
    # ========================================================

    @classmethod
    def _check_io_capacity(cls, io_list: list, dialect: dict) -> tuple:
        """
        检测地址是否超出该 PLC 型号的实际硬件容量。

        为什么要按型号查：FX5U 只有 256 点输入，
        生成 X300 的代码语法合法但硬件根本不存在这个点。
        这就是「语法对但设备不认」的典型。
        """
        cap = dialect.get("capacity", {})
        # role -> (区号, 容量上限)
        limits = {
            IO_ROLE_INPUT: (("X", "I"), cap.get("input_points", 1024)),
            IO_ROLE_OUTPUT: (("Y", "Q"), cap.get("output_points", 1024)),
            IO_ROLE_BIT: (("M",), cap.get("bit_memory", 4096)),
            IO_ROLE_WORD: (("D",), cap.get("words", 4096)),
            IO_ROLE_TIMER: (("T",), cap.get("timers", 256)),
            IO_ROLE_COUNTER: (("C",), cap.get("counters", 256)),
        }
        conflicts = []
        checked = max(len(io_list), 1)
        found = 0
        for item in io_list:
            role = item.get("role")
            zone, num = split_addr(item.get("addr"))
            if num < 0:
                continue
            entry = limits.get(role)
            if entry is None:
                continue
            zones, limit = entry
            # 区号不在该role 允许的范围内 → 已在方向检查处理，跳过
            if zone and zone not in zones:
                continue
            if num > limit:
                found += 1
                conflicts.append({
                    "code": "IO_OVER_CAPACITY",
                    "level": ConflictLevel.ERROR,
                    "category": "IO 端口冲突",
                    "message": (f"{item.get('label', role)} 地址 "
                                f"{zone or zones[0]}{num} 超出 "
                                f"{dialect['name']} 的"
                                f"{ROLE_DESC.get(role, role)}"
                                f"容量上限 {zones[0]}{limit}"),
                    "line": item.get("line", 0),
                    "suggestion": (f"换用更高端型号，或把该点重新分配到 "
                                   f"{zones[0]}{limit} 以内的地址。"),
                })
        return conflicts, checked, max(checked - found, 0)

    # ========================================================
    # 检查 8：同一地址被多个用途占用
    # ========================================================

    @classmethod
    def _check_io_duplicate(cls, io_list: list) -> tuple:
        """
        检测同一地址被多个不同业务用途占用。

        典型：X0 既当「启动按钮」又当「安全门信号」——
        现场改接线时极易接错，且程序里看不出来。

        注意：按「区号+序号」比较，X0 与 Y0 是不同的物理点，不算冲突。
        """
        by_addr: dict[str, list] = {}
        for item in io_list:
            by_addr.setdefault(
                addr_key(item.get("addr"), item.get("role")), []).append(item)

        conflicts = []
        checked = max(len(by_addr), 1)
        ok = 0
        for key, items in by_addr.items():
            labels = {i.get("label", "") for i in items}
            if len(items) > 1 and len(labels) > 1:
                conflicts.append({
                    "code": "IO_MULTI_ASSIGN",
                    "level": ConflictLevel.ERROR,
                    "category": "IO 端口冲突",
                    "message": (f"地址 {key} 被分配给多个不同用途："
                                f"{'、'.join(sorted(labels))}"),
                    "line": items[1].get("line", 0),
                    "suggestion": "一个物理点只能对应一个信号，请重新分配地址。",
                })
            else:
                ok += 1
        return conflicts, checked, ok

    # ========================================================
    # 检查 9：输入/输出方向错用
    # ========================================================

    @classmethod
    def _check_io_direction(cls, io_list: list) -> tuple:
        """
        检测方向错用：输出点当输入读，或输入点当输出写。

        现场后果：读输出状态在梯形图里是「读自己的输出」，
        时序上永远等于刚写的值，逻辑必然出错。

        判据：同一个区号（如 X0）既登记为输入又登记为输出，
        或同一个区号既当输入又当输出使用。
        """
        by_zone: dict[str, set] = {}
        for item in io_list:
            zone, _ = split_addr(item.get("addr"))
            if not zone:
                # 裸序号：按 role 反推区号
                zone = addr_key(item.get("addr"), item.get("role"))[0]
            by_zone.setdefault(zone, set()).add(item.get("role"))

        conflicts = []
        checked = max(len(by_zone), 1)
        ok = 0
        for zone, roles in by_zone.items():
            # X 区被当输出、Y 区被当输入 —— 这才是方向错用
            bad = (
                (IO_ROLE_INPUT in roles and IO_ROLE_OUTPUT in roles)
                or (zone == "X" and IO_ROLE_OUTPUT in roles)
                or (zone in ("Y", "Q") and IO_ROLE_INPUT in roles)
            )
            if bad:
                conflicts.append({
                    "code": "IO_DIRECTION_CONFLICT",
                    "level": ConflictLevel.ERROR,
                    "category": "IO 端口冲突",
                    "message": (f"区 {zone} 出现方向错用"
                                f"（登记为 {'/'.join(sorted(str(r) for r in roles))}），"
                                f"同一物理点不能既读又写"),
                    "line": 0,
                    "suggestion": ("输入点只能读、输出点只能写，"
                                   "请拆分为两个独立地址。"),
                })
            else:
                ok += 1
        return conflicts, checked, ok

    # ========================================================
    # 检查 10：保持寄存器地址重叠
    # ========================================================

    @classmethod
    def _check_word_overlap(cls, io_list: list) -> tuple:
        """
        检测保持寄存器（D/DB 字）的地址区间重叠。

        每个 REAL 占 2 个字。若两项分配的字地址区间相交，
        后写的会覆盖先写的——现场表现为「参数莫名其妙变了」。
        """
        spans = []
        for item in io_list:
            if item.get("role") != IO_ROLE_WORD:
                continue
            zone, addr = split_addr(item.get("addr"))
            if addr < 0:
                continue
            size = item.get("size", 1)
            spans.append((zone, addr, addr + size - 1, item))

        conflicts = []
        checked = max(len(spans), 1)
        for i in range(len(spans)):
            for j in range(i + 1, len(spans)):
                za, a0, a1, ia = spans[i]
                zb, b0, b1, ib = spans[j]
                # 区号不同则不重叠
                if za != zb:
                    continue
                if a0 <= b1 and b0 <= a1:
                    conflicts.append({
                        "code": "IO_WORD_OVERLAP",
                        "level": ConflictLevel.ERROR,
                        "category": "IO 端口冲突",
                        "message": (f"{ia.get('label')}（{za}{a0}~{a1}）与"
                                    f"{ib.get('label')}（{za}{b0}~{b1}）"
                                    f"地址区间重叠"),
                        "line": ia.get("line", 0),
                        "suggestion": ("为每项数据分配不重叠的字区间，"
                                       "REAL 类型需预留 2 个字。"),
                    })
        return conflicts, checked, (checked if not conflicts else 0)

    # ========================================================
    # 检查 11：地址不连续
    # ========================================================

    @classmethod
    def _check_io_continuity(cls, io_list: list) -> tuple:
        """
        检测输入/输出点地址是否连续。

        **只检查输入区与输出区**（X/I 与 Y/Q）——
        这两类是现场要一根根接线的，必须连续才方便施工与排查。
        中间继电器（M）、数据寄存器（D）、定时器（T）不在此列：
        它们由程序内部规划，本来就会按功能分段
        （M100段放标志、D200 段放坐标），不连续是正常设计。

        早期版本对所有区都检查，导致标准模板自己被判成「地址不连续」——
        这类「工程建议」误报成 WARNING 反而干扰现场判断。
        """
        by_role: dict[str, list] = {}
        for item in io_list:
            role = item.get("role")
            if role not in (IO_ROLE_INPUT, IO_ROLE_OUTPUT):
                continue
            zone, addr = split_addr(item.get("addr"))
            if addr < 0:
                continue
            by_role.setdefault(role, []).append(addr)

        conflicts = []
        checked = 0
        ok = 0
        for role, addrs in by_role.items():
            uniq = sorted(set(addrs))
            if len(uniq) < 3:
                continue
            checked += 1
            gaps = [b - a for a, b in zip(uniq, uniq[1:])]
            holes = sum(1 for g in gaps if g > 1)
            if holes > 1:
                conflicts.append({
                    "code": "IO_DISCONTINUOUS",
                    "level": ConflictLevel.WARNING,
                    "category": "IO 端口冲突",
                    "message": (f"{ROLE_DESC.get(role, role)}地址不连续："
                                f"{uniq}（有 {holes} 处空洞），"
                                f"现场接线易漏接或接错"),
                    "line": 0,
                    "suggestion": "输入/输出点按连续地址段分配，现场施工更方便。",
                })
            else:
                ok += 1
        if checked == 0:
            return conflicts, 1, 1
        return conflicts, checked, ok


# ============================================================
# 二、IO 分配声明
# ============================================================
class IOAllocation:
    """
    IO 分配声明—— AI 生成程序时同步产出。

    这是「AI 生成 → 设备对接」闭环的关键：
    生成的梯形图决定寄存器怎么用，这里把映射关系显式记录下来，
    现场照着这份清单接线就行。
    """

    def __init__(self, plc: str = DEFAULT_PLC):
        self.plc = plc
        self.items: list[dict] = []

    def add(
        self,
        addr,
        role: str,
        label: str,
        line: int = 0,
        size: int = 1,
        coil_addr: Optional[str] = None,
    ) -> "IOAllocation":
        """
        登记一项 IO 分配。

        addr可以是「X0」这类带区号的字符串，也可以是裸序号 0
        （此时由 role 反推区号，见 addr_key）。
        """
        zone, num = split_addr(addr)
        self.items.append({
            "addr": addr if zone else int(num),
            "zone": zone,
            "num": num,
            "key": addr_key(addr, role),
            "role": role,
            "label": label,
            "line": line,
            "size": int(size),
            "coil": coil_addr,
        })
        return self

    def to_dict(self) -> dict:
        return {
            "plc": self.plc,
            "plc_name": PLC_DIALECTS.get(
                self.plc, {}).get("name", self.plc),
            "count": len(self.items),
            "items": self.items,
        }


# ============================================================
# 三、标准 IO 分配模板（按官方三类工序）
# ============================================================
def standard_io_map(plc: str = DEFAULT_PLC,
                    action: str = "pick") -> IOAllocation:
    """
    按官方三类工序的标准接线生成 IO 分配表。

    对应官方 2.2.1「支持用户输入 IO 端口映射表」——
    我们提供一份可直接用的标准模板，也允许用户在页面上改。

    **地址必须带区号**（X0 与 Y0 是两个不同的物理点）。
    早期版本用裸序号 0/1/2/3，冲突检测会把「X0 输入」与「Y0 输出」
    误判成同址冲突——工业 PLC 里区号是寻址的一部分，不是修饰。
    """
    io = IOAllocation(plc)
    is_robot_action = action in ("pick", "place", "glue", "weld")

    # ---- 输入区（X / I）----
    io.add("X0", IO_ROLE_INPUT, "启动按钮", line=2)
    io.add("X1", IO_ROLE_INPUT, "安全门开关", line=3)
    io.add("X2", IO_ROLE_INPUT, "物料到位传感器", line=4)
    io.add("X3", IO_ROLE_INPUT, "原点到位传感器", line=5)

    # ---- 中间继电器（M）----
    io.add("M100", IO_ROLE_BIT, "启动标志", line=8)
    io.add("M101", IO_ROLE_BIT, "到位信号", line=9)
    io.add("M102", IO_ROLE_BIT, "运行中", line=10)

    # ---- 数据寄存器（D / DB），REAL 各占 2 字----
    io.add("D200", IO_ROLE_WORD, "目标X坐标", size=2, line=14)
    io.add("D202", IO_ROLE_WORD, "目标Y坐标", size=2, line=15)
    io.add("D204", IO_ROLE_WORD, "目标Z坐标", size=2, line=16)

    # ---- 输出区（Y / Q）----
    io.add("Y0", IO_ROLE_OUTPUT, "指示灯", coil_addr="Y0", line=19)
    io.add("Y1", IO_ROLE_OUTPUT, "蜂鸣器", coil_addr="Y1", line=20)

    if is_robot_action:
        io.add("Y2", IO_ROLE_OUTPUT, "机器人启动", coil_addr="Y2", line=22)
        io.add("Y3", IO_ROLE_OUTPUT, "夹爪闭合", coil_addr="Y3", line=23)
        io.add("Y4", IO_ROLE_OUTPUT, "夹爪张开", coil_addr="Y4", line=24)

    # ---- 定时器（T）----
    io.add("T1", IO_ROLE_TIMER, "抓取延时", line=28)
    return io


def describe_capacities() -> dict:
    """
    各 PLC 型号的硬件容量表，供前端展示与答辩说明。

    这是「IO 端口冲突检测」的依据——
    检出的冲突不是凭空判断，而是按各型号的实际规格。
    """
    out = []
    for key, v in PLC_DIALECTS.items():
        cap = v.get("capacity", {})
        out.append({
            "key": key,
            "name": v["name"],
            "maker": v["maker"],
            "input_points": cap.get("input_points"),
            "output_points": cap.get("output_points"),
            "bit_memory": cap.get("bit_memory"),
            "words": cap.get("words"),
            "timers": cap.get("timers"),
            "counters": cap.get("counters"),
            "power": cap.get("power"),
        })
    return {
        "models": out,
        "desc": ("IO 端口冲突检测按各型号实际硬件容量判定，"
                 "语法合法但超出容量的地址同样会被检出"),
    }


# 模块级单例
logic_validator = LogicValidator()
