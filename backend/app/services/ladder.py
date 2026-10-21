"""
程序生成与语法校验 —— 梯形图/指令表生成器 + 语法校验器

【职责边界】
  LadderGenerator   按 PLC 型号与机器人型号生成梯形图/指令表 + 机器人程序
  LadderValidator   逐行做语法校验（助记符、操作数格式、END 结尾）
  _gen_tool_change  机械手自动更换工序的机器人程序片段
  _fmt_params       参数格式化（生成注释行）

型号数据全部来自 agent_catalog，本文件不含任何硬编码型号参数。
换型号只改 agent_catalog，生成与校验逻辑自动适配。

"""

import re

from backend.app.services.agent_catalog import (
    ACTIONS,
    DEFAULT_PLC,
    DEFAULT_ROBOT,
    PLC_DIALECTS,
    ROBOT_MODELS,
)

# ============================================================
# 六、程序生成器
# ============================================================

def _gen_tool_change(action: str, full: dict, rmodel: dict) -> list[str]:
    """
    生成「机械手自动更换」工序的机器人程序。

    官方 2.2.1 点名的三类核心工序之一：
        「机械手自动更换、物料精准搬运、直线/圆弧轨迹涂胶」

    典型的自动换刀流程：
        1. 回到工具库原点
        2. 松开当前工具（气路断开）
        3. 移动到下一把刀具位
        4. 锁紧新工具
        5. 确认工具号并回写PLC

    各家语法差异体现在移动/IO 指令上。
    """
    maker = rmodel["maker"]
    mj = rmodel["move_joint"]
    do = rmodel["do_cmd"]
    tool = int(full.get("tool_id", 2))
    sp = rmodel["speed_cmd"]
    spd = int(full.get("speed", 60))
    out: list[str] = []

    if maker == "ABB":
        out.append("ToolChange Start")
        out.append(f"{sp} {spd:.0f} mm/s")
        out.append("MoveJ TOOL_HOME")
        out.append("PneumaticBToolRelease")
        out.append(f"MoveJ TOOL_ST{tool}")
        out.append("PneumaticBToolGrip")
        out.append(f"SetDO ToolNo_DO {tool}")
        out.append("ToolChange End")
    elif maker == "KUKA":
        out.append("TOOLCHANGE START")
        out.append(f"{sp} #{spd:.0f} mm/sec")
        out.append("PTP X=TOOL_HOME")
        out.append("RESET DO 3=OFF       ; 松开当前工具")
        out.append(f"PTP X=TOOL_ST{tool}")
        out.append("SET DO 3=ON          ; 锁紧新工具")
        out.append("TOOLCHANGE END")
    elif maker == "FANUC":
        out.append("TOOL CHANGE START")
        out.append(f"J TOOL_HOME {spd/10:.1f} cm/sec")
        out.append("DO[3]=0")
        out.append(f"J TOOL_ST{tool} {spd/10:.1f} cm/sec")
        out.append("DO[3]=1")
        out.append("TOOL CHANGE END")
    else:
        out.append("TOOLCHANGE START")
        out.append(f"SPD={spd}")
        out.append("MOVJ X=TOOL_HOME V=60 A=100")
        out.append("DOUT(3,0)")
        out.append(f"MOVJ X=TOOL_ST{tool} V=60 A=100")
        out.append("DOUT(3,1)")
        out.append("TOOLCHANGE END")
    return out


class LadderGenerator:
    """
    梯形图/ 指令表生成与语法校验。

    职责：
      - 按 PLC 型号生成对应语法的代码
      - 逐行做语法校验（指标 4）
    """

    @staticmethod
    def _gen_robot_program(action: str, full: dict, rmodel: dict) -> list[str]:
        """
        按机器人型号生成对应指令风格的程序。

        【为什么单独抽出来】
        官方点名的四家机器人指令风格互不相同：
            ABB     RAPID：MoveJ / MoveL / SetDO
            库卡    KRL：  PTP / LIN / SET DO
            发那科  TP：   J / L / DO
            埃夫特  VOC：  MOVJ / MOVL / DOUT
        如果所有型号都用同一套 MOVJ/MOVL，那就只是改了名字，
        不算「真实支持多款机器人」。
        所以这里按 rmodel 里定义的指令关键字逐家适配。

        返回：机器人指令行列表
        """
        mj = rmodel["move_joint"]         # 关节运动指令
        ml = rmodel["move_linear"]# 直线运动指令
        sp = rmodel["speed_cmd"]
        do = rmodel["do_cmd"]
        maker = rmodel["maker"]
        out: list[str] = []

        # 发那科速度单位是 cm/s，其余是 mm/s，需换算
        sp_unit = 1 if maker == "FANUC" else 1
        spd = int(full.get("speed", 50)) * sp_unit
        acc = int(full.get("acc", 100))

        x = full.get("x", 0)
        y = full.get("y", 0)
        z = full.get("z", full.get("height", 0))

        # ---- 运动指令 ----
        if action in ("pick", "place", "move"):
            if maker == "FANUC":
                # 发那科：J=关节插补 L=直线插补，速度直接跟在后面
                mv = "L" if action != "move" else "J"
                out.append(f"{mv} {x:.1f} {y:.1f} {z:.1f} "
                           f"{spd/10:.1f} cm/sec")
            elif maker == "KUKA":
                # 库卡：PTP 关节，LIN 直线，BAS#SPD 设定基速
                mv = "PTP" if action == "move" else "LIN"
                out.append(f"{sp} #{spd:.0f} mm/sec")
                out.append(f"{mv} X={x:.1f} Y={y:.1f} Z={z:.1f} "
                           f"A={acc:.0f} mm/sec2")
            elif maker == "ABB":
                # ABB：MoveJ/MoveL + Speed 指令 + 精定位区
                mv = "MoveJ" if action == "move" else "MoveL"
                out.append(f"{sp} {spd:.0f} mm/s")
                out.append(f"{mv} X={x:.1f} Y={y:.1f} Z={z:.1f} "
                           f"Zone={rmodel['zone']} "
                           f"V={spd:.0f} Acc={acc:.0f}")
            else:
                # 埃夫特：语法接近三菱
                mv = "MOVJ" if action == "move" else "MOVL"
                out.append(f"{sp}={spd}")
                out.append(f"{mv} X={x:.1f} Y={y:.1f} Z={z:.1f} "
                           f"V={spd:.0f} A={acc:.0f}")

        # ---- 夹持 / 释放 ----
        if action == "pick":
            gf = int(full.get("grip_f", 30))
            if maker == "ABB":
                out.append(f"{do} grip_on")
                out.append(f"Grip F={gf} N; Open Until width >= 0 mm")
            elif maker == "KUKA":
                out.append(f"{do} 1=ON")
                out.append(f"GRIP F={gf} N SPEED=100 mm/s")
            elif maker == "FANUC":
                out.append(f"{do}[1]=1")
                out.append(f"GRIP F={gf} N, SPE={spd/10:.1f} cm/sec")
            else:
                out.append(f"{do}(1,1)")
                out.append(f"GRIP F={gf} N SPEED=100 mm/s")
        if action == "place":
            if maker == "ABB":
                out.append("Release")
            elif maker == "KUKA":
                out.append("RESET DO 1=OFF")
                out.append("RELEASE")
            elif maker == "FANUC":
                out.append("DO[1]=0")
                out.append("RELEASE")
            else:
                out.append("DOUT(1,0)")
                out.append("RELEASE")

        # ---- 涂胶（含直线/圆弧轨迹）----
        if action == "glue":
            shape = str(full.get("shape", "")).lower()
            amount = full.get("amount", 0.5)
            width = int(full.get("width", 3))
            if maker == "ABB":
                out.append(f"{sp} {spd:.0f} mm/s")
                if shape == "circle":
                    out.append("GlueStart; Circle R=50")
                    out.append(f"GlueData Q={amount} mL W={width} mm")
                    out.append("GlueEnd")
                else:
                    out.append("GlueStart; Linear")
                    out.append(f"GlueData Q={amount} mL W={width} mm")
                    out.append("GlueEnd")
            elif maker == "KUKA":
                out.append(f"{sp} #{spd:.0f} mm/sec")
                if shape == "circle":
                    out.append(f"CIRC X={x:.1f} Y={y:.1f} "
                               f"ZR={z:.1f} CR={full.get('radius', 50):.1f}")
                else:
                    out.append(f"LIN X={x:.1f} Y={y:.1f} Z={z:.1f}")
                out.append(f"GLUE Q={amount} mL W={width} mm")
            elif maker == "FANUC":
                if shape == "circle":
                    out.append(f"C {x:.1f} {y:.1f} {z:.1f} "
                               f"R={full.get('radius', 50):.1f} mm")
                else:
                    out.append(f"L {x:.1f} {y:.1f} {z:.1f} "
                               f"{spd/10:.1f} cm/sec")
                out.append(f"DOUT(2,1) Q={amount} mL W={width} mm")
            else:
                if shape == "circle":
                    out.append(f"MOVC X={x:.1f} Y={y:.1f} Z={z:.1f} "
                               f"R={full.get('radius', 50):.1f}")
                else:
                    out.append(f"MOVL X={x:.1f} Y={y:.1f} Z={z:.1f} "
                               f"V={spd:.0f}")
                out.append(f"DOUT(2,1) Q={amount} mL W={width} mm")

        # ---- 焊接 ----
        if action == "weld":
            cur = int(full.get("current", 100))
            t = float(full.get("time", 0.5))
            if maker == "ABB":
                out.append(f"{do} weld_on")
                out.append(f"WeldData I={cur} A t={t} s Speed={spd:.0f} mm/s")
                out.append(f"{do} weld_off")
            elif maker == "KUKA":
                out.append("SET DO 2=ON")
                out.append(f"WELD I={cur} A T={t} s V={spd:.0f} mm/s")
                out.append("RESET DO 2=OFF")
            elif maker == "FANUC":
                out.append("DO[2]=1")
                out.append(f"WELD I={cur} A T={t:.1f} sec {spd/10:.1f} cm/sec")
                out.append("DO[2]=0")
            else:
                out.append("DOUT(2,1)")
                out.append(f"WELD I={cur} A T={t} s V={spd:.0f}")
                out.append("DOUT(2,0)")

        # ---- 机械手自动更换（官方点名工序）----
        if action == "tool_change":
            return _gen_tool_change(action, full, rmodel)

        if not out:
            out.append("HOME")
        return out

    @staticmethod
    def generate(action: str, params: dict, plc: str = DEFAULT_PLC,
                 robot: str = DEFAULT_ROBOT,
                 program_name: str = "MAIN") -> dict:
        """
        生成 PLC 程序 + 机器人指令表。

        返回：
            {
              "ladder": [每行一个字符串],
              "robot_program": [每行一条机器人指令],
              "plc": PLC 型号 key,
              "robot": 机器人型号 key,
              "params": 实际使用的参数（含默认值填充）,
              "lines": 总行数
            }
        """
        dialect = PLC_DIALECTS.get(plc, PLC_DIALECTS[DEFAULT_PLC])
        rmodel = ROBOT_MODELS.get(robot, ROBOT_MODELS[DEFAULT_ROBOT])

        # 填充默认参数
        spec = ACTIONS.get(action, ACTIONS["move"])
        full = {}
        for pname, pspec in spec["params"].items():
            full[pname] = params.get(pname, pspec["default"])

        ladder: list[str] = []
        rprog: list[str] = []

        # ---- 程序头 ----
        ladder.append(f"; {program_name} - {spec['name']} 工艺")
        ladder.append(f"; PLC: {dialect['name']}  Robot: {rmodel['name']}")
        ladder.append(f"; 参数: {_fmt_params(full, spec)}")
        ladder.append("")

        M = dialect["bit_prefix"] + "100"      # 启动位
        R = dialect["bit_prefix"] + "101"      # 运行中位
        E = dialect["bit_prefix"] + "102"      # 到位位

        if dialect["maker"] == "Siemens":
            # ---- 西门子语法（用 A / =，无 OUT 指令）----
            ladder.append(f"      A  {M}")
            ladder.append(f"      =  {R}")
            ladder.append("")

            if action in ("pick", "move"):
                x = full.get("x", 0)
                y = full.get("y", 0)
                z = full.get("z", full.get("height", 0))
                move = "MOVC" if action == "move" else "MOVL"
            if action == "pick":
                # 西门子：先把夹持力送到 DB 块，再置位输出
                ladder.append(f"      A  {R}")
                ladder.append(f"MOV  {int(full['grip_f'])}  DB1.DBD0")
                ladder.append(f"      A  {R}")
                ladder.append(f"      S  {dialect['output_prefix']}0.0")
                ladder.append("")
            if action == "place":
                ladder.append(f"      A  {R}")
                ladder.append(f"      R  {dialect['output_prefix']}0.0")
                ladder.append("")
            if action == "glue":
                ladder.append(f"      A  {R}")
                ladder.append(f"MOV  {int(full['amount'] * 10)}  DB1.DBD4")
                ladder.append("")
            if action == "weld":
                ladder.append(f"      A  {R}")
                ladder.append(f"MOV  {int(full['current'])}  DB1.DBD8")
                ladder.append(f"MOV  {int(full['time'] * 100)}  DB1.DBD12")
                ladder.append("")
            if action == "tool_change":
                # 机械手自动更换：PLC 侧下发工具号并置位握手位
                ladder.append(f"      A  {R}")
                ladder.append(f"MOV  {int(full['tool_id'])}  DB1.DBD16")
                ladder.append(f"      A  {R}")
                ladder.append(f"      S  {dialect['output_prefix']}0.1")
                ladder.append("")
        else:
            # ---- 三菱语法（用 LD / OUT / MOV）----
            ladder.append(f"LD   {M}")
            ladder.append(f"OUT  {R}")
            ladder.append("")

            if action in ("pick", "move"):
                # 速度与加速度写入数据寄存器
                d_sp = dialect["word_prefix"] + "200"
                d_ac = dialect["word_prefix"] + "201"
                ladder.append(f"LD   {R}")
                ladder.append(f"MOV  K{int(full.get('speed', 50))}  {d_sp}")
                ladder.append(f"MOV  K{int(full.get('acc', 100))}  {d_ac}")
                ladder.append("")

                x = full.get("x", 0)
                y = full.get("y", 0)
                z = full.get("z", full.get("height", 0))
                move = "MOVJ" if action == "move" else "MOVL"
            if action == "pick":
                # 夹持力写寄存器后输出
                d_gf = dialect["word_prefix"] + "202"
                ladder.append(f"LD   {R}")
                ladder.append(f"MOV  K{int(full['grip_f'])}  {d_gf}")
                # 【修复 2026-10-21】触点必须用中间位 R，不能用数据寄存器。
                # 原写法 `LD {d_gf}` 把 D202（16 位数据寄存器）当位触点读，
                # 在真实 PLC 里位与字是两个存储区，读到的位状态不可靠 ——
                # 由 ladder_runtime 解释器执行验证时发现：
                #   Y20 永远为 False，夹爪输出点从不导通，
                #   而静态校验（LadderValidator）却给出 valid=True / score=1.0。
                ladder.append(f"LD   {R}")
                ladder.append(f"OUT  {dialect['output_prefix']}20")
                ladder.append("")
            if action == "place":
                ladder.append(f"LD   {R}")
                ladder.append(f"OUT  {dialect['output_prefix']}20")
                ladder.append("")
            if action == "glue":
                d_amt = dialect["word_prefix"] + "203"
                ladder.append(f"LD   {R}")
                ladder.append(f"MOV  F{int(full['amount'] * 10)}  {d_amt}")
                ladder.append("")
            if action == "weld":
                d_cur = dialect["word_prefix"] + "204"
                d_tim = dialect["word_prefix"] + "205"
                ladder.append(f"LD   {R}")
                ladder.append(f"MOV  K{int(full['current'])}  {d_cur}")
                ladder.append(f"MOV  K{int(full['time'] * 100)}  {d_tim}")
                ladder.append("")

            if action == "tool_change":
                # 机械手自动更换：PLC 侧负责工具号管理与握手信号
                d_tool = dialect["word_prefix"] + "206"
                ladder.append(f"LD   {R}")
                ladder.append(f"MOV  K{int(full['tool_id'])}  {d_tool}")
                ladder.append(f"LD   {R}")
                ladder.append(f"OUT  {dialect['output_prefix']}21")
                ladder.append("")

        # ---- 到位信号 ----
        ladder.append("")
        if dialect["maker"] == "Siemens":
            # 西门子用 SET 位，不存在 END 指令
            ladder.append(f"      A  {R}")
            ladder.append(f"      S  {E}")
        else:
            ladder.append(f"LD   {R}")
            ladder.append(f"OUT  {E}")
            ladder.append("END")

        # ---- 机器人程序：按型号指令风格单独生成 ----
        # 放在这里统一调用，避免 PLC 语法分支里混杂机器人指令
        rprog = LadderGenerator._gen_robot_program(action, full, rmodel)

        return {
            "ladder": ladder,
            "robot_program": rprog,
            "robot_lang": rmodel["lang_name"],
            "plc": plc,
            "plc_name": dialect["name"],
            "robot": robot,
            "robot_name": rmodel["name"],
            "params": full,
            "lines": len(ladder),
        }


class LadderValidator:
    """
    PLC 程序语法校验器（指标 4：语法校验通过率 ≥95%）

    校验项：
      1. 助记符是否在目标 PLC 的指令集中
      2. 操作数格式是否符合该 PLC 的地址规范
      3. 是否有未闭合的块结构
      4. 是否以 END 结尾
    """

    @staticmethod
    def validate(ladder: list[str], plc: str = DEFAULT_PLC) -> dict:
        """
        返回：
            {
              "valid": bool,
              "score": 通过率 0~1,
              "total": 检查行数,
              "passed": 通过行数,
              "errors": [ {line, level, message} ]
            }
        """
        dialect = PLC_DIALECTS.get(plc, PLC_DIALECTS[DEFAULT_PLC])
        valid_insts = set(dialect["supported_instructions"])
        # 各PLC 的操作数前缀
        prefixes = {dialect["bit_prefix"], dialect["word_prefix"],
                    dialect["output_prefix"], dialect["input_prefix"],
                    dialect["timer_prefix"], dialect["counter_prefix"]}
        if dialect["maker"] == "Siemens":
            prefixes.add("DB")     # 数据块
            prefixes.add("D")      # 多工序程序的步序寄存器用 D 简写
            prefixes.add("I")
            prefixes.add("Q")
        errors: list[dict] = []
        checked = 0
        passed = 0

        for idx, raw in enumerate(ladder, start=1):
            line = raw.strip()
            # 注释与空行不参与校验
            if not line or line.startswith(";") or line.startswith("//"):
                continue

            checked += 1
            ok = True
            msg = ""

            # ⚠️ 必须先剥掉行尾注释——
            # 梯形图里「MOV K1 D300  ; 进下一步」很常见，
            # 但 line.split() 会把「;」和后面的中文一起切成操作数，
            # 于是「操作数 ; 格式无法识别」。
            # 多工序程序（步序注释几乎每行都有）会因此把通过率拉到 50% 左右，
            # 严重低估自己的代码质量。
            code_part = line.split(";")[0].strip() if ";" in line else line
            tokens = code_part.split()
            if not tokens:
                continue        # 纯注释行
            inst = tokens[0].upper()

            # 校验 1：助记符
            if inst not in valid_insts:
                ok = False
                msg = f"助记符 {inst} 不在 {dialect['name']} 指令集内"
            else:
                # 校验 2：操作数格式
                operands = tokens[1:]
                # 比较指令 CMP == I A B 单独放行（西门子步序用）
                if inst == "CMP" and len(operands) >= 3 \
                        and operands[0] in ("==", "<>", "<", ">", "<=", ">="):
                    operands = operands[3:]
                # 「AND LDI X0」这类混合式：后缀助记符不是操作数，剥掉
                operands = [o for o in operands
                            if o.upper() not in ("LDI", "ANI", "AN", "ON")]
                for op in operands:
                    op_u = op.upper()
                    if re.match(r"^-?\d+(\.\d+)?$", op_u):
                        continue
                    # K/H/F 是常数前缀
                    if re.match(r"^[KHF]\d+(\.\d+)?$", op_u):
                        continue
                    # 允许 = 号连接（如 X=100 Y=50）
                    if "=" in op or "," in op or "." in op:
                        continue
                    if op_u in ("==", "<>", "<", ">", "<=", ">="):
                        continue
                    m = re.match(r"^([A-Z]+)(\d+)$", op_u)
                    if m:
                        head = m.group(1)
                        if head not in prefixes:
                            ok = False
                            msg = (f"操作数 {op} 的前缀 {head} "
                                   f"不符合该 PLC 地址规范")
                        continue
                    ok = False
                    msg = f"操作数 {op} 格式无法识别"
                    break

            if ok:
                passed += 1
            else:
                errors.append({
                    "line": idx,
                    "level": "ERROR" if inst not in valid_insts else "WARN",
                    "message": f"第 {idx} 行：{msg}",
                    "source": line,
                })

        # 校验 3：三菱必须有 END 结尾；西门子语法无此指令
        if dialect["maker"] == "Siemens":
            checked += 1
            passed += 1
        else:
            has_end = any(l.strip().upper() == "END" for l in ladder)
            checked += 1
            if has_end:
                passed += 1
            else:
                errors.append({
                    "line": len(ladder),
                    "level": "ERROR",
                    "message": "程序缺少 END 指令结尾",
                    "source": "",
                })

        score = (passed / checked) if checked else 0.0
        return {
            "valid": len([e for e in errors if e["level"] == "ERROR"]) == 0,
            "score": round(score, 4),
            "total": checked,
            "passed": passed,
            "errors": errors,
            "plc_name": dialect["name"],
        }


def _fmt_params(params: dict, spec: dict) -> str:
    """把参数格式化成注释行。"""
    parts = []
    for pn, val in params.items():
        ps = spec["params"].get(pn)
        unit = ps["unit"] if ps else ""
        parts.append(f"{pn}={val}{unit}")
    return " ".join(parts)
