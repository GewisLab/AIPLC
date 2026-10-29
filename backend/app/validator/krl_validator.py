"""
库卡 KRL 校验器（.SRC 逻辑 + .DAT 点位）

校验项（语法）：
  1. DEF / END 配对（.SRC 顶层程序）
  2. .SRC 引用的点位（PTP/LIN/CIRC Xxx）必须在 .DAT 中定义（E6POS Xxx）
  3. 禁止其它语言语法混入（MoveJ / J P[ / robtarget / Offs( 等）
  4. 运动指令格式 PTP/LIN/CIRC <点> Vel=.. (BL/C_PTP)

逻辑完整性（机器人通用）：
  - 坐标系声明（$TOOL / $BASE）
  - 抓取确认反馈（WAIT FOR $IN[n]）
  - 过渡点结构（XA_above / XB_above）
"""

from __future__ import annotations

import re

from .base import Validator, Report
from .logic_spec import (get_logic, required_features,
                         FEATURE_LABELS, FEATURE_HINTS)

_FOREIGN = (
    "MoveJ", "MoveL", "MoveC", "robtarget", "Offs(",
    "J P[", "L P[", "DO[", "DI[", "PAYLOAD", "LBL[",
    "MOVJ", "MOVL", "DOUT", "TIMER",
    "RAPID", "MODULE", "ENDPROC",
)


def _strip_comment(line: str) -> str:
    return line.split(";", 1)[0].rstrip()


class KRLValidator(Validator):
    brand_id = "krl"
    category = "robot"
    whitelist = (
        "DEF", "DEFDAT", "END", "ENDDAT", "PTP", "LIN", "CIRC",
        "VEL", "ACC", "DEFAULT", "C_PTP", "C_DIS", "C_VEL",
        "WAIT", "FOR", "SEC", "WHILE", "ENDWHILE", "IF", "THEN", "ENDIF",
        "BAS", "GLOBAL", "E6POS", "TOOL_DATA", "BASE_DATA",
        "$TOOL", "$BASE", "$OUT", "$IN", "WAIT FOR",
    )

    def coverage_count(self) -> int:
        return len(self.whitelist)

    def validate(self, code: str, dat: str = None,
                 action: str = "pick_place", **kwargs) -> Report:
        rep = Report(self.brand_id, self.category)
        src_lines = [_strip_comment(l).strip() for l in code.splitlines()]
        src = "\n".join(l for l in src_lines if l)

        # 1. DEF / END 配对
        defs = len(re.findall(r"\bDEF\s+\w+\s*\(", src))
        ends = len([l for l in src_lines if re.match(r"^END\s*$", l)])
        rep.add(
            "DEF/END 配对",
            defs == ends and defs >= 1,
            f"DEF/END 配对正确（{defs} 程序 / {ends} END）" if defs == ends and defs >= 1
            else f"DEF/END 不配对（{defs} 程序 / {ends} END）",
            suggestion="每个 DEF 程序须以独立 END 结束" if defs != ends else None,
        )

        # 2. .SRC 引用点位必须在 .DAT 定义
        if dat is not None:
            referenced = set(re.findall(r"\b(?:PTP|LIN|CIRC)\s+(X\w+)", src))
            defined = set(re.findall(r"\bE6POS\s+(X\w+)", dat))
            missing = sorted(referenced - defined)
            rep.add(
                "点位定义完整性",
                len(missing) == 0,
                "SRC 引用的点位均在 DAT 中定义" if not missing
                else f"DAT 中缺失点位：{missing}",
                suggestion="请在 .DAT 中用 E6POS 定义所有被引用的点位"
                if missing else None,
            )
        else:
            rep.add(
                "点位定义完整性",
                True,
                "未提供 .DAT，跳过点位定义检查",
                severity="warn",
            )

        # 3. 其它语言语法纯净
        foreign = [t for t in _FOREIGN if t in code]
        rep.add(
            "语言纯净性",
            len(foreign) == 0,
            "未发现其它语言语法混入" if not foreign else f"混入：{foreign[:3]}",
            suggestion="KRL 程序不得含 MoveJ/J P[]/robtarget 等其它语言指令"
            if foreign else None,
        )

        # 4. 运动指令格式
        bad_motion = []
        for l in src_lines:
            m = re.match(r"^(PTP|LIN|CIRC)\s+(\w+)", l)
            if m and "Vel=" not in l and "C_PTP" not in l and "DEFAULT" not in l:
                bad_motion.append(l)
        rep.add(
            "运动指令格式",
            len(bad_motion) == 0,
            "运动指令均含 Vel=/转弯区参数" if not bad_motion
            else f"运动指令缺速度参数：{bad_motion[:3]}",
            suggestion="PTP/LIN 应带 Vel=.. 与 C_PTP/C_DIS 或 fine" if bad_motion else None,
        )

        # 5. 逻辑完整性
        self._logic(rep, src, dat, action)
        return rep

    def _logic(self, rep: Report, src: str, dat: str,
               action: str = "pick_place") -> None:
        spec = get_logic(action)
        found = self._detect(src)

        # 坐标系声明（KRL 必备，与工艺无关）
        coord = ("$TOOL" in src) and ("$BASE" in src)
        rep.add(
            "坐标系声明",
            coord,
            "检测到 $TOOL 与 $BASE 坐标系声明" if coord
            else "缺少 $TOOL/$BASE 坐标系声明",
            suggestion="建议 $TOOL = TOOL_DATA[1]; $BASE = BASE_DATA[1]"
            if not coord else None,
        )

        # 按动作逐条检查必备特征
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

    # ------------------------------------------------------------
    # 特征检测：KRL 写法
    # ------------------------------------------------------------
    @staticmethod
    def _detect(src: str) -> set:
        """
        扫描 KRL .SRC，返回已实现的语义特征。

        ⚠️ 原实现硬编码 WAIT FOR $IN[n] + XA_above/XB_above，
        只对搬运成立；涂胶/焊接/换刀不用这些，会被误判。
        """
        f = set()
        # IO：$OUT[1]=夹爪，$OUT[4]=涂胶，$OUT[5]=焊枪，$OUT[6]=快换盘
        on = set(int(m) for m in re.findall(r"\$OUT\[(\d+)\]\s*=\s*TRUE", src))
        off = set(int(m) for m in re.findall(r"\$OUT\[(\d+)\]\s*=\s*FALSE", src))

        if 1 in on:
            f.add("grip_on")
        if 1 in off:
            f.add("grip_off")
        if 6 in on:
            f.add("tool_lock")
        if 6 in off:
            f.add("tool_unlock")
        if 4 in on:
            f.add("glue_on")
        if 4 in off:
            f.add("glue_off")
        if 5 in on:
            f.add("weld_on")
        if 5 in off:
            f.add("weld_off")

        if re.search(r"(?m)^\s*(LIN|CIRC)\s", src):
            f.add("traverse")
        if re.search(r"(?m)^\s*(PTP|LIN|CIRC)\s", src):
            f.add("target_motion")

        # 过渡点：由点位命名体现（XA_above / XB_above / XT_above 等）
        if re.search(r"XA_above|XGlueS_above|XWeldS_above|XHome", src):
            pass
        if "_above" in src:
            # 具体哪一侧的过渡点由第 2 个字符区分：A→取料、B→放料、T→换刀
            if re.search(r"XA_above", src):
                f.add("above_a")
            if re.search(r"XB_above", src):
                f.add("above_b")
            if re.search(r"XT_above", src):
                f.add("above_tool")
            # 涂胶/焊接的起点上方复用 A 侧命名
            if re.search(r"Glue|Weld", src) and re.search(r"_above", src):
                f.add("above_a")

        if re.search(r"WAIT\s+SEC\s+[\d.]+", src):
            f.add("timer")
        if re.search(r"WAIT\s+FOR\s+\$IN\[\d+\]", src):
            f.add("feedback")
        return f
