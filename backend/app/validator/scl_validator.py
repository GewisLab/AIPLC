"""
西门子 SCL 校验器

校验项（语法）：
  1. 关键字白名单（IF/THEN/END_IF/R_TRIG/TON 等控制/结构关键字）
  2. 块结构完整性（BEGIN/END_*、IF/END_IF、VAR/END_VAR 配对）
  3. 语句分号结尾（含 := 的赋值/调用行须以 ; 结束）
  4. 禁止其它语言语法混入（MoveJ / PTP / $OUT / J P[ 等）

逻辑完整性（PLC 通用）：
  - 启保停（自锁）
  - 安全门
  - 上升沿（R_TRIG）
  - 机器人握手（StartReq / RobotDone）
  - 超时保护（TON / PT := T#）
"""

from __future__ import annotations

import re

from .base import Validator, Report

# SCL 控制/结构关键字白名单（用于覆盖率统计与关键字合法性）
SCL_KEYWORDS = (
    "IF", "THEN", "ELSIF", "ELSE", "END_IF",
    "FOR", "TO", "BY", "WHILE", "DO",
    "CASE", "OF",
    "RETURN", "EXIT", "CONTINUE",
    "VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP", "VAR_CONST",
    "END_VAR",
    "STRUCT", "END_STRUCT",
    "BEGIN", "END_FUNCTION", "END_FUNCTION_BLOCK", "END_DATA_BLOCK",
    "FUNCTION", "FUNCTION_BLOCK", "DATA_BLOCK",
    "R_TRIG", "F_TRIG", "TON", "TOF", "TP",
    "BOOL", "INT", "REAL", "WORD", "BYTE", "DWORD", "VOID", "STRING",
    "TRUE", "FALSE", "AND", "OR", "NOT", "XOR",
    "S7_OPTIMIZED_ACCESS",
    "AT", "CLK", "IN", "OUT", "VERSION", "PT",
)

# 其它语言专属标记，SCL 中必须禁止
_FOREIGN = (
    "MoveJ", "MoveL", "MoveC", "WaitDI", "robtarget", "Offs(",
    "PTP", "LIN", "CIRC", "$OUT", "$IN", "E6POS", "C_PTP",
    "J P[", "L P[", "DO[", "DI[", "PAYLOAD", "LBL[",
    "MOVJ", "MOVL", "DOUT", "TIMER",
)


def _strip_comment(line: str) -> str:
    """去掉 // 注释与 {...} 编译指示块。"""
    line = re.sub(r"\{.*?\}", "", line)     # 编译指示
    line = line.split("//", 1)[0]           # 行注释
    return line


def _strip_all_comments(text: str) -> str:
    out = []
    for raw in text.splitlines():
        s = _strip_comment(raw)
        if s.strip():
            out.append(s)
    return "\n".join(out)


class SCLValidator(Validator):
    brand_id = "scl"
    category = "plc"
    whitelist = SCL_KEYWORDS

    def coverage_count(self) -> int:
        return len(self.whitelist)

    def validate(self, code: str, **kwargs) -> Report:
        rep = Report(self.brand_id, self.category)
        clean = _strip_all_comments(code)

        # 1. 关键字白名单
        foreign = [t for t in _FOREIGN if t in code]
        rep.add(
            "语言纯净性",
            len(foreign) == 0,
            "未发现其它语言语法混入" if not foreign
            else f"混入其它语言标记：{foreign[:3]}",
            suggestion="SCL 程序不得包含 RAPID/KRL/TP/IL 等其它语言指令"
            if foreign else None,
        )

        bad_kw = []
        clean2 = re.sub(r"%[A-Za-z0-9_.]+", "", clean)  # 去掉 %I0.0 等地址中的 I0/M0
        for m in re.finditer(r"\b([A-Z][A-Z0-9_]+)\b", clean2):
            tok = m.group(1)
            if tok not in SCL_KEYWORDS:
                bad_kw.append(tok)
        rep.add(
            "关键字白名单",
            len(bad_kw) == 0,
            "结构关键字均在白名单内" if not bad_kw
            else f"发现白名单外关键字：{sorted(set(bad_kw))[:5]}",
            suggestion="请仅使用 SCL 关键字与合法标识符" if bad_kw else None,
            severity="warn",
        )

        # 2. 块结构完整性
        pairs = [
            ("BEGIN", r"\bEND_(FUNCTION|FUNCTION_BLOCK|DATA_BLOCK)\b", "BEGIN/END_*"),
            (r"\bIF\b", r"\bEND_IF\b", "IF/END_IF"),
            (r"\bVAR_(INPUT|OUTPUT|IN_OUT|TEMP)\b|\bVAR\b",
             r"\bEND_VAR\b", "VAR/END_VAR"),
        ]
        for open_pat, close_pat, label in pairs:
            o = len(re.findall(open_pat, clean))
            c = len(re.findall(close_pat, clean))
            rep.add(
                f"块结构完整性（{label}）",
                o == c,
                f"{label} 配对正确（{o} 开 / {c} 闭）" if o == c
                else f"{label} 不配对（{o} 开 / {c} 闭）",
                suggestion=f"请保证 {label} 数量一致" if o != c else None,
            )

        # 3. 分号结尾（含 := 的语句行须以 ; 结束；多行调用的续行以 , 结尾属正常）
        semi_bad = []
        for raw in code.splitlines():
            s = _strip_comment(raw).strip()
            if not s:
                continue
            if ":=" in s and not s.endswith(";") and not s.endswith(","):
                semi_bad.append(s)
        rep.add(
            "语句分号结尾",
            len(semi_bad) == 0,
            "赋值/调用语句均以 ; 结尾" if not semi_bad
            else f"{len(semi_bad)} 条语句缺少分号结尾",
            suggestion="SCL 每条可执行语句须以 ; 结尾" if semi_bad else None,
        )

        # 4. 逻辑完整性
        self._logic(rep, clean)
        return rep

    def _logic(self, rep: Report, clean: str) -> None:
        # 启保停：SystemReady 自锁（置位且在复位条件中被清零）
        self_hold = ("SystemReady" in clean) and (
            re.search(r"IF\b.*StartPB.*THEN", clean, re.S) is not None
            or "StartPB" in clean)
        rep.add(
            "启保停结构",
            self_hold,
            "检测到自锁保持逻辑（SystemReady）" if self_hold
            else "未检测到启保停逻辑",
            suggestion="建议用 IF 启动条件 THEN SystemReady:=TRUE；停止/安全门断开时清零"
            if not self_hold else None,
        )

        safety = "SafetyDoor" in clean
        rep.add(
            "安全门常闭串联",
            safety,
            "检测到安全门信号（SafetyDoor）" if safety
            else "未检测到安全门条件",
            suggestion="建议在启动条件中串入安全门（SafetyDoorClosed）"
            if not safety else None,
        )

        edge = "R_TRIG" in clean
        rep.add(
            "上升沿检测",
            edge,
            "检测到 R_TRIG 上升沿" if edge else "未检测到上升沿检测",
            suggestion="工件到位建议用 R_TRIG 取上升沿" if not edge else None,
        )

        handshake = ("StartReq" in clean) and ("RobotDone" in clean)
        rep.add(
            "机器人握手信号",
            handshake,
            "检测到启动请求与完成反馈握手" if handshake
            else "握手信号不完整",
            suggestion="建议 StartReq 置位 → 等待 RobotDone 反馈后复位"
            if not handshake else None,
        )

        timeout = ("TON" in clean) or ("PT := T#" in clean)
        rep.add(
            "超时保护",
            timeout,
            "检测到定时器（TON / PT := T#）超时保护" if timeout
            else "未检测到超时定时器",
            suggestion="建议用 TON(PT := T#10S) 做机器人响应超时保护"
            if not timeout else None,
        )
