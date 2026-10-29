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
  | load_rate          | HR 106~107 | 读   | 负载率 %（推算值，非实测）|
  | 字节序自测区| HR 110~115 | 写   | 自测暂存区，非赛题数据|

  【为什么传感器在 100 不在 0】
  2026-10-16 孪生对接时HR 0~11 改放六关节角（Sim IPT 写入），
  传感器后移到 100/102/104避免冲突。

  ⚠️ **六关节信号必须全部是 write 模式**：
  write = 机械臂把角度写给我们（我们只读）；
  read  = 读寄存器并驱动关节，**会锁死关节**且改回 write 不自动解锁
          （Step52 实测教训）。
"""

import logging
import os

logger = logging.getLogger(__name__)

# ============ 通信参数 ============
# 链路参数支持用环境变量覆盖，默认值保持与现场一致。
# 这样换一台设备、换一个端口只改变量，不改代码 ——
# 官方要求「比赛开始后不得擅自修改代码」，环境变量属于运行环境。
#
#   AIPLC_HOST       目标 IP 或主机名（默认 127.0.0.1）
#   AIPLC_PORT       Modbus TCP 端口（默认 502）
#   AIPLC_SLAVE_ID   从站号（默认 1）
#   AIPLC_TIMEOUT    单次请求超时秒数（默认 3）
#
# 注意：孪生软件（Sim IPT）链路默认走 1502，见 integration/contract.py。
# 本项目作为 Modbus 主站时，本文件的 HOST/PORT 描述当前激活的设备，
# 具体目标由设备档案（device_profile）决定，这里的值是默认档案的初值。
def _env_int(name: str, default: int) -> int:
    """读一个整数环境变量，非法值回退默认并告警。"""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        logger.warning("环境变量 %s=%r 不是整数，已回退默认值 %s",
                       name, raw, default)
        return default


HOST = os.environ.get("AIPLC_HOST", "127.0.0.1").strip() or "127.0.0.1"
PORT = _env_int("AIPLC_PORT", 502)   # 若被占用改 1502（孪生链路默认即此值）
SLAVE_ID = _env_int("AIPLC_SLAVE_ID", 1)
TIMEOUT = float(_env_int("AIPLC_TIMEOUT", 3))  # 单次请求超时（秒）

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
# 【2026-10-19 新增】负载状态参数（赛题三大核心数据之一，规则 PDF 第 75 页）
#
# ⚠️ 这是**推算值**，不是传感器实测，也不是 PLC 采集：
#   由关节电流的相对变化量反推负载占额定的百分比，原理与工业控制器
#   内部算 LoadData 一致（电机连杆参数与额定力矩曲线均为已知量）。
#   答辩时必须如实说明，不能说成「采集到的」。
ADDR_LOAD = 106              # HR 106~107 负载率 %（0=空载，100=满载）

# 字节序自测专用区（HR 110~115，写）
#
# 【为什么需要单独一段】
# 字节序自测要把「已知值」写进从站、再读回来对照。
# 若写进 HR 100~105（平台实时读取区），模拟器的波动线程每 0.5s 就会
# 覆盖掉刚写的值 —— 自测读回的可能不是自己写的东西，
# 验证过程自己毁掉了自己。
#
# 模拟器侧已把这段留作字节序自测备用区
# （fallback/modbus_slave_simulator.py 的 FLUCT_DEBUG_ADDR = 110，
# 启动横幅里也会提示「字节序自测请用 HR 110~115 备用区」）。
#
# ⚠️ 这段地址**不属于赛题数据契约**，只是自测用的暂存区：
# 现场真机若未分配这段，自测写入会失败 —— 那是如实反映真机状态，
# 不应退回去写平台的读取区（那会破坏真机的实时数据）。
ADDR_BYTEORDER_TEST = 110    # HR 110~115 字节序自测专用区（写）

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


# ============================================================
# ============ 负载率推算（平台侧唯一权威实现）============
# ============================================================
#
# 【为什么这个函数放在 device 层】
#   负载率是赛题三类核心数据之一，它的换算规则属于「设备语义」——
#   跟地址表、字节序一样，是设备层面的约定，不是业务层的策略。
#   放在这里，diagnostics（业务层）引用它，fallback 模拟器（独立脚本）
#   保持自己的实现并在此处标注必须保持一致。
#
# 【原理】与 ABB / KUKA 控制器内部算 LoadData 同理：
#   伺服电机在负载增加时，要多出力矩克服重力与摩擦，反映到电流上就是
#   「空载电流 + 负载分量」。于是固定姿态下有：
#
#       负载率(%) = (实测电流 - 空载基线) / (额定电流 - 空载基线) × 100
#
# 【数据性质 —— 答辩必须如实说明】
#   这是**推算值**，不是传感器实测、也不是真实 PLC 采集。
#   电流本身是建模值，用建模值推算出的负载率仍然是建模值。
#   说「推算值」是安全且专业的表述；一旦被追问「那电流哪来的」，
#   说「采集值」会很难看。
#
# 【⚠️ 必须与 fallback/modbus_slave_simulator.py 的 estimate_load_rate 保持一致】
#   两处公式一旦分叉，从站算出来的负载率和平台侧推算的负载率就对不上，
#   页面上的曲线与告警文案会互相矛盾。
#   backend/tests/test_load_rate.py 有一条测试专门锁住这个一致性。

#: 空载电流占额定电流的比例（典型伺服电机参数）
LOAD_IDLE_RATIO = 0.35


def estimate_load_rate(curr: float, rated_curr: float) -> float:
    """
    由关节电流推算负载率（%），返回 0.0 ~ 100.0。

    参数：
        curr        当前电流 (A)
        rated_curr  该姿态下的额定电流 (A)，即满载时的电流

    返回：负载率百分比。超过额定则钳位到 100。

    【边界行为】
        curr <= 空载基线   -> 0.0（空载或欠载）
        curr >= 额定电流   -> 100.0（满载）
        span <= 0（额定电流小于等于空载基线，参数非法）-> 0.0

    【为什么不加噪声】
        从站侧为了让曲线"有看头"加了 ±3% 正弦噪声，那是**模拟真实测量波动**
        的手段。平台侧这个函数要的是**可复算、可对账**的纯函数：
        同一个 (curr, rated_curr) 永远得到同一个结果，
        这样告警文案里的数字才能与从站侧对得上、被追问时能当场验算。
        噪声只在从站侧叠加。
    """
    if rated_curr is None or curr is None:
        return 0.0
    idle = rated_curr * LOAD_IDLE_RATIO     # 空载基线
    span = rated_curr - idle                # 负载分量可用的量程
    if span <= 0:
        return 0.0
    rate = (curr - idle) / span * 100.0
    return max(0.0, min(100.0, rate))


def describe() -> dict:
    """
    返回地址表的结构化描述，供前端页面展示与答辩演示。

    返回的字典会直接被FastAPI 序列化成 JSON，
    所以前端可以动态渲染，不需要把地址写死在HTML 里。

    【数据来源】
    寄存器清单由集成层契约（integration/contract.py）推导，
    本文件只补充「当前激活设备」的链路参数（host/port/slave_id）。
    契约是孪生链路的唯一数据源，页面显示的地址与后端实际使用的地址
    永远一致 —— 不会出现「页面写着 HR 0~11，代码里读的是别处」。

    返回结构与前端渲染约定保持一致：
      registers[] 每项含 name / type / address / direction / unit / desc
      type        取 "Coil" 或 "HR"
      direction   取 "读" 或 "写"（前端按此渲染读写标签配色）
    """
    from backend.app.integration import contract

    registers = []
    for item in contract.SIGNALS:
        is_coil = item["kind"] == "coil"
        registers.append({
            "name": item["name"],
            "type": "Coil" if is_coil else "HR",
            "address": item["address"],
            "direction": ("写" if item["direction"] == "platform_write"
                          else "读"),
            "unit": item["unit"],
            "desc": item["desc"],
        })

    return {
        "protocol": "Modbus TCP",
        "host": HOST,
        "port": PORT,
        "slave_id": SLAVE_ID,
        "byte_order": BYTE_ORDER,
        "byte_order_desc": "ABCD（高字在前）" if BYTE_ORDER == "ABCD"
                          else "CDAB（字交换）",
        "registers": registers,
        "metrics": {
            "cmd_max_ms": METRIC_CMD_MAX_MS,
            "status_max_ms": METRIC_STATUS_MAX_MS,
            "sample_min_hz": METRIC_SAMPLE_MIN_HZ,
        },
    }