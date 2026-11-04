"""
Sim IPT 集成契约 —— 平台与孪生软件之间的唯一接口定义

【这个文件是干什么的】
平台完全构建在 Sim IPT 之上。Sim IPT 作为 Modbus TCP **从站**对外暴露
一组寄存器与线圈，平台作为**主站**读写它们。

双方的所有约定（端口、从站号、字节序、每个信号的地址与方向）都集中在
本文件声明，任何模块不得在其他位置硬编码这些数字。

【为什么值得单独一个文件】
  1. 答辩时讲「平台怎么和孪生软件对接」只需打开这一个文件；
  2. 换一台孪生软件、改一个端口，只改这里，不动业务代码；
  3. 契约即文档 —— 字段名、单位、方向、取值范围全部可被前端动态渲染。

【信号方向约定】
  write = 由 Sim IPT 写入，平台只读（例如六关节角度）
  read  = 平台读取并可驱动该信号（例如机器人启停）

⚠️ 六关节角度信号必须全部是 write 模式。
   早期版本把传感器放在 HR 0~5，Sim IPT 每次 read 都会把该地址的值
   当作关节角下发，导致「电压 220.0」被当成 A2 关节角，机械臂被甩到
   异常姿态。因此传感器统一让位到 HR 100 起，六关节独占 HR 0~11。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

# ============================================================
# 一、链路参数
# ============================================================

PROTOCOL = "modbus-tcp"

#: Sim IPT 孪生联调默认端口。
#: 现场 PLC 仿真用 502，孪生软件固定用 1502，两者可同时运行互不干扰。
DEFAULT_PORT = 1502

#: Sim IPT 面板里配置的从站号（面板显示为 Slave ID 00001）
DEFAULT_SLAVE_ID = 1

#: REAL 双寄存器字节序。已用 12.5 / 25.5 / 220.0 / 3.75 往返验证。
DEFAULT_BYTE_ORDER = "ABCD"

#: 单次请求超时（秒）
DEFAULT_TIMEOUT = 3.0

# ============================================================
# 二、寄存器契约
# ============================================================
# 每项字段：
#   name        信号名（数据帧字段名，如 temp_1）
#   map_key     地址映射键名（设备档案 address_map 的键，如 temp）
#   kind        coil（开关量）/ holding（寄存器）
#   address     Modbus 地址
#   words       占用的寄存器个数（REAL 占 2）
#   direction   twin_write（孪生写、平台读）/ platform_write（平台写、孪生读）
#   unit        单位
#   label       中文显示名
#   desc        说明
#
# 为什么 name 与 map_key 不同：
#   map_key 是设备档案与通信层的寻址键（校验要求 temp/voltage/current），
#   name    是数据帧对外字段名（前端与存储用 temp_1/voltage_1/current_1）。
#   两者在既有代码里本就是两套命名，契约显式声明桥接关系，
#   而不是让下游各自硬编码一份映射。
# ============================================================

COIL_MATERIAL_ARRIVED = "material_arrived"
COIL_ROBOT_RUNNING = "robot_running"
COIL_GRIPPER_CLOSE = "gripper_close"

HR_JOINT_BASE = 0
JOINT_COUNT = 6
HR_TEMP = 100
HR_VOLTAGE = 102
HR_CURRENT = 104
# 【2026-10-19 新增】负载状态参数（赛题三大核心数据之一，规则 PDF 第 75 页）
#
# 为什么放在 HR 106：
#   紧接在三个传感器值之后，仍在「传感器区」语义范围内，且 106~107 未被
#   任何既有约定占用（命令通道从 HR 200 起，波动区 110~115，关节角 0~15）。
#   一次 FC03 读 8 个寄存器即可把温压流载全部取回，不增加报文数，
#   因此不影响 ≥10Hz 采集硬指标。
#
# 【数据性质 —— 答辩必须如实说明】
#   这是**平台侧动力学推算值**，不是传感器实测值，也不是 PLC 采集值。
#   原理与 ABB/KUKA 控制器内部算 LoadData 相同：
#     由关节电流的**相对变化量** ÷ 该姿态下的额定电流 → 负载率
#   即负载对电流的影响是已知的物理关系，据此反推末端挂了多重的东西。
#   之所以敢这么做，是因为电机连杆参数、额定力矩曲线都是已知量。
#   真实产线里这需要控制器或驱动器提供，本方案无硬件，故由平台推算。
HR_LOAD = 106             # HR 106~107 负载率 %（0~100，REAL 双寄存器）

# ⚠️ 额定负载 kg 与负载率 % 的区别（易混淆，答辩可能被追问）：
#   load_rate = 负载率百分比，是相对额定负载的占比（100% = 满载）
#   load_kg   = 绝对质量，需要事先标定「这次抓的工件有多重」
#   本项目只实现 load_rate —— 因为它可以由电流直接反推，
#   而 load_kg 在没有工件几何/质量输入时是无从得知的。
HR_VELOCITY = 12
HR_ACCEL = 14

# 命令通道寄存器地址（平台侧约定）。
# 选 HR 200 起的空闲区：HR 0~15 已被关节角与运动量占用，HR 100~105 被
# 传感器占用，200 起不与任何既有约定冲突，也避开从站模拟器的波动区
# （HR 110~115）。
HR_CMD_CODE = 200        # 命令码（minglingma）
HR_CMD_PAYLOAD = 202     # 命令附加值（minglingfujiazhi）
HR_CMD_FEEDBACK = 204    # 命令反馈（minglingmafankui）
HR_CMD_DONE = 206        # 命令执行完成标志（minglingzhixingwancheng）

# ★★【2026-11-04 v31 常驻守护新增】
#
# HR212 换刀独立通道（孪生脚本 v30 起已在用，此处补进契约）：
#   · HR212 > 0 ⇒ 换刀，序号 = 值（1-based）；= 0 ⇒ 走 HR200 正常协议
#   · 与 HR200 互不干扰 ⇒ 换刀不与搬运抢命令通道
#   · 脚本执行成功后自清（只执行一次；失败保留供重试）
HR_CMD_TOOL_SLOT = 212   # 换刀请求（孪生读，平台/外部工具写）
#
# HR214 守护心跳（孪生脚本 v31 起使用）：
#   · 守护线程的独立连接每秒 +1
#   · 平台读它前后两次比对：变化 ⇒「孪生守护：待命」；不变 ⇒「离线」
#   · 自动代点启动（方案B）也用它判活，避免重复代点
#   · 选 214：命令通道 200~212 之后第一个空闲地址，避开波动区 110~115
HR_DAEMON_HEARTBEAT = 214  # 守护心跳（孪生写、平台读；每秒 +1）

#: 从站受理过的命令条数（2026-10-23 新增）。
#:
#: 【为什么需要 —— 闭环归因】
#: 孪生闭环演示时，Sim IPT 里的脚本要接命令通道。
#: 若自研从站**也在**受理同一个执行标志，两边会抢：
#: 谁抢到谁回写反馈码 ⇒ 平台收到的反馈码无法证明来自孪生侧。
#: 这就是「自问自答」，答辩时一戳就破。
#:
#: 【怎么用】
#: 从站每受理一条命令就把本寄存器 +1。平台跑闭环时：
#:     before = 读 HR_CMD_COUNT
#:     下发命令 → 等待反馈码
#:     after  = 读 HR_CMD_COUNT
#:     assert after == before   # 从站没参与 ⇒ 反馈码必来自孪生侧
#: 这是**机器可验证**的归因证据，比看日志硬得多。
HR_CMD_COUNT = 210       # 从站命令受理计数（INT，只增不减）

# 命令执行标志（开关量，Coil 5 起，避开 0~4 的既有开关量约定）
COIL_CMD_EXECUTING = 5   # 命令执行中（minglingzhixing）

# ---- 命令通道信号名（符号名寻址，与孪生侧一致）----
# 这些符号名来自 Sim IPT 脚本库的实际调用，必须在使用前定义。
CMD_SIGNAL_CODE = "minglingma"                    # 命令码
CMD_SIGNAL_PAYLOAD = "minglingfujiazhi"           # 命令附加值
CMD_SIGNAL_EXECUTING = "minglingzhixing"          # 命令执行中标志
CMD_SIGNAL_FEEDBACK = "minglingmafankui"          # 命令反馈
CMD_SIGNAL_DONE = "minglingzhixingwancheng"       # 命令执行完成标志

CMD_SIGNALS: List[str] = [
    CMD_SIGNAL_CODE,
    CMD_SIGNAL_PAYLOAD,
    CMD_SIGNAL_EXECUTING,
    CMD_SIGNAL_FEEDBACK,
    CMD_SIGNAL_DONE,
]

SIGNALS: List[Dict[str, Any]] = [
    # ---- 开关量 ----
    {
        "name": COIL_MATERIAL_ARRIVED,
        "map_key": COIL_MATERIAL_ARRIVED,
        "kind": "coil",
        "address": 0,
        "words": 1,
        "direction": "twin_write",
        "unit": "",
        "label": "物料到位",
        "desc": "孪生场景中物料到达取料位时置 1",
    },
    {
        "name": COIL_ROBOT_RUNNING,
        "map_key": COIL_ROBOT_RUNNING,
        "kind": "coil",
        "address": 1,
        "words": 1,
        "direction": "platform_write",
        "unit": "",
        "label": "机器人启停",
        "desc": "平台下发 1 启动 / 0 停止",
    },
    {
        "name": COIL_GRIPPER_CLOSE,
        "map_key": COIL_GRIPPER_CLOSE,
        "kind": "coil",
        "address": 2,
        "words": 1,
        "direction": "platform_write",
        "unit": "",
        "label": "夹爪闭合",
        "desc": "平台下发 1 闭合 / 0 张开",
    },
    # ---- 六关节角（孪生写入，平台只读）----
    *[
        {
            "name": f"joint_a{i + 1}",
            "map_key": f"joint_a{i + 1}",
            "kind": "holding",
            "address": HR_JOINT_BASE + i * 2,
            "words": 2,
            "direction": "twin_write",
            "unit": "°",
            "label": f"A{i + 1} 关节角",
            "desc": "Sim IPT 写入的关节角，REAL 双寄存器",
        }
        for i in range(JOINT_COUNT)
    ],
    # ---- 运动量（预留：孪生暂无原生信号，主路径由平台差分解算）----
    {
        "name": "velocity",
        "map_key": "velocity",
        "kind": "holding",
        "address": HR_VELOCITY,
        "words": 2,
        "direction": "twin_write",
        "unit": "°/s",
        "label": "关节速度",
        "desc": "预留。孪生未提供原生速度信号时由平台差分解算",
    },
    {
        "name": "accel",
        "map_key": "accel",
        "kind": "holding",
        "address": HR_ACCEL,
        "words": 2,
        "direction": "twin_write",
        "unit": "°/s²",
        "label": "关节加速度",
        "desc": "预留。孪生未提供原生加速度信号时由平台差分解算",
    },
    # ---- 传感器（平台只读，已让位到 HR 100 起）----
    {
        "name": "temp_1",
        "map_key": "temp",
        "kind": "holding",
        "address": HR_TEMP,
        "words": 2,
        "direction": "twin_write",
        "unit": "℃",
        "label": "温度",
        "desc": "驱动系统温度，REAL 双寄存器",
    },
    {
        "name": "voltage_1",
        "map_key": "voltage",
        "kind": "holding",
        "address": HR_VOLTAGE,
        "words": 2,
        "direction": "twin_write",
        "unit": "V",
        "label": "电压",
        "desc": "驱动系统电压，REAL 双寄存器",
    },
    {
        "name": "current_1",
        "map_key": "current",
        "kind": "holding",
        "address": HR_CURRENT,
        "words": 2,
        "direction": "twin_write",
        "unit": "A",
        "label": "电流",
        "desc": "驱动系统电流，REAL 双寄存器",
    },
    # ---- 负载状态（随电流一并推算，平台只读）----
    {
        "name": "load_rate",
        "map_key": "load",
        "kind": "holding",
        "address": HR_LOAD,
        "words": 2,
        "direction": "twin_write",
        "unit": "%",
        "label": "负载率",
        "desc": ("负载占额定负载的百分比。由关节电流相对变化量推算，"
                 "非传感器实测、非 PLC 采集；0=空载，100=满载"),
    },
    # ---- 命令通道（平台下发，孪生执行）----
    # 对应孪生侧符号名寻址的五个命令信号，地址为平台侧约定值。
    # 平台作为主站写命令码与附加值、拉高执行标志，再轮询反馈确认。
    {
        "name": CMD_SIGNAL_CODE,
        "map_key": CMD_SIGNAL_CODE,
        "kind": "holding",
        "address": HR_CMD_CODE,
        "words": 1,
        "direction": "platform_write",
        "unit": "",
        "label": "命令码",
        "desc": f"命令码（孪生侧符号名 {CMD_SIGNAL_CODE}），已观察取值见 COMMAND_CODES",
    },
    {
        "name": CMD_SIGNAL_PAYLOAD,
        "map_key": CMD_SIGNAL_PAYLOAD,
        "kind": "holding",
        "address": HR_CMD_PAYLOAD,
        "words": 1,
        "direction": "platform_write",
        "unit": "",
        "label": "命令附加值",
        "desc": f"命令附加值（孪生侧符号名 {CMD_SIGNAL_PAYLOAD}），与命令码配对下发",
    },
    {
        "name": CMD_SIGNAL_EXECUTING,
        "map_key": CMD_SIGNAL_EXECUTING,
        "kind": "coil",
        "address": COIL_CMD_EXECUTING,
        "words": 1,
        "direction": "platform_write",
        "unit": "",
        "label": "命令执行中",
        "desc": f"执行标志（孪生侧符号名 {CMD_SIGNAL_EXECUTING}），1=触发执行，0=复位通道",
    },
    {
        "name": CMD_SIGNAL_FEEDBACK,
        "map_key": CMD_SIGNAL_FEEDBACK,
        "kind": "holding",
        "address": HR_CMD_FEEDBACK,
        "words": 1,
        "direction": "twin_write",
        "unit": "",
        "label": "命令反馈",
        "desc": f"命令反馈（孪生侧符号名 {CMD_SIGNAL_FEEDBACK}），与命令码一致才算执行成功",
    },
    {
        "name": CMD_SIGNAL_DONE,
        "map_key": CMD_SIGNAL_DONE,
        "kind": "holding",
        "address": HR_CMD_DONE,
        "words": 1,
        "direction": "twin_write",
        "unit": "",
        "label": "命令完成标志",
        "desc": f"执行完成标志（孪生侧符号名 {CMD_SIGNAL_DONE}）",
    },
    {
        "name": "cmd_slave_count",
        "map_key": "cmd_slave_count",
        "kind": "holding",
        "address": HR_CMD_COUNT,
        "words": 1,
        "direction": "platform_read",
        "unit": "条",
        "label": "从站受理计数",
        "desc": ("自研从站受理过的命令条数。孪生闭环取证用："
                 "下发命令前后读它，若不变则证明从站没参与，"
                 "反馈码必然来自孪生侧"),
    },
    # ---- ★ v31 常驻守护（2026-11-04）----
    {
        "name": "tool_slot_req",
        "map_key": "tool_slot_req",
        "kind": "holding",
        "address": HR_CMD_TOOL_SLOT,
        "words": 1,
        "direction": "platform_write",
        "unit": "",
        "label": "换刀独立通道",
        "desc": ("HR212 换刀请求（>0 = 工具序号，1-based）。"
                 "与 HR200 命令通道互不干扰；脚本成功后自清"),
    },
    {
        "name": "daemon_heartbeat",
        "map_key": "daemon_heartbeat",
        "kind": "holding",
        "address": HR_DAEMON_HEARTBEAT,
        "words": 1,
        "direction": "twin_write",
        "unit": "",
        "label": "守护心跳",
        "desc": ("HR214 孪生守护脚本每秒 +1。平台前后两次读数比对："
                 "变化=守护待命（平台按钮直接驱动机器人）；"
                 "不变=离线（需点启动/自动代点）"),
    },
]

#: 命令通道信号名（符号名寻址，与孪生侧一致）
CMD_SIGNAL_NAMES: List[str] = CMD_SIGNALS

# ============================================================
# 值类型推导
# ============================================================
# 每个信号补一个 value_type 字段，声明它是整数还是 REAL 浮点。
#
# 【为什么必须有这个字段】
# 一致性验证会把探测值写进寄存器再读回比对。若不区分值类型，
# 拿浮点 123.5 去写单寄存器信号，会被 int() 截断成 123，
# 读回自然是 123 —— 比对「必然失败」，而失败原因看起来像设备错位。
# 这是典型的「验证工具自己出错，却报告被测对象有问题」。
#
# 推导规则（与既有约定一致，不新造概念）：
#   coil     → bool（开关量）
#   holding + words=2 → real（REAL 双寄存器浮点）
#   holding + words=1 → int（单寄存器整数，如命令码）
for _sig in SIGNALS:
    if _sig["kind"] == "coil":
        _sig["value_type"] = "bool"
    elif _sig.get("words", 1) >= 2:
        _sig["value_type"] = "real"
    else:
        _sig["value_type"] = "int"
del _sig


def value_type(name: str) -> Optional[str]:
    """按信号名取值类型；找不到返回 None。"""
    for item in SIGNALS:
        if item["name"] == name:
            return item.get("value_type")
    return None

#: 六关节角信号名（按 A1~A6 顺序）
JOINT_SIGNALS: List[str] = [f"joint_a{i + 1}" for i in range(JOINT_COUNT)]

#: 传感器信号名（赛题三大核心数据之二：驱动系统参数）
SENSOR_SIGNALS: List[str] = ["temp_1", "voltage_1", "current_1"]

#: 负载状态信号名（赛题三大核心数据之三：负载状态参数）
LOAD_SIGNALS: List[str] = ["load_rate"]

#: 赛题「实时采集三类核心数据」的完整清单，供前端分组渲染与答辩对照。
#:
#: 【三类核心数据出处】规则 PDF 第 75 页：
#:   ① 运动轨迹参数（位置、速度、加速度）→ JOINT_SIGNALS + motion_calc 差分
#:   ② 驱动系统参数（电压、电流、温度）  → SENSOR_SIGNALS
#:   ③ 负载状态参数                      → LOAD_SIGNALS
CORE_DATA_GROUPS: List[Dict[str, Any]] = [
    {
        "group": "运动轨迹参数",
        "official": "位置、速度、加速度",
        "signals": JOINT_SIGNALS + ["velocity", "accel"],
        "source": "实测回传",
        "source_desc": "Sim IPT 真实解算并回写六关节角，速度加速度由平台差分",
        "authentic": True,
    },
    {
        "group": "驱动系统参数",
        "official": "电压、电流、温度",
        "signals": SENSOR_SIGNALS,
        "source": "物理建模",
        "source_desc": "按器件特性曲线建模生成，无真实传感器与 PLC 采集硬件",
        "authentic": False,
    },
    {
        "group": "负载状态参数",
        "official": "负载状态",
        "signals": LOAD_SIGNALS,
        "source": "动力学推算",
        "source_desc": "由关节电流相对变化量反推，与 ABB/KUKA 控制器算 LoadData 同理",
        "authentic": False,
    },
]

# ============================================================
# 三、符号名寻址层
# ============================================================
# Sim IPT 侧暴露给脚本的 Modbus 接口是**按符号名寻址**的，不是裸寄存器号：
#
#     cc_client.setModbus('Modbus_1', '<信号名>', 值)
#     cc_client.getModbus('Modbus_1', '<信号名>')
#
# 这与平台侧「地址 + 区号」的寻址是两套视角：
#   平台侧（ModbusDeviceClient）按 address_map 里的区号+地址读写；
#   孪生侧（Sim IPT 脚本）按符号名读写。
# 两边描述的是同一组物理寄存器，契约在此显式声明对应关系，
# 现场排查「名字对得上但值不对」时不必去翻对方源码。
#
# 下列符号名与命令码来自 Sim IPT 自带脚本库的实际调用（138 个后置
# 处理脚本中直接出现的字面量），不是推测值。
# ============================================================

#: 干涉区信号（Sim IPT 脚本里出现的干涉区检测信号）
INTERFERENCE_SIGNALS: List[str] = [
    "GanSheQu1",       # 干涉区 1
    "GanSheQu2",       # 干涉区 2
    "YouGanSheQu1",    # 右干涉区 1
    "YouGanSheQu2",    # 右干涉区 2
]

#: 命令通道信号名（符号名寻址）
CMD_SIGNAL_CODE = "minglingma"                    # 命令码
CMD_SIGNAL_PAYLOAD = "minglingfujiazhi"           # 命令附加值
CMD_SIGNAL_EXECUTING = "minglingzhixing"          # 命令执行中标志
CMD_SIGNAL_FEEDBACK = "minglingmafankui"          # 命令反馈
CMD_SIGNAL_DONE = "minglingzhixingwancheng"       # 命令执行完成标志

CMD_SIGNALS: List[str] = [
    CMD_SIGNAL_CODE,
    CMD_SIGNAL_PAYLOAD,
    CMD_SIGNAL_EXECUTING,
    CMD_SIGNAL_FEEDBACK,
    CMD_SIGNAL_DONE,
]

#: 已在 Sim IPT 脚本中观察到的命令码取值。
#: 按前缀分组，前缀含义见 COMMAND_CODES 的说明。
#: ★ 2026-10-27 21:30 明确各命令码的语义（脚本侧同名常量对齐）：
#:     4001 = 完整搬运（抓取 + 搬运 + 放下 + 回原点）
#:     4002 = 回原点
#:     4003 = **只抓取**（走到工件处夹住，不搬走）
#:     4004 = **只放下**（把手上物料放到工位）
#: ★★ 2026-10-30 12:30 新增换刀与一键闭环（脚本侧 v30-20261030-1230 对齐）：
#:     4019 = 换刀（两态自动：末端光杆 ⇒ 装默认工具头；
#:            末端已装 ⇒ 取下放回工具台。payload=0 自动即可）
#:     4020 = **一键全流程闭环**（确保装刀 → 抓取搬运放置 → 取下夹爪 →
#:            回原点，一次命令跑完整条链；失败即停 fb=0 保持现场）
COMMAND_CODES: List[int] = [
    4000, 4001, 4002, 4003, 4004, 4005, 4006, 4007, 4008, 4009,
    4010, 4011, 4012, 4013, 4014, 4015, 4016, 4017, 4018,
    4019, 4020,
    4100, 4101, 4102,
    4300, 4306,
    4400, 4401,
]


def command_protocol() -> Dict[str, Any]:
    """
    命令下发握手协议（来自 Sim IPT 脚本的实际时序）。

    Sim IPT 脚本执行一次命令的标准时序：

        1. setModbus('Modbus_1', 'minglingma', <命令码>)
        2. setModbus('Modbus_1', 'minglingfujiazhi', <附加值>)
        3. time.sleep(0.5)                       # 等待参数落稳
        4. setModbus('Modbus_1', 'minglingzhixing', 1)   # 拉高执行标志
        5. while True:
               A = getModbus('Modbus_1', 'minglingmafankui')
               if A == <命令码>: break           # 反馈与命令码一致才算成功
        6. setModbus('Modbus_1', 'minglingzhixing', 0)   # 撤销执行标志

    对应赛题 2.2.3「指令转发与协同调度」：
      步骤 1~2 是**指令与参数下发**，步骤 4 是**执行触发**，
      步骤 5 是**完成确认**（反馈与命令码比对），步骤 6 是**通道复位**。
    平台作为主站复刻同一时序，即可与孪生软件双向协同。

    返回结构化描述，供前端展示与答辩取证。
    """
    return {
        "signals": {
            "command_code": CMD_SIGNAL_CODE,
            "command_payload": CMD_SIGNAL_PAYLOAD,
            "executing_flag": CMD_SIGNAL_EXECUTING,
            "feedback": CMD_SIGNAL_FEEDBACK,
            "done_flag": CMD_SIGNAL_DONE,
        },
        "steps": [
            {"step": 1, "action": "set", "signal": CMD_SIGNAL_CODE,
             "desc": "下发命令码"},
            {"step": 2, "action": "set", "signal": CMD_SIGNAL_PAYLOAD,
             "desc": "下发命令附加值"},
            {"step": 3, "action": "sleep", "seconds": 0.5,
             "desc": "等待参数落稳"},
            {"step": 4, "action": "set", "signal": CMD_SIGNAL_EXECUTING,
             "value": 1, "desc": "拉高执行标志，触发执行"},
            {"step": 5, "action": "poll", "signal": CMD_SIGNAL_FEEDBACK,
             "until": "== command_code", "desc": "轮询反馈，与命令码一致才算成功"},
            {"step": 6, "action": "set", "signal": CMD_SIGNAL_EXECUTING,
             "value": 0, "desc": "撤销执行标志，复位通道"},
        ],
        "observed_command_codes": COMMAND_CODES,
        "code_groups": {
            "4000~4018": "点位/工艺相关命令（脚本中按工位号递增）",
            "4100~4102": "轴启动命令（单轴分别使能）",
            "4300/4306": "流程控制命令",
            "4400/4401": "成对出现的开始/结束命令",
        },
        "interference_signals": INTERFERENCE_SIGNALS,
    }


def signal(name: str) -> Optional[Dict[str, Any]]:
    """按名字取一条信号契约，找不到返回 None。"""
    for item in SIGNALS:
        if item["name"] == name:
            return item
    return None


def coils() -> List[Dict[str, Any]]:
    """全部开关量信号。"""
    return [s for s in SIGNALS if s["kind"] == "coil"]


def holdings() -> List[Dict[str, Any]]:
    """全部寄存器信号。"""
    return [s for s in SIGNALS if s["kind"] == "holding"]


def address_map() -> Dict[str, Any]:
    """
    生成本平台内部使用的地址映射（与 device_profile 的格式一致）。

    键名取信号的 map_key（寻址键），与通信层 _map() 的用法一致；
    这样孪生设备的档案不再手写一份映射表，而是由契约直接推导，
    保证「契约改了，档案跟着改」，不会出现两边不一致。
    """
    return {
        "coils": {s["map_key"]: s["address"] for s in coils()},
        "holding_regs": {s["map_key"]: s["address"] for s in holdings()},
        "regs_per_real": 2,
    }


def describe() -> Dict[str, Any]:
    """契约的结构化描述，供前端渲染与答辩取证。"""
    return {
        "protocol": PROTOCOL,
        "default_port": DEFAULT_PORT,
        "default_slave_id": DEFAULT_SLAVE_ID,
        "byte_order": DEFAULT_BYTE_ORDER,
        "byte_order_desc": "ABCD（高字在前）",
        "joint_signals": JOINT_SIGNALS,
        "sensor_signals": SENSOR_SIGNALS,
        "load_signals": LOAD_SIGNALS,
        "core_data_groups": CORE_DATA_GROUPS,
        "signals": SIGNALS,
        "notes": [
            "Sim IPT 作为 Modbus TCP 从站，平台作为主站",
            f"孪生联调默认端口 {DEFAULT_PORT}，与现场 PLC 仿真端口 502 可同时运行",
            "六关节角由孪生写入（HR 0~11），平台只读",
            "传感器让位到 HR 100 起，避免与关节角地址冲突",
            "负载率由电流相对变化量推算，非实测值，答辩须如实说明",
        ],
    }
