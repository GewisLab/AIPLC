"""
发那科 TP 校验器（.LS）

校验项（语法）：
  1. 行号连续（主程序 1..N 连续无缺号/重复；LBL 标签区单独编号）
  2. 运动指令格式 J/L/C P[n]（带 % 或 mm/sec 与 FINE/CNT）
  3. END 存在
  4. LBL 跳转目标存在（LBL[99] 与 WAIT ... TIMEOUT, LBL[99] 配对）
  5. 禁止其它语言语法混入（MoveJ / PTP / $OUT / robtarget 等）

逻辑完整性（机器人通用）：
  - 载荷声明（PAYLOAD[1]）
  - 抓取确认反馈（WAIT DI[2]=ON）
  - 超时保护（TIMEOUT, LBL[99]）
  - 过渡点三段结构（A上方 / B上方 注释与 P[2]/P[4] 抬升点）
"""

from __future__ import annotations

import re

from .base import Validator, Report
from .logic_spec import (get_logic, required_features,
                         FEATURE_LABELS, FEATURE_HINTS)

_FOREIGN = (
    "MoveJ", "MoveL", "MoveC", "robtarget", "Offs(",
    "PTP", "LIN", "CIRC", "$OUT", "$IN", "E6POS", "C_PTP",
    "MOVJ", "MOVL", "DOUT", "TIMER",
    "R_TRIG", "tooldata",
)


def _strip_comment(line: str) -> str:
    return line.split("!", 1)[0].rstrip()


def _line_no(text: str) -> list[tuple[int, str]]:
    out = []
    for raw in text.splitlines():
        m = re.match(r"^\s*(\d+)\s*:\s*(.*)$", raw)
        if m:
            out.append((int(m.group(1)), m.group(2)))
    return out


class TPValidator(Validator):
    brand_id = "tp"
    category = "robot"
    whitelist = (
        "J", "L", "C", "PAYLOAD", "DO", "DI", "WAIT", "TIMEOUT", "LBL",
        "JMP", "END", "FINE", "CNT", "mm/sec", "ON", "OFF", "SEC",
    )

    def coverage_count(self) -> int:
        return len(self.whitelist)

    def validate(self, code: str, action: str = "pick_place",
                 **kwargs) -> Report:
        rep = Report(self.brand_id, self.category)
        numbered = _line_no(code)

        # 1. 行号连续（主程序段）
        label_lines = [n for n, c in numbered if "LBL[" in c]
        label_no = min(label_lines) if label_lines else 10 ** 9
        main_nums = [n for n, _ in numbered if n < label_no]
        continuous = main_nums == list(range(1, len(main_nums) + 1))
        rep.add(
            "行号连续",
            continuous,
            f"主程序行号 1..{len(main_nums)} 连续无缺号" if continuous
            else f"主程序行号不连续：{main_nums[:10]}",
            suggestion="TP 程序主程序行号应从 1 起连续编号" if not continuous else None,
        )

        # 2. 运动指令格式
        #    ⚠️ 原实现要求 J 与 L 必须同时存在，但「移动」工艺只有 J、
        #    「取件」也可以没有 L，强制同时出现会误判正确程序。
        #    改为：出现了运动指令就必须带合法速度与 FINE/CNT 终止方式。
        motion = [c for _, c in numbered
                  if re.match(r"\s*[JLC]\s+P\[\d+", c)]
        bad_motion = [c.strip()[:44] for c in motion
                      if not re.search(r"(\d+%|\d+mm/sec)", c)
                      or not re.search(r"(FINE|CNT\d*)\s*;", c)]
        fmt_ok = len(motion) > 0 and not bad_motion
        rep.add(
            "运动指令格式",
            fmt_ok,
            f"{len(motion)} 条运动指令均带速度与 FINE/CNT 终止" if fmt_ok
            else ("未找到运动指令" if not motion
                  else f"格式不合规：{bad_motion[:2]}"),
            suggestion="运动指令应写作 J P[1] 100% FINE / L P[3] 200mm/sec FINE"
            if not fmt_ok else None,
        )

        # 3. END 存在
        has_end = any(c.strip().startswith("END") for _, c in numbered)
        rep.add(
            "END 终止符",
            has_end,
            "程序含 END 终止行" if has_end else "缺少 END 终止行",
            suggestion="TP 程序须以 END 结束" if not has_end else None,
        )

        # 4. LBL 跳转目标
        #    只有存在 TIMEOUT 跳转时才要求 LBL 配对。
        #    涂胶/焊接/换刀/移动工艺没有抓取等待，本来就不该有 LBL[99]，
        #    原来无条件要求配对会把这些工艺判成不合格。
        lbl99 = "LBL[99]" in code
        timeout_jump = bool(
            re.search(r"WAIT\s+DI\[\d+\]=ON\s+TIMEOUT,\s*LBL\[\d+\]", code))
        if timeout_jump:
            ok = lbl99
            rep.add(
                "LBL 跳转目标",
                ok,
                "LBL[99] 标签与 WAIT...TIMEOUT, LBL[99] 配对" if ok
                else "有 TIMEOUT 跳转但缺少对应 LBL 标签",
                suggestion="超时分支需有 LBL[99] 标签"
                if not ok else None,
            )
        else:
            rep.add(
                "LBL 跳转目标",
                True,
                "本工艺无超时跳转分支，不涉及 LBL 配对",
                severity="warn",
            )

        # 5. 语言纯净
        foreign = [t for t in _FOREIGN if t in code]
        rep.add(
            "语言纯净性",
            len(foreign) == 0,
            "未发现其它语言语法混入" if not foreign else f"混入：{foreign[:3]}",
            suggestion="TP 程序不得含 MoveJ/PTP/$OUT 等其它语言指令"
            if foreign else None,
        )

        # 6. 逻辑完整性
        self._logic(rep, code, action)
        return rep

    def _logic(self, rep: Report, code: str,
               action: str = "pick_place") -> None:
        spec = get_logic(action)
        found = self._detect(code)

        # 载荷声明（TP 必备，与工艺无关）
        payload = "PAYLOAD[1]" in code
        rep.add(
            "载荷声明",
            payload,
            "检测到 PAYLOAD[1] 载荷声明" if payload else "缺少 PAYLOAD 声明",
            suggestion="建议 PAYLOAD[1] 声明负载以匹配末端重量" if not payload else None,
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
    # 特征检测：TP 写法
    # ------------------------------------------------------------
    @staticmethod
    def _detect(code: str) -> set:
        """
        扫描 TP 程序，返回已实现的语义特征。

        ⚠️ 原实现硬编码 WAIT DI[n]=ON + A上方/B上方，
        只对搬运成立；涂胶/焊接/换刀不用夹爪，会被误判。
        """
        f = set()
        on = set(int(m) for m in re.findall(r"DO\[(\d+)\]\s*=\s*ON", code))
        off = set(int(m) for m in re.findall(r"DO\[(\d+)\]\s*=\s*OFF", code))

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

        if re.search(r"(?m)^\s*\d+:\s*[LC]\s", code):
            f.add("traverse")
        if re.search(r"(?m)^\s*\d+:\s*[JLC]\s", code):
            f.add("target_motion")

        # 过渡点：名称里带「上方」
        if "A上方" in code or "起点上方" in code or "上方" in code:
            if "A上方" in code or "起点上方" in code:
                f.add("above_a")
            if "B上方" in code or "终点上方" in code:
                f.add("above_b")
            if "换刀位上方" in code:
                f.add("above_tool")

        if re.search(r"WAIT\s+[\d.]+\(sec\)", code):
            f.add("timer")
        if re.search(r"WAIT\s+DI\[\d+\]=ON", code):
            f.add("feedback")
        return f
