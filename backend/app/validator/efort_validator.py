"""
埃夫特 ESTAR 校验器

校验项（语法）：
  1. 运动指令格式 MOVJ/MOVL P=n V=.. BL=.. VBL=..
  2. IO 格式 DOUT DO=n VALUE=0/1
  3. 延时格式 TIMER T=..
  4. 点位序号 1~1019
  5. END 存在
  6. 禁止其它语言语法混入（MoveJ / J P[ / PTP / $OUT 等）

逻辑完整性（按动作，见 logic_spec.py）：
  - 取放/搬运：夹爪闭合+松开、A/B 上方过渡点、保压
  - 取件：夹爪闭合、A 上方过渡点
  - 放件：夹爪松开、B 上方过渡点
  - 涂胶：出胶/停胶（DO4）、连续轨迹、起点上方过渡
  - 换刀：工具松开/锁紧、换刀位上方过渡
  - 焊接：起弧/收弧（DO5）、连续轨迹
  - 移动：目标点运动
  ⚠️ 不再对所有工艺强求「夹爪 + A上方/B上方」——
     那只是搬运的要求，拿去卡涂胶会误判（2026-10-29 修正）
"""

from __future__ import annotations

import re

from .base import Validator, Report
from .logic_spec import (get_logic, required_features,
                         FEATURE_LABELS, FEATURE_HINTS)

_FOREIGN = (
    "MoveJ", "MoveL", "MoveC", "robtarget", "Offs(",
    "PTP", "LIN", "CIRC", "$OUT", "$IN", "E6POS", "C_PTP",
    "J P[", "L P[", "DO[", "DI[", "PAYLOAD", "LBL[",
    "R_TRIG", "tooldata",
)

_P_RANGE = (1, 1019)

# 换刀快换盘锁紧/松开的 DO 通道（与夹爪 DO=1 区分）
_TOOL_CH = 6


def _strip_comment(line: str) -> str:
    return line.split(";", 1)[0].rstrip()


class EFORTValidator(Validator):
    brand_id = "efort"
    category = "robot"
    whitelist = (
        "MOVJ", "MOVL", "MOVC", "P", "V", "BL", "VBL",
        "DOUT", "DO", "VALUE", "TIMER", "T", "END",
    )

    def coverage_count(self) -> int:
        return len(self.whitelist)

    def validate(self, code: str, lift_mm: int = None,
                 action: str = "pick_place", **kwargs) -> Report:
        rep = Report(self.brand_id, self.category)

        # 1. 运动指令格式（只校验「用到的指令」是否合法，不强制必须同时出现）
        #    ⚠️ 原实现要求 MOVJ 与 MOVL 必须同时存在——
        #    但「移动」工艺只有 MOVJ、「取件」可以没有 MOVL，
        #    强制同时出现会误判正确程序。现在改为：出现了就必须格式合法。
        motion_lines = [l for l in code.splitlines()
                        if l.strip().startswith(("MOVJ", "MOVL", "MOVC"))]
        bad_motion = []
        pat = r"^(MOVJ|MOVL|MOVC)\s+P=\d+\s+V=\d+\s+BL=\d+\s+VBL=\d+"
        for l in motion_lines:
            if not re.match(pat, l.split(";")[0].strip()):
                bad_motion.append(l.split(";")[0].strip()[:40])
        has_motion = len(motion_lines) > 0
        ok_motion = has_motion and not bad_motion
        rep.add(
            "运动指令格式",
            ok_motion,
            f"{len(motion_lines)} 条运动指令均带 V=/BL=/VBL= 参数" if ok_motion
            else ("未找到任何运动指令" if not has_motion
                  else f"格式不合规：{bad_motion[:2]}"),
            suggestion="运动指令应写作 MOVJ P=1 V=100 BL=0 VBL=0"
            if not ok_motion else None,
        )

        # 2. DOUT 格式（校验所有 DOUT 行的格式合法性，不强制夹爪开合都出现）
        dout_lines = [l.split(";")[0].strip() for l in code.splitlines()
                      if "DOUT" in l.split(";")[0]]
        bad_dout = [l[:40] for l in dout_lines
                    if not re.search(r"DOUT\s+DO=\d+\s+VALUE=[01]\b", l)]
        ok_dout = not bad_dout
        rep.add(
            "IO 指令格式",
            ok_dout,
            (f"{len(dout_lines)} 条 DOUT 指令格式合法" if dout_lines
             else "本工艺未使用 DOUT（纯点位运动属正常）") if ok_dout
            else f"DOUT 格式不合规：{bad_dout[:2]}",
            suggestion="DOUT 应写作 DOUT DO=1 VALUE=1" if not ok_dout else None,
        )

        # 3. TIMER 格式（若使用）
        timer_lines = [l.split(";")[0].strip() for l in code.splitlines()
                       if "TIMER" in l.split(";")[0]]
        bad_timer = [l[:40] for l in timer_lines
                     if not re.search(r"TIMER\s+T=\d+", l)]
        ok_timer_fmt = not bad_timer
        rep.add(
            "延时指令格式",
            ok_timer_fmt,
            (f"{len(timer_lines)} 条 TIMER 格式合法" if timer_lines
             else "本工艺未使用 TIMER") if ok_timer_fmt
            else f"TIMER 格式不合规：{bad_timer[:2]}",
            suggestion="保压/等待应写作 TIMER T=500" if not ok_timer_fmt else None,
        )

        # 4. 点位序号范围
        oob = []
        for m in re.finditer(r"P=(\d+)", code):
            n = int(m.group(1))
            if not (_P_RANGE[0] <= n <= _P_RANGE[1]):
                oob.append(n)
        rep.add(
            "点位序号范围",
            len(oob) == 0,
            f"点位序号均在 {_P_RANGE[0]}~{_P_RANGE[1]} 内" if not oob
            else f"点位超范围：{oob[:4]}",
            suggestion=f"埃夫特点位编号应落在 {_P_RANGE[0]}~{_P_RANGE[1]}"
            if oob else None,
        )

        # 5. END 存在
        has_end = bool(re.search(r"(?m)^\s*END\s*$", code))
        rep.add(
            "END 终止符",
            has_end,
            "程序含 END 终止行" if has_end else "缺少 END 终止行",
            suggestion="埃夫特程序须以 END 结束" if not has_end else None,
        )

        # 6. 语言纯净
        foreign = [t for t in _FOREIGN if t in code]
        rep.add(
            "语言纯净性",
            len(foreign) == 0,
            "未发现其它语言语法混入" if not foreign else f"混入：{foreign[:3]}",
            suggestion="埃夫特程序不得含 MoveJ/J P[]/PTP 等其它语言指令"
            if foreign else None,
        )

        # 7. 逻辑完整性（按动作查必备特征，不再一律套搬运规则）
        self._logic(rep, code, lift_mm, action)
        return rep

    # ------------------------------------------------------------
    # 特征检测：把「语义特征」映射到埃夫特的具体写法
    # ------------------------------------------------------------
    @staticmethod
    def _detect(code: str) -> set:
        """
        扫描程序，返回已实现的语义特征集合。

        【为什么单独抽出来】
        原 _logic 用固定字符串（"DOUT DO=1 VALUE=1" and "DOUT DO=1 VALUE=0"）
        判断夹爪，既把「夹爪开合必须同时存在」写死，又把 IO 通道号钉死。
        现在统一按语义识别，涂胶查 DO4、焊接查 DO5、换刀查工具锁紧，
        各工艺各查各的，不再互相误伤。
        """
        f = set()
        # --- 夹爪 / 工具：按通道语义识别，不限定必须是 DO=1 ---
        do_on = set(int(m) for m in re.findall(
            r"DOUT\s+DO=(\d+)\s+VALUE=1", code))
        do_off = set(int(m) for m in re.findall(
            r"DOUT\s+DO=(\d+)\s+VALUE=0", code))

        if 1 in do_on:
            f.add("grip_on")
        if 1 in do_off:
            f.add("grip_off")
        # 换刀快换盘用专用通道（DO=6）：锁紧=1 / 松开=0
        if _TOOL_CH in do_on:
            f.add("tool_lock")
        if _TOOL_CH in do_off:
            f.add("tool_unlock")
        if 4 in do_on:
            f.add("glue_on")
        if 4 in do_off:
            f.add("glue_off")
        if 5 in do_on:
            f.add("weld_on")
        if 5 in do_off:
            f.add("weld_off")

        # --- 连续轨迹：MOVL / MOVC（区别于纯点位 MOVJ）---
        if re.search(r"(?m)^\s*MOV[LC]\s+P=", code):
            f.add("traverse")
        # 目标点运动：存在任一运动指令
        if re.search(r"(?m)^\s*MOV[JLC]\s+P=", code):
            f.add("target_motion")
        # 过渡点：注释里出现「上方」即可（各工艺的过渡点都写成 xxx上方）
        if "上方" in code:
            if "A上方" in code or "起点上方" in code:
                f.add("above_a")
            if "B上方" in code or "终点上方" in code:
                f.add("above_b")
            if "换刀位上方" in code:
                f.add("above_tool")
        # 延时
        if re.search(r"\bTIMER\s+T=\d+", code):
            f.add("timer")
        # 反馈
        if re.search(r"\bWAIT\s+DI=\d+", code):
            f.add("feedback")
        return f

    def _logic(self, rep: Report, code: str, lift_mm: int,
               action: str = "pick_place") -> None:
        spec = get_logic(action)
        found = self._detect(code)

        # 7.1 逐条检查该动作的必备特征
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

        # 7.2 点位参考表：抬升高度是否在表中体现
        #     ⚠️ 「移动」是纯点位运动，没有过渡点也用不到抬升高度，
        #     强制要求抬升推导属于误判，这里直接跳过该项。
        if action == "move":
            rep.add(
                "点位参考表（抬升 Z 推导）",
                True,
                "纯点位移动工艺无过渡点，不涉及抬升高度",
                severity="warn",
            )
        elif lift_mm is not None:
            tok = str(int(lift_mm))
            ok = bool(re.search(r"\+ ?" + re.escape(tok) + r"\s*mm", code))
            rep.add(
                "点位参考表（抬升 Z 推导）",
                ok,
                "参考表标注了「工作点.Z + %s mm」" % tok if ok
                else "参考表未说明过渡点抬升高度推导",
                suggestion="建议在参考表标注过渡点 Z = 工作点.Z + 抬升高度"
                if not ok else None,
            )
        else:
            rep.add(
                "点位参考表（抬升 Z 推导）",
                "P=" in code,
                "检测到点位引用与参考表" if "P=" in code else "未检测到点位引用",
                severity="warn",
            )
