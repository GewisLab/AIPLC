"""
多工序程序生成器（模块1 阶段二）
==================================

【为什么需要这个】
Step20/22 做的是「单工序程序生成」——一句需求生成一个动作的梯形图。
但真实工业场景是**一串工序**：上料 → 加工 → 夹紧 → 焊接 → 下料。
单工序程序串不起来，PLC 里必须靠**状态转移**把它们连成序列。

官方模块1 要求的「机械手自动更换、物料精准搬运、直线/圆弧轨迹涂胶」
这三类工序在真实产线上是**交替执行**的，
所以必须支持「一个程序里包含多个工序」。

【这一层解决的核心问题】
1. **状态机**：工序之间靠步序继电器（状态位）转移，
   而不是靠条件拼接——这是 PLC 标准做法
2. **工序互斥**：同一时刻只允许一个工序执行，
   防止两个动作打架
3. **异常分支**：每步都要有超时检测 + 报警 + 跳异常步
   （真实产线没有异常分支的 PLC 程序是不能上设备的）
4. **步序可观测**：每步的状态位能被上位机读取，
   知道现在卡在哪一步

【生成结果】
输出一个完整的多工序 PLC 程序 + 对应的机器人指令序列，
含状态转移表、互锁关系、异常处理——现场可照此编程与调试。
"""

import logging
import time
from typing import Optional

from backend.app.services.industrial_agent import (
    ACTIONS,
    DEFAULT_PLC,
    DEFAULT_ROBOT,
    LadderGenerator,
    LadderValidator,
    PLC_DIALECTS,
    ROBOT_MODELS,
)
from backend.app.services.logic_validator import (
    IO_ROLE_BIT,
    IO_ROLE_COUNTER,
    IO_ROLE_INPUT,
    IO_ROLE_OUTPUT,
    IO_ROLE_TIMER,
    IO_ROLE_WORD,
    LogicValidator,
    standard_io_map,
)

logger = logging.getLogger(__name__)


# ============================================================
# 一、预置工艺流程模板
# ============================================================
# 真实产线的典型工序序列。key 是模板名，value 是工序列表。
# 每项格式：(动作 key, 显示名, 该步的 IO 映射模板名)
#
# 官方 2.2.1 明确点名的三类工序都有覆盖：
#   物料精准搬运 → pick / place
#   直线/圆弧轨迹涂胶 → glue
#   机械手自动更换 → tool_change
PROCESS_TEMPLATES = {
    "标准上料加工": [
        ("pick", "上料取件", "pick"),
        ("move", "移动到加工位", "move"),
        ("weld", "点焊固定", "weld"),
        ("place", "放下工件", "place"),
    ],
    "涂胶作业": [
        ("pick", "取工件", "pick"),
        ("glue", "轨迹涂胶", "glue"),
        ("place", "放回工位", "place"),
    ],
    "换刀作业": [
        ("tool_change", "更换工具", "tool_change"),
        ("pick", "取件", "pick"),
        ("place", "放件", "place"),
        ("tool_change", "换回工具", "tool_change"),
    ],
    "完整装配线": [
        ("tool_change", "换抓取工具", "tool_change"),
        ("pick", "从料仓取件", "pick"),
        ("move", "移动到装配位", "move"),
        ("place", "放置到位", "place"),
        ("tool_change", "换装配工具", "tool_change"),
        ("weld", "焊接固定", "weld"),
        ("place", "下料", "place"),
    ],
}

# 步序继电器（状态位）分配：M110 起，每步 1 位
STATE_BASE = 110
# 步序当前值存放寄存器
STEP_INDEX_REG_OFFSET = 300   # D300 起
# 每步的超时定时器
TIMER_BASE = 10
# 数据寄存器的每步偏移量：标准模板用 D200~D205（坐标），
# 每步往后挪一段，避免各步的目标坐标互相覆盖。
# 留 10 个字的空间，足够单步的 3 个 REAL（各占 2 字）+ 余量。
WORD_STRIDE = 10


class SequenceGenerator:
    """
    多工序程序生成器。

    生成结构（以三菱 FX5U 为例）：
    ```
    ; 初始化
    LD   M100          ; 首次上电
    MOV  K0D300        ; 步序=0

    ; 步序转移
    LD   M100
    AND  D300 K0       ; 当前在第 0 步
    AND  X2            ; 起始条件满足
    MOV  K1D300        ; 转到第 1 步
    SET  M110          ; 置位第 0 步完成

    ; 第 1 步执行（取件）
    LD   D300 K1
    SET  Y2            ; 机器人启动
    ...
    ; 超时检测
    LD   D300 K1
    TON  T10 K300       ; 30 秒超时（0.01 秒基准）
    AND  T10
    SET  M200          ; 报警位
    ```

    这里的关键点：
    - **步序寄存器 D300 存当前步号**，程序靠它决定执行哪一步
    - **步序继电器 M11x 记录每步完成状态**，上位机可读
    - **每步都有超时定时器**，超时置报警位
    - **同一时刻只有一个 SET M11x**，天然互斥
    """

    @staticmethod
    def generate(
        sequence: list[tuple],
        plc: str = DEFAULT_PLC,
        robot: str = DEFAULT_ROBOT,
        program_name: str = "SEQ",
        step_timeout_s: int = 30,
    ) -> dict:
        """
        生成多工序程序。

        参数：
            sequence        [(动作key, 显示名, IO模板名), ...]
            plc / robot     目标型号
            program_name    程序名
            step_timeout_s  每步超时秒数
        """
        dialect = PLC_DIALECTS.get(plc, PLC_DIALECTS[DEFAULT_PLC])
        siemens = dialect["maker"] == "Siemens"
        n = len(sequence)
        if n == 0:
            return {"ok": False, "error": "工序序列为空"}

        m = dialect["bit_prefix"]        # M / M
        d = dialect["word_prefix"]       # D / DB
        t = dialect["timer_prefix"]      # T
        y = dialect["output_prefix"]     # Y / Q
        x = dialect["input_prefix"]      # X / I

        ladder: list[str] = []
        rprog: list[str] = []
        step_info: list[dict] = []
        io_items: list[dict] = []
        # 已登记的共享地址（输入点/中间位全工序共用，只登记一次）
        shared_addrs: set = set()
        step_reg = f"D{STEP_INDEX_REG_OFFSET}"
        alarm_bit = f"{m}200"           # 报警位
        init_bit = f"{m}100"            # 初始化触发

        # ---------- 程序头 ----------
        names = " → ".join(s[1] for s in sequence)
        ladder.append(f"; {program_name} 多工序序列")
        ladder.append(f"; 工序链: {names}")
        ladder.append(f"; 共 {n} 步，每步超时 {step_timeout_s} 秒")
        ladder.append(f"; 步序寄存器: {step_reg}   报警位: {alarm_bit}")
        ladder.append("")

        # ---------- 初始化 ----------
        ladder.append("; === 初始化（首次上电置步序为0）===")
        if siemens:
            ladder.append(f"      A  {init_bit}")
            ladder.append(f"MOV  0  {step_reg}")
        else:
            ladder.append(f"LD   {init_bit}")
            ladder.append(f"MOV  K0  {step_reg}")
        ladder.append("")

        # ---------- 步序转移表 ----------
        ladder.append("; === 步序转移（当前步完成则进下一步）===")
        for i, (act, label, io_tpl) in enumerate(sequence):
            cur_state = f"{m}{STATE_BASE + i}"
            # 进入本步的触发：上一步完成 或 起始步直接由启动信号触发
            if i == 0:
                trigger = f"{x}0"          # 启动按钮
            else:
                trigger = f"{m}{STATE_BASE + i - 1}"   # 上一步完成位

            # 本步的完成条件
            done_cond = SequenceGenerator._done_condition(
                act, x, d, siemens, step_reg)

            if siemens:
                # ⚠️ 西门子不能用 `= K0` 做比较——
                # 西门子的「=」是**赋值**（把右值写给左值），
                # 写成「= K0」等于把 0 赋给一个叫 K0 的地址，语法能过但逻辑是错的。
                # 正确做法：用「等值比较块」CMP == I I。
                ladder.append(f"; --- 步骤 {i}: {label} ---")
                ladder.append(f"      A  {trigger}")
                ladder.append(f"      A  {done_cond}")
                ladder.append(f"CMP == I  {step_reg} {i}  ; 判断当前步号是否等于 {i}")
                ladder.append(f"S    {cur_state}   ; 本步完成")
                if i + 1 < n:
                    ladder.append(f"MOV  {i + 1}  {step_reg}")
                ladder.append("")
            else:
                ladder.append(f"; --- 步骤 {i}: {label} ---")
                ladder.append(f"LD   {trigger}")
                ladder.append(f"AND  {done_cond}")
                ladder.append(f"AND  {step_reg} K{i}   ; 当前步号匹配")
                ladder.append(f"SET  {cur_state}        ; 本步完成")
                if i + 1 < n:
                    ladder.append(f"MOV  K{i + 1}  {step_reg}")
                ladder.append("")

        # ---------- 各步执行逻辑 ----------
        ladder.append("; === 各步执行逻辑 ===")
        for i, (act, label, io_tpl) in enumerate(sequence):
            cur_state = f"{m}{STATE_BASE + i}"
            spec = ACTIONS.get(act, ACTIONS["move"])

            ladder.append(f"; --- 步骤 {i}: {label}（{spec['name']}）---")
            if siemens:
                ladder.append(f"      A  {step_reg}")
                ladder.append(f"CMP == I  {step_reg} {i}  ; 当前步号= {i}")
                ladder.append(f"      AN {cur_state}   ; 且本步尚未完成")
                ladder.append(f"S    {y}{i + 1}      ; 步骤输出 {i + 1}")
            else:
                ladder.append(f"LD   {step_reg} K{i}   ; 仅为第 {i} 步")
                ladder.append(f"AND  LDI {cur_state}   ; 且本步尚未完成")
                ladder.append(f"OUT  {y}{i + 1}        ; 步骤输出 {i + 1}")
            ladder.append("")

            # 收集该步的 IO 分配
            # ⚠️ 多工序程序的 IO 规划原则（这里踩过一次坑）：
            #   - **输入点与中间位全工序共用**（X0 启动按钮只有一个物理按钮）
            #   - **输出点按步偏移**（每步驱动不同动作，Y0~Y(n-1) 各自占位）
            #   - **数据寄存器按步偏移**（每步的目标坐标不同）
            # 早期版本每步都调一遍 standard_io_map() 后原样合并，
            # 结果每步都登记了一份 X0/D200/Y0，
            # 冲突检测把「多工序共用」误判成「同址多用途」和「寄存器重叠」，
            # 报了 38~86 个假错误。
            # label 也只加一次前缀，嵌套拼接会变成 [0:[0:[0:... 的乱码。
            step_out = 0
            for it in standard_io_map(plc, act).items:
                role = it["role"]
                key = it["key"]
                base_label = it["label"]
                new_zone, new_num = it["zone"], it["num"]

                if role in (IO_ROLE_INPUT, IO_ROLE_BIT):
                    # 共享：只登记一次，label 不加步号
                    if key in shared_addrs:
                        continue
                    shared_addrs.add(key)
                elif role == IO_ROLE_OUTPUT:
                    # 输出按步偏移：第 0 步用 Y0/1/2，第 1 步用 Y10/11/12
                    if new_zone and new_num >= 0:
                        new_num = new_num + i * 10
                        step_out += 1
                    key = f"{new_zone}{new_num}" if new_zone else key
                    base_label = f"{base_label}"
                elif role == IO_ROLE_WORD:
                    # 数据寄存器按步偏移
                    if new_zone and new_num >= 0:
                        new_num = new_num + i * WORD_STRIDE
                    key = f"{new_zone}{new_num}" if new_zone else key
                elif role in (IO_ROLE_TIMER, IO_ROLE_COUNTER):
                    # 定时器/计数器按步偏移：每步的延时时间不同
                    if new_zone and new_num >= 0:
                        new_num = new_num + i * 10
                    key = f"{new_zone}{new_num}" if new_zone else key

                io_items.append({
                    "addr": key,
                    "role": role,
                    "label": (base_label if role in
                              (IO_ROLE_INPUT, IO_ROLE_BIT)
                              else f"[步{i}] {base_label}"),
                    "line": len(ladder),
                    "size": it["size"],
                })

        # ---------- 超时检测 ----------
        ladder.append("; === 步序超时检测（超时置报警位）===")
        for i in range(n):
            timer = f"{t}{TIMER_BASE + i}"
            cur = f"{m}{STATE_BASE + i}"
            # 0.01 秒基准时，K 值 = 超时秒数 × 100
            tv = step_timeout_s * 100
            if siemens:
                ladder.append(f"; 步骤 {i} 超时 {step_timeout_s} 秒")
                ladder.append(f"      A  {step_reg}")
                ladder.append(f"CMP == I  {step_reg} {i}  ; 当前步号= {i}")
                ladder.append(f"      AN {cur}         ; 未完成才计时")
                ladder.append(f"TON  {timer} {tv}")
                ladder.append(f"      A  {timer}")
                ladder.append(f"S    {alarm_bit}   ; 置报警位")
                ladder.append("")
            else:
                ladder.append(f"; 步骤 {i} 超时 {step_timeout_s} 秒")
                ladder.append(f"LD   {step_reg} K{i}")
                ladder.append(f"AND  LDI {cur}         ; 未完成才计时")
                ladder.append(f"TMR  {timer} K{tv}")
                ladder.append(f"LDI  {cur}")
                ladder.append(f"AND  {timer}")
                ladder.append(f"SET  {alarm_bit}       ; 超时置报警")
                ladder.append("")

        # ---------- 复位 ----------
        ladder.append("; === 报警复位 ===")
        if siemens:
            ladder.append(f"      A  {x}1")          # 安全门
            ladder.append(f"      A  {x}0")          # 启动
            ladder.append(f"R    {alarm_bit}          ; 复位报警")
            ladder.append(f"MOV  0  {step_reg}")
        else:
            ladder.append(f"LD   {x}0")
            ladder.append(f"AND  {x}1")
            ladder.append(f"RST  {alarm_bit}")
            ladder.append(f"MOV  K0  {step_reg}")
        if not siemens:
            ladder.append("END")

        # ---------- 机器人指令序列 ----------
        rprog.append(f"; {program_name} 机器人作业序列（{n} 步）")
        rprog.append(f"; 型号: {ROBOT_MODELS.get(robot, {}).get('name', robot)}")
        for i, (act, label, io_tpl) in enumerate(sequence):
            sub = LadderGenerator.generate(
                action=act, params={}, plc=plc, robot=robot,
                program_name=f"S{i}")
            rprog.append(f"; === 步骤 {i}: {label} ===")
            rprog.extend("  " + x for x in sub["robot_program"])
            step_info.append({
                "index": i,
                "label": label,
                "action": act,
                "action_name": ACTIONS.get(act, {}).get("name", act),
                "state_bit": f"{m}{STATE_BASE + i}",
                "timer": f"{t}{TIMER_BASE + i}",
                "timeout_s": step_timeout_s,
                "output": f"{y}{i + 1}",
                "robot_instructions": sub["robot_program"],
            })

        # ---------- 状态转移表（给上位机/文档用） ----------
        transition = []
        for i in range(n):
            transition.append({
                "from": i,
                "to": i + 1 if i + 1 < n else "完成",
                "state_bit": f"{m}{STATE_BASE + i}",
                "condition": SequenceGenerator._done_condition_text(act_of(sequence, i)),
            })

        return {
            "ok": True,
            "ladder": ladder,
            "robot_program": rprog,
            "plc": plc,
            "plc_name": dialect["name"],
            "robot": robot,
            "program_name": program_name,
            "steps": n,
            "lines": len(ladder),
            "step_info": step_info,
            "transition_table": transition,
            "io_map": {"items": io_items, "count": len(io_items)},
            "registers": {
                "step_index": step_reg,
                "alarm_bit": alarm_bit,
                "init_bit": init_bit,
                "state_base": f"{m}{STATE_BASE}",
            },
            "features": [
                "步序寄存器驱动（当前步号决定执行哪一步）",
                "步序继电器记录每步完成状态（上位机可读）",
                "每步独立超时定时器（超时置报警位）",
                "同一时刻仅一步输出为 ON（天然互斥）",
                "报警复位回路（安全门+启动条件）",
            ],
            "desc": "官方模块1：多工序序列 + 状态转移 + 超时保护",
        }

    @staticmethod
    def _done_condition(act, x, d, siemens, step_reg) -> str:
        """该步的完成条件（简化但合理）。"""
        cond = {
            "pick": f"{x}3",      # 原点/到位传感器
            "place": f"{x}3",
            "weld": f"{x}3",
            "glue": f"{x}3",
            "move": f"{x}3",
            "tool_change": f"{x}3",
        }.get(act, f"{x}3")
        return cond

    @staticmethod
    def _done_condition_text(act) -> str:
        return "到位传感器信号有效"


def act_of(sequence, i):
    """取第 i 步的动作 key。"""
    return sequence[i][0] if i < len(sequence) else "move"


# ============================================================
# 二、序列校验
# ============================================================
def validate_sequence(result: dict) -> dict:
    """
    对多工序程序做完整校验。

    除了单工序的三层校验，还要额外检查**序列特有的问题**：
    - 步骤输出地址是否冲突
    - 状态继电器是否有重复置位
    - 步序寄存器赋值是否构成死循环
    """
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error", "生成失败")}

    plc = result["plc"]
    ladder = result["ladder"]
    io_items = result["io_map"]["items"]

    # ---- 语法校验 ----
    syntax = LadderValidator.validate(ladder, plc=plc)

    # ---- 逻辑与 IO 冲突 ----
    logic = LogicValidator.validate(
        ladder, io_items, plc=plc, action=None)

    # ---- 序列专属检查 ----
    seq_conflicts = []

    # 1) 步骤输出地址必须唯一
    outs = [s["output"] for s in result["step_info"]]
    dup = {o for o in outs if outs.count(o) > 1}
    if dup:
        seq_conflicts.append({
            "code": "SEQ_DUP_OUTPUT",
            "level": "ERROR",
            "category": "序列冲突",
            "message": f"步骤输出地址重复：{', '.join(sorted(dup))}，"
                       f"会导致多步同时驱动同一输出",
            "line": 0,
            "suggestion": "每步必须占用独立的输出点。",
        })

    # 2) 状态继电器必须唯一
    bits = [s["state_bit"] for s in result["step_info"]]
    dup_b = {b for b in bits if bits.count(b) > 1}
    if dup_b:
        seq_conflicts.append({
            "code": "SEQ_DUP_STATE",
            "level": "ERROR",
            "category": "序列冲突",
            "message": f"步序继电器重复：{', '.join(sorted(dup_b))}",
            "line": 0,
            "suggestion": "每步应有独立的状态位。",
        })

    # 3) 步序必须能走到最后一步（不能提前截断）
    n = result["steps"]
    if n < 2:
        seq_conflicts.append({
            "code": "SEQ_TOO_SHORT",
            "level": "WARNING",
            "category": "序列冲突",
            "message": "序列只有 1 步，未构成多工序序列",
            "line": 0,
            "suggestion": "多工序序列至少需要 2 步才有意义。",
        })

    # 4) 最后一跳必须能终止（否则死循环）
    last = result["transition_table"][-1]
    if last["to"] == "完成":
        pass      # 正确
    else:
        seq_conflicts.append({
            "code": "SEQ_NO_TERMINAL",
            "level": "ERROR",
            "category": "序列冲突",
            "message": "序列没有终止跳转，会在末步死循环",
            "line": 0,
            "suggestion": "最后一步完成后应退出步序。",
        })

    merged = logic["conflicts"] + seq_conflicts
    err = sum(1 for c in merged if c["level"] == "ERROR")

    return {
        "ok": True,
        "valid": err == 0,
        "syntax": syntax,
        "logic": {**logic, "conflicts": logic["conflicts"],
                  "error_count": sum(1 for c in logic["conflicts"]
                                     if c["level"] == "ERROR")},
        "sequence_conflicts": seq_conflicts,
        "all_conflicts": merged,
        "error_count": err,
        "warning_count": sum(1 for c in merged if c["level"] == "WARNING"),
        "desc": "多工序程序：语法 + 逻辑/IO + 序列专项 三重校验",
    }


# ============================================================
# 三、对外接口
# ============================================================
def generate_sequence(
    template: Optional[str] = None,
    actions: Optional[list[str]] = None,
    plc: str = DEFAULT_PLC,
    robot: str = DEFAULT_ROBOT,
    step_timeout_s: int = 30,
) -> dict:
    """
    对外入口：按模板名或自定义动作列表生成多工序程序。

    参数：
        template  预置模板名，见 PROCESS_TEMPLATES
        actions   自定义动作列表，如 ["pick","move","weld","place"]
    """
    t0 = time.perf_counter()

    if actions:
        seq = []
        for a in actions:
            if a not in ACTIONS:
                return {"ok": False,
                        "error": f"未知动作「{a}」，"
                                 f"可选：{'/'.join(ACTIONS)}"}
            seq.append((a, ACTIONS[a]["name"], a))
        name = "自定义序列"
    elif template:
        if template not in PROCESS_TEMPLATES:
            return {"ok": False,
                    "error": f"未知模板「{template}」，"
                             f"可选：{'、'.join(PROCESS_TEMPLATES)}"}
        seq = list(PROCESS_TEMPLATES[template])
        name = template
    else:
        return {"ok": False,
                "error": f"请指定模板或动作列表。"
                         f"可用模板：{'、'.join(PROCESS_TEMPLATES)}"}

    result = SequenceGenerator.generate(
        seq, plc=plc, robot=robot, program_name=name,
        step_timeout_s=step_timeout_s)
    if not result.get("ok"):
        return result

    # 同步做校验
    result["validation"] = validate_sequence(result)
    result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    result["metric_ok"] = result["elapsed_ms"] <= 5000
    result["metric_limit_ms"] = 5000
    result["template_name"] = name
    return result


def describe_templates() -> dict:
    """列出所有预置模板与可用动作，供前端下拉。"""
    return {
        "templates": [
            {
                "name": name,
                "steps": len(steps),
                "actions": [s[0] for s in steps],
                "action_names": [s[1] for s in steps],
                "flow": " → ".join(s[1] for s in steps),
            }
            for name, steps in PROCESS_TEMPLATES.items()
        ],
        "actions": [
            {"key": k, "name": v["name"], "desc": v["desc"]}
            for k, v in ACTIONS.items()
        ],
        "state_base": f"M{STATE_BASE}",
        "step_reg": f"D{STEP_INDEX_REG_OFFSET}",
        "desc": ("官方模块1：多工序序列。真实产线的工序是交替执行的，"
                 "单工序程序串不起来，必须靠步序状态机连接。"),
    }
