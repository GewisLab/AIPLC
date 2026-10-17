"""
设备配置模块 —— 全项目唯一的地址表定义处

【重要】所有 Modbus 地址、端口、字节序都在这里集中定义，
         其他模块一律从这里导入，禁止在别处硬编码数字。
         这样答辩时只要讲清这一个文件，整个项目的通信协议就一目了然。

         ⚠️ 本文件的 docstring 与 AGENTS.md「一、项目关键事实」下的
         地址表是**同一份内容的两处副本**，改一处必须同步另一处
         （Step53-H5 就是因为两边不一致导致排查了半天）。

地址表（与 AGENTS.md 唯一标准一致）：
  协议 Modbus TCP / IP 127.0.0.1 / 端口 502 / 从站 ID 1
  （数字孪生软件 Sim IPT 用端口 1502，见下方ADDR_JOINT_BASE 注释）

  | 变量名| 类型/地址   | 方向 | 含义     |
  | ---------------- | ---------- | ---- | -------- |
  | material_arrived   | Coil 0     | 读   | 物料到位 |
  | robot_running      | Coil 1     | 写   | 机器人启停 |
  | gripper_close      | Coil 2     | 写   | 夹爪闭合 |
  | 六关节角                | HR 0~11    | 读   | joint_a1~a6，各占 2 寄存器 |
  | velocity/accel     | HR 12~15   | 读   | 原生运动量（预留，实际走差分解算）|
  | temp_1             | HR 100~101 | 读   | 温度℃（REAL 双寄存器）|
  | voltage_1          | HR 102~103 | 读   | 电压 V（REAL 双寄存器）|
  | current_1| HR 104~105 | 读   | 电流 A（REAL 双寄存器）|

  【为什么传感器在 100 不在 0】
  2026-10-16 孪生对接时HR 0~11 改放六关节角（Sim IPT 写入），
  传感器后移到 100/102/104避免冲突。

  ⚠️ **六关节信号必须全部是 write 模式**：
  write = 机械臂把角度写给我们（我们只读）；
  read  = 读寄存器并驱动关节，**会锁死关节**且改回 write 不自动解锁
          （Step52 实测教训）。
"""

# ============ 通信参数 ============
HOST = "127.0.0.1"
PORT = 502              # 若被占用改 1502，并同步更新本文件与 AGENTS.md
SLAVE_ID = 1
TIMEOUT = 3             # 单次请求超时（秒）

# REAL 双寄存器字节序。
# 【实测结论 2026-10-15】确认为 ABCD（高字在前），
# 已用 12.5 / 25.5 / 220.0 / 3.75 往返编解码验证全部准确。
BYTE_ORDER = "ABCD"

# ============ 地址表 ============
# 线圈区（Coil）：开关量
ADDR_MATERIAL_ARRIVED = 0    # 读
ADDR_ROBOT_RUNNING = 1       # 写
ADDR_GRIPPER_CLOSE = 2       # 写

# 保持寄存器区（HR）：浮点传感器读数，每项占 2 个寄存器（16 位）
#
# 【2026-10-16 孪生对接】传感器从 0/2/4 移到 100/102/104。
# 起因（实测）：Sim IPT 每个「read」模式信号会读取指定地址并把值当作关节角，
# 原来 00000~00005 存温压流，导致「电压 220.0」被当成 A2 关节角，
# 机械臂直接被甩到异常姿态。现六个信号统一 write，
# 00000~00011 归Sim IPT 写六关节角度，我们只读，故传感器让位。
ADDR_TEMP = 100              # HR 100~101
ADDR_VOLTAGE = 102           # HR 102~103
ADDR_CURRENT = 104           # HR 104~105

# 机械臂六关节角度（Sim IPT 写入，我们读取）
# 每个关节占 2 个寄存器存一个 REAL，间隔 2，与 Sim IPT 信号表一一对应。
ADDR_JOINT_BASE = 0          # HR 0~11
JOINT_COUNT = 6
ADDR_JOINTS = [ADDR_JOINT_BASE + i * 2 for i in range(JOINT_COUNT)]

# 各占用的寄存器数量
# ⚠️ 这个常量被 device_profile.py 引用（设备档案描述里要用），
# 删掉会直接让档案模块 import 失败。别动它。
REG_COUNT_PER_REAL = 2

# 【2026-10-17 新增】机械臂原生速度 / 加速度信号地址（预留）
#
# 为什么不直接用它当主路径：
#   Sim IPT 的信号表里目前只有六关节角度，没有独立的速度/加速度信号。
#   而速度加速度完全可以由角度差分算出（见 services/motion_calc.py），
#   差分法不额外占用 Modbus 报文，不损伤 ≥10Hz 采集硬指标。
#   所以主路径走差分法解算，这两个地址只是留后门。
#
# 若日后在 Sim IPT 里找到了原生速度信号：
#   1. 加信号、模式设write、地址填下面这个值
#   2. 调 modbus_client.read_motion() 即可读到真值，与解算值互为校验
ADDR_VELOCITY_BASE = 12      # HR 12~13速度 REAL
ADDR_ACCEL_BASE = 14         # HR 14~15 加速度 REAL
MOTION_COUNT = 2             # 速度 + 加速度

# ============================================================

# ============ 性能指标（大赛要求）============
# 指令下发 <=100ms，状态回传 <=200ms，采集 >=10Hz
METRIC_CMD_MAX_MS = 100
METRIC_STATUS_MAX_MS = 200
METRIC_SAMPLE_MIN_HZ = 10

# 默认采样周期（秒）。10Hz => 0.1s
DEFAULT_SAMPLE_INTERVAL = 1.0 / METRIC_SAMPLE_MIN_HZ


def describe() -> dict:
    """
    返回地址表的结构化描述，供前端页面展示与答辩演示。

    返回的字典会直接被FastAPI 序列化成 JSON，
    所以前端可以动态渲染，不需要把地址写死在HTML 里。
    """
    return {
        "protocol": "Modbus TCP",
        "host": HOST,
        "port": PORT,
        "slave_id": SLAVE_ID,
        "byte_order": BYTE_ORDER,
        "byte_order_desc": "ABCD（高字在前）" if BYTE_ORDER == "ABCD"
                          else "CDAB（字交换）",
        "registers": [
            {"name": "material_arrived", "type": "Coil",
             "address": ADDR_MATERIAL_ARRIVED, "direction": "读",
             "unit": "", "desc": "物料到位"},
            {"name": "robot_running", "type": "Coil",
             "address": ADDR_ROBOT_RUNNING, "direction": "写",
             "unit": "", "desc": "机器人启停"},
            {"name": "gripper_close", "type": "Coil",
             "address": ADDR_GRIPPER_CLOSE, "direction": "写",
             "unit": "", "desc": "夹爪闭合"},
            {"name": "temp_1", "type": "HR",
             "address": ADDR_TEMP, "direction": "读",
             "unit": "℃", "desc": "温度（REAL 双寄存器）"},
            {"name": "voltage_1", "type": "HR",
             "address": ADDR_VOLTAGE, "direction": "读",
             "unit": "V", "desc": "电压（REAL 双寄存器）"},
            {"name": "current_1", "type": "HR",
             "address": ADDR_CURRENT, "direction": "读",
             "unit": "A", "desc": "电流（REAL 双寄存器）"},
            {"name": "joint_a1~a6", "type": "HR",
             "address": ADDR_JOINT_BASE, "direction": "读",
             "unit": "°", "desc": "六关节角度（HR 0~11，孪生软件写入）"},
            {"name": "velocity", "type": "HR",
             "address": ADDR_VELOCITY_BASE, "direction": "读",
             "unit": "°/s", "desc": "原生速度信号（预留，主路径用差分解算）"},
            {"name": "accel", "type": "HR",
             "address": ADDR_ACCEL_BASE, "direction": "读",
             "unit": "°/s²", "desc": "原生加速度信号（预留，主路径用差分解算）"},
        ],
        "metrics": {
            "cmd_max_ms": METRIC_CMD_MAX_MS,
            "status_max_ms": METRIC_STATUS_MAX_MS,
            "sample_min_hz": METRIC_SAMPLE_MIN_HZ,
        },
    }