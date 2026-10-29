"""
ABB RAPID 校验器

校验项（语法）：
  1. 保留字 + 分号结尾
  2. 括号配对（( ) 平衡）
  3. IF/WHILE 必须有对应 END（ENDIF / ENDWHILE）
  4. 拦截非法写法：
       - "Speed X mm/s"
       - "Zone=Fine"
       - "MoveJ X=..."（坐标赋值式，正确应为 MoveJ Offs(...)）

逻辑完整性（机器人通用）：
  - 坐标系声明（tooldata / wobjdata）
  - 抓取确认反馈（WaitDI diGripOK）
  - 超时保护（WaitDI ... \\MaxTime ... \\TimeFlag）
  - 过渡点三段结构（Offs() 推导过渡点 + pPick/pPlace）
"""

from __future__ import annotations

import re

from .base import Validator, Report
from .logic_spec import (get_logic, required_features,
                         FEATURE_LABELS, FEATURE_HINTS)

RAPID_RESERVED = (
    "MODULE", "PROC", "ENDPROC", "ENDOBJECT", "ENDMODULE",
    "VAR", "PERS", "CONST", "RECORD", "ENDRECORD",
    "IF", "THEN", "ELSE", "ELSEIF", "ENDIF",
    "WHILE", "ENDWHILE", "FOR", "ENDFOR", "RETURN", "EXIT",
    "MOVJ", "MOVL", "MOVC", "MOVEABSJ",
    "SET", "RESET", "WAITDI", "WAITDO", "WAITTIME", "WAITEVENT",
    "GRIPLOAD", "ACCELSET", "AC CSET", "ACCSET", "SPEED", "VELSET",
    "TOOLDATA", "WOBDATA", "LOADDATA", "ROBTARGET", "JOINTTARGET",
    "RAPID", "TASK", "WITH", "FROM", "TO",
)

# 其它语言专属标记，RAPID 中必须禁止（不含 RAPID 自己的 MoveJ/MoveL/MoveC/ENDMODULE）
_FOREIGN = (
    "PTP", "LIN", "CIRC", "$OUT", "$IN", "E6POS", "C_PTP",
    "J P[", "L P[", "DO[", "DI[", "PAYLOAD", "LBL[",
    "MOVJ", "MOVL", "DOUT", "TIMER", "LD", "OUT",
)


def _strip_comment(line: str) -> str:
    """去掉 ! 注释。"""
    return line.split("!", 1)[0].rstrip()


def _strip_all(text: str) -> str:
    out = []
    for raw in text.splitlines():
        s = _strip_comment(raw).strip()
        if s:
            out.append(s)
    return "\n".join(out)


class RAPIDValidator(Validator):
    brand_id = "rapid"
    category = "robot"
    whitelist = RAPID_RESERVED

    def coverage_count(self) -> int:
        return len(self.whitelist)

    def validate(self, code: str, action: str = "pick_place",
                 **kwargs) -> Report:
        rep = Report(self.brand_id, self.category)
        clean = _strip_all(code)

        # 1. 分号结尾（赋值 / 指令行）
        semi_bad = []
        for raw in code.splitlines():
            s = _strip_comment(raw).strip()
            if not s:
                continue
            # 块头不要求分号
            if re.match(r"^(MODULE|PROC|ENDPROC|ENDMODULE|IF|ELSE|ELSEIF|ENDIF|"
                        r"WHILE|ENDWHILE|FOR|ENDFOR|VAR|PERS|CONST|RECORD|"
                        r"TASK|WITH)", s, re.I):
                continue
            if (":=" in s or re.match(r"^(MoveJ|MoveL|MoveC|Set|Reset|WaitDI|"
                                      r"WaitDO|WaitTime|GripLoad|AccSet|Speed|"
                                      r"rInit|rPickPlace|TPWrite|TPErase|Stop)\b",
                                      s, re.I)) and not s.endswith(";"):
                semi_bad.append(s)
        rep.add(
            "语句分号结尾",
            len(semi_bad) == 0,
            "指令/赋值语句均以 ; 结尾" if not semi_bad
            else f"{len(semi_bad)} 条语句缺分号：{semi_bad[:3]}",
            suggestion="RAPID 每条可执行指令须以 ; 结尾" if semi_bad else None,
        )

        # 2. 括号配对
        opens = clean.count("(")
        closes = clean.count(")")
        rep.add(
            "括号配对",
            opens == closes,
            f"圆括号配对正确（{opens} 开 / {closes} 闭）" if opens == closes
            else f"圆括号不配对（{opens} 开 / {closes} 闭）",
            suggestion="请检查括号是否成对" if opens != closes else None,
        )

        # 3. IF/WHILE 必须有 END
        ifs = len(re.findall(r"\bIF\b", clean))
        endif = len(re.findall(r"\bENDIF\b", clean))
        wh = len(re.findall(r"\bWHILE\b", clean))
        endwh = len(re.findall(r"\bENDWHILE\b", clean))
        rep.add(
            "IF/WHILE 配对",
            ifs == endif and wh == endwh,
            "IF/ENDIF 与 WHILE/ENDWHILE 均配对" if (ifs == endif and wh == endwh)
            else f"控制结构不配对（IF {ifs}/{endif}, WHILE {wh}/{endwh}）",
            suggestion="每个 IF 须有 ENDIF，每个 WHILE 须有 ENDWHILE"
            if (ifs != endif or wh != endwh) else None,
        )

        # 4. 拦截非法写法
        illegal = []
        if re.search(r"Speed\s+\d+\s*mm/s", code, re.I):
            illegal.append("Speed X mm/s")
        if re.search(r"Zone\s*=", code, re.I):
            illegal.append("Zone=Fine")
        # 合法 MoveJ 用 Offs()/robtarget 且不出现单等号坐标赋值（如 MoveJ X=300,0）
        for m in re.finditer(r"\b(MoveJ|MoveL|MoveC)\b", code):
            line = code[m.start():].split("\n", 1)[0]
            if "=" in line and ":=" not in line and "(" not in line:
                illegal.append("MoveJ X=坐标赋值")
                break
        rep.add(
            "非法语法拦截",
            len(illegal) == 0,
            "未检测到非法写法" if not illegal else f"发现非法写法：{illegal}",
            suggestion="RAPID 速度用 v100 常量、zone 用 fine/z50、过渡点用 Offs()"
            if illegal else None,
        )

        # 5. 其它语言语法纯净
        foreign = [t for t in _FOREIGN if t in code]
        rep.add(
            "语言纯净性",
            len(foreign) == 0,
            "未发现其它语言语法混入" if not foreign else f"混入：{foreign[:3]}",
            suggestion="RAPID 程序不得含 PTP/LIN/$OUT/J P[] 等其它语言指令"
            if foreign else None,
        )

        # 6. 逻辑完整性（按动作查必备特征，不再一律套搬运规则）
        self._logic(rep, clean, action)
        return rep

    # ------------------------------------------------------------
    # 特征检测：把「语义特征」映射到 RAPID 的具体写法
    # ------------------------------------------------------------
    @staticmethod
    def _detect(code: str) -> set:
        """
        扫描 RAPID 程序，返回已实现的语义特征集合。

        ⚠️ 原 _logic 硬编码 WaitDI diGripOK + \\MaxTime + pPick/pPlace，
        只对搬运成立；涂胶/焊接/换刀根本不用夹爪，会被误判为不合格。
        """
        f = set()

        if re.search(r"\bSet\s+doGripper\b", code, re.I):
            f.add("grip_on")
        if re.search(r"\bReset\s+doGripper\b", code, re.I):
            f.add("grip_off")
        if re.search(r"\bSet\s+doToolLock\b", code, re.I):
            f.add("tool_lock")
        if re.search(r"\bReset\s+doToolLock\b", code, re.I):
            f.add("tool_unlock")
        if re.search(r"\bSet\s+doGlue\b", code, re.I):
            f.add("glue_on")
        if re.search(r"\bReset\s+doGlue\b", code, re.I):
            f.add("glue_off")
        if re.search(r"\bSet\s+doWeld\b", code, re.I):
            f.add("weld_on")
        if re.search(r"\bReset\s+doWeld\b", code, re.I):
            f.add("weld_off")

        # 连续轨迹：MoveL / MoveC
        if re.search(r"\bMove[LC]\s", code):
            f.add("traverse")
        if re.search(r"\bMove[JLC]\s", code):
            f.add("target_motion")

        # 过渡点：Offs() 且引用对应工作点
        if "Offs(" in code:
            if "pPick" in code or "pGlueS" in code or "pWeldS" in code:
                f.add("above_a")
            if "pPlace" in code:
                f.add("above_b")
            if "pTool" in code:
                f.add("above_tool")

        if re.search(r"\bWaitTime\s+", code):
            f.add("timer")
        if re.search(r"WaitDI\s+\w+", code, re.I):
            f.add("feedback")
        return f

    def _logic(self, rep: Report, clean: str,
               action: str = "pick_place") -> None:
        spec = get_logic(action)
        found = self._detect(clean)

        # 6.1 坐标系声明（RAPID 必备，与工艺无关）
        coord = ("tooldata" in clean) and ("wobjdata" in clean)
        rep.add(
            "坐标系/工具声明",
            coord,
            "检测到 tooldata 与 wobjdata 声明" if coord
            else "缺少坐标系/工具数据声明",
            suggestion="建议声明 tooldata tool1 与 wobjdata wobj1"
            if not coord else None,
        )

        # 6.2 按动作逐条检查必备特征
        for feat in required_features(action):
            ok = feat in found
            label = FEATURE_LABELS.get(feat, feat)
            rep.add(
                "%s（%s必备）" % (label, spec["name"]),
                ok,
                "已实现「%s」" % label if ok
                else "缺少「%s」—— %s" % (label, spec["desc"]),
                suggestion=FEATURE_HINTS.get(feat) if not ok else None,
            )

        # 6.3 超时保护：仅针对「作业确认反馈」，不针对等启动信号
        #     WaitDI diStart 是等上位机发启动，本来就该一直等，不该要求超时；
        #     而 WaitDI diGripOK 等抓取确认若无限等，会永久卡死产线。
        fb_waits = [l for l in clean.splitlines()
                    if re.search(r"WaitDI\s+(?!diStart)\w+", l, re.I)
                    and "diStart" not in l]
        if fb_waits:
            timeout = all(("\\MaxTime" in l or "\\maxtime" in l)
                          for l in fb_waits)
            rep.add(
                "等待反馈的超时保护",
                timeout,
                "作业确认 WaitDI 均带 \\MaxTime 超时保护" if timeout
                else "作业确认 WaitDI 未设超时，可能永久阻塞",
                suggestion="建议 WaitDI diGripOK,1\\MaxTime:=2\\TimeFlag:=bTO"
                if not timeout else None,
            )
