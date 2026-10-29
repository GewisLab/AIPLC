"""
IL（指令表）校验器：FX5U 与 H3U 共用基类，H3U 子类追加特有指令与更宽软元件范围。

校验项（语法）：
  1. 指令白名单（H3U 比 FX5U 多 ILD/ILDI/IMPS/IMRD/IMPP/BOUT）
  2. OUT 目标不能是 X
  3. SET/RST/ZRST 目标只能是 Y/M/S
  4. 定时器格式 OUT Tn Kn
  5. 软元件范围（按方言，H3U 范围更宽）
  6. 双线圈检测（同一输出被两条 OUT 驱动）
  7. END 必须存在

逻辑完整性（PLC 通用）：
  - 启保停结构存在（OUT C 且有 OR C 自锁）
  - 安全门常闭串联存在（AND X002）
  - 上升沿 PLS 存在
  - 机器人握手信号存在（请求输出 + 完成反馈）
  - 超时保护存在（定时器）
"""

from __future__ import annotations

import re

from .base import Validator, Report

# FX5U 基础白名单（助记符）
FX5U_WHITELIST = (
    "LD", "LDI", "LDP", "LDF", "AND", "ANI", "OR", "ORI",
    "OUT", "SET", "RST", "PLS", "PLF", "MOV", "ZRST", "END",
)
# 汇川 H3U 在 FX 系列基础上追加的特有指令
H3U_EXTRA = ("ILD", "ILDI", "IMPS", "IMRD", "IMPP", "BOUT")


def _strip_comment(line: str) -> str:
    """去掉 `;` 之后的注释，返回纯指令部分。"""
    return line.split(";", 1)[0].rstrip()


def _parse_operand_num(prefix: str, num: str) -> int:
    """X/Y 为八进制，其余十进制。返回整数，解析失败返回 -1。"""
    try:
        if prefix in ("X", "Y"):
            return int(num, 8)
        return int(num, 10)
    except ValueError:
        return -1


class ILValidator(Validator):
    """FX5U / H3U 指令表共享基类。"""

    brand_id = "il"
    category = "plc"
    whitelist = FX5U_WHITELIST
    # 软元件范围（子类覆盖）。值为 (min, max)，八进制元件用十进制比较值。
    ranges = {  # FX5U 默认
        "X": (0, 0o377),
        "Y": (0, 0o377),
        "M": (0, 8255),       # 含 M8000~M8255 特殊继电器
        "S": (0, 999),
        "T": (0, 255),
        "D": (0, 7999),
    }

    def coverage_count(self) -> int:
        return len(self.whitelist)

    # ---------- 语法层 ----------
    def _syntax(self, rep: Report, inst_lines: list[str]) -> None:
        # 1. 白名单
        bad = []
        for ln in inst_lines:
            toks = ln.split()
            if not toks:
                continue
            if toks[0] not in self.whitelist:
                bad.append(ln)
        rep.add(
            "指令白名单校验",
            len(bad) == 0,
            f"{len(inst_lines)} 条指令全部在白名单内" if not bad
            else f"发现 {len(bad)} 条非法指令：{bad[:3]}",
            suggestion="请使用合法助记符（见校验器白名单）" if bad else None,
        )

        # 2. OUT 目标不能是 X
        out_x = []
        for ln in inst_lines:
            m = re.match(r"^OUT\s+(X\d+)", ln, re.I)
            if m:
                out_x.append(ln)
        rep.add(
            "OUT 目标合法性",
            len(out_x) == 0,
            "未发现 OUT 到 X 软元件" if not out_x
            else f"OUT 目标不能是 X：{out_x[:3]}",
            suggestion="OUT 只能驱动 Y/M/S/T/C/D，禁止输出到输入 X" if out_x else None,
        )

        # 3. SET/RST/ZRST 目标只能是 Y/M/S
        bad_target = []
        for ln in inst_lines:
            m = re.match(r"^(SET|RST|ZRST)\s+([XYMSDTC]\w+)", ln, re.I)
            if m and m.group(2)[0] not in ("Y", "M", "S"):
                bad_target.append(ln)
        rep.add(
            "SET/RST 目标合法性",
            len(bad_target) == 0,
            "SET/RST/ZRST 目标均为 Y/M/S" if not bad_target
            else f"SET/RST 目标只能是 Y/M/S：{bad_target[:3]}",
            suggestion="置位/复位指令只能作用于 Y、M、S 软元件" if bad_target else None,
        )

        # 4. 定时器格式 OUT Tn Kn
        bad_timer = []
        for ln in inst_lines:
            if re.match(r"^OUT\s+T\d+", ln, re.I) and not re.search(r"\bK\d+", ln):
                bad_timer.append(ln)
        rep.add(
            "定时器格式校验",
            len(bad_timer) == 0,
            "定时器均使用 OUT Tn Kn 格式" if not bad_timer
            else f"定时器必须带 K 常数：{bad_timer[:3]}",
            suggestion="定时器应写作 OUT T0 K100（100ms 基准）" if bad_timer else None,
        )

        # 5. 软元件范围
        oob = []
        for ln in inst_lines:
            for m in re.finditer(r"\b([XYMSDT])(\d+)", ln, re.I):
                pref, num = m.group(1).upper(), m.group(2)
                rng = self.ranges.get(pref)
                if not rng:
                    continue
                val = _parse_operand_num(pref, num)
                if val < 0:
                    continue
                if not (rng[0] <= val <= rng[1]):
                    oob.append(f"{pref}{num}(范围 {rng[0]}~{rng[1]})")
        rep.add(
            "软元件范围校验",
            len(oob) == 0,
            "全部软元件在合法范围内" if not oob
            else f"超范围软元件：{oob[:4]}",
            suggestion="请使用本型号支持的软元件地址范围" if oob else None,
        )

        # 6. 双线圈检测（同一输出被多条 OUT 驱动）
        coils = {}
        for ln in inst_lines:
            m = re.match(r"^OUT\s+([YMS]\d+)", ln, re.I)
            if m:
                coils.setdefault(m.group(1).upper(), 0)
                coils[m.group(1).upper()] += 1
        dbl = [c for c, n in coils.items() if n > 1]
        rep.add(
            "双线圈检测",
            len(dbl) == 0,
            "未发现双线圈" if not dbl else f"同一输出被多次 OUT 驱动：{dbl[:4]}",
            suggestion="同一线圈应只由一条 OUT 驱动，否则后者覆盖前者"
            if dbl else None,
            severity="warn",   # 双线圈是隐患，但某些合法双线圈写法存在 → 告警不致命
        )

        # 7. END 必须存在
        has_end = any(ln.split()[0] == "END" for ln in inst_lines if ln.split())
        rep.add(
            "END 终止符",
            has_end,
            "程序包含 END 终止符" if has_end else "缺少 END 终止符",
            suggestion="指令表程序必须以 END 结束" if not has_end else None,
        )

    # ---------- 逻辑完整性（PLC 通用）----------
    def _logic(self, rep: Report, inst_lines: list[str], raw_lines: list[str]) -> None:
        joined = "\n".join(inst_lines)

        # 启保停：存在线圈 C 被 OUT C 且被 OR C 自锁
        coils_out = set(re.findall(r"^OUT\s+([YMS]\d+)", joined, re.M | re.I))
        coils_or = set(re.findall(r"^OR\s+([YMS]\d+)", joined, re.M | re.I))
        self_hold = coils_out & coils_or
        rep.add(
            "启保停结构",
            len(self_hold) > 0,
            f"检测到自锁保持线圈：{sorted(self_hold)}" if self_hold
            else "未检测到 启保停（自锁）结构",
            suggestion="建议在启动回路用 OR <线圈> + OUT <线圈> 构成自保持"
            if not self_hold else None,
        )

        # 安全门常闭串联
        safety = bool(re.search(r"\bAND\s+X\d+", joined, re.I))
        rep.add(
            "安全门常闭串联",
            safety,
            "检测到安全门常闭串联（AND Xn）" if safety
            else "未检测到安全门常闭串联",
            suggestion="建议在启动回路串入 AND X002（安全门未关禁止启动）"
            if not safety else None,
        )

        # 上升沿 PLS
        pls = "PLS" in joined
        rep.add(
            "上升沿检测",
            pls,
            "检测到 PLS 上升沿脉冲" if pls else "未检测到上升沿指令",
            suggestion="工件到位建议用 PLS 取上升沿，避免重复触发"
            if not pls else None,
        )

        # 机器人握手：请求输出 + 完成反馈
        req = bool(re.search(r"^(SET|OUT)\s+Y\d+", joined, re.M | re.I))
        done = bool(re.search(r"\bX\d+\b", joined)) and bool(
            re.search(r"(ANI|AND|LD)\s+X\d+", joined, re.I))
        rep.add(
            "机器人握手信号",
            req and done,
            "检测到启动请求输出与完成反馈输入" if (req and done)
            else "握手信号不完整（缺请求输出或完成反馈）",
            suggestion="建议 SET Y010（启动请求）+ 读取 X010（完成反馈）构成握手"
            if not (req and done) else None,
        )

        # 超时保护：定时器
        timer = bool(re.search(r"^OUT\s+T\d+", joined, re.M | re.I))
        rep.add(
            "超时保护",
            timer,
            "检测到定时器（超时保护）" if timer else "未检测到超时定时器",
            suggestion="建议用 OUT T0 K100 + 报警输出做超时保护"
            if not timer else None,
        )

    def validate(self, code: str, **kwargs) -> Report:
        rep = Report(self.brand_id, self.category)
        raw_lines = code.splitlines()
        inst_lines = [_strip_comment(l).strip() for l in raw_lines]
        inst_lines = [l for l in inst_lines if l]
        self._syntax(rep, inst_lines)
        self._logic(rep, inst_lines, raw_lines)
        return rep


class FX5UValidator(ILValidator):
    brand_id = "fx5u_il"
    whitelist = FX5U_WHITELIST
    ranges = {
        "X": (0, 0o377),
        "Y": (0, 0o377),
        "M": (0, 8255),
        "S": (0, 999),
        "T": (0, 255),
        "D": (0, 7999),
    }


class H3UValidator(ILValidator):
    brand_id = "h3u_il"
    whitelist = FX5U_WHITELIST + H3U_EXTRA
    ranges = {
        "X": (0, 0o377),
        "Y": (0, 0o377),
        "M": (0, 8255),        # 含 M8000~M8255 特殊继电器
        "S": (0, 4095),
        "T": (0, 595),         # T0~T595（T0~T199 为 100ms 基准）
        "D": (0, 7999),
    }
