# -*- coding: utf-8 -*-
# ==============================================================================
# AIPLC 虚拟产线 · 闭环搬运脚本（单文件自包含版 · 直接粘贴到 Sim IPT）
# ==============================================================================
# ⚠️ 本文件是**自动生成**的，不要手改！
#    源文件：docs/twin_scripts/aiplc_pickplace.py（双文件版）
#    生成器：tools/build_single_script.py
#    改逻辑请改源文件，然后重跑生成器。
#
# 【用途】
#   复制本文件全部内容 → 粘贴进 Sim IPT 的「脚本编辑器」运行。
#
# 【它做什么】
#   在 Sim IPT 进程内读一次 Modbus 命令通道：
#     · 有待执行命令 → 执行搬运（移到工件 → 抓取 → 移到工位 → 放下 → 回原点）
#       → 回写反馈码 HR204（与命令码一致才算成功）→ 复位触发位 → 退出
#     · 无待执行命令 → 打印场景自检信息（工件/工具坐标系/关节角/仿真状态）
#       → 退出
#
#   ⚠️ 【单次执行，不是轮询】原设计是 `while True` 死循环轮询，
#      结果把 Sim IPT 的 **GUI 主线程堵死**，界面直接卡住。
#      官方脚本全部是 `main()` 跑一次就 return（ABBStandard.py 等），
#      反射 ScriptBase 也没有定时器钩子 ⇒ 脚本必须单次执行。
#      持续闭环由**平台侧 ↔ 自研从站的六步握手**承担。
#
# 【为什么自己写 Modbus 客户端（内联在下方）】
#   官方脚本用 getModbus()/setModbus()，但这两个函数在本机不存在
#   （HedraSim.dll 缺失，import 就崩），导致反馈码恒为 0。
#   脚本跑在 Sim IPT 进程内（IronPython 2.7），装不了现代 pymodbus，
#   于是用原生 socket 手写 Modbus TCP —— 见本文件下方的 ModbusClient。
#
# 【驱动方式：官方 RobotUtil API + 运行时自标定】
#   · Lab3dCore.Lab3dPart.PartUtility.RobotUtil 是官方封装：
#       MoveTcpTarget / MoveJointsWithTcpTarget / ReachTcpTarget /
#       MoveJoints / ReachJoints /
#       GetJointsValueFromTcpTarget / GetTcpTargetFromJointsValue
#     文档明确写「如果仿真未开启，会自动开启仿真，操作完成后再关闭仿真」
#     ⇒ 自带仿真开关，比手工控制 Sim IPT 可靠。
#   · TCP 目标数组的长度与单位文档没写 ⇒ 脚本**运行时自标定**：
#       关节角 → TCP目标 → 平移+δ → 反算关节角 → 变了才算对（闭环验证）。
#   · 兜底 Common.DragTcpFromDragFrame：**单位是毫米**。
#
# 【★ 单位陷阱（现场故障根因）】
#   官方示例 settcpposition.py / getmatrix.py 里的 `mat[12] /= 1000`、`*= 1000`
#   是给 **rj（HedraSim）通道**用的 —— **那套是米**。
#   Lab3dCore.Common 这套**吃的是毫米**。
#   两套混用 ⇒ 坐标缩小 1000 倍 ⇒ 机器人几乎不动
#   ⇒ 现场表现就是「点了启动没反应」。**Common 路径不要除 1000。**
#
# 【目标坐标（基座系，mm）】
#   工件 Cuboid_1 相对基座 = (-387.1412, 1354.0158, 0)
#   工位 工作台    相对基座 = ( 933.8835,       0, 0)
#   （探针 3 实测 + 算术验证：GetTcpDragFrame(mgr,'Tool_1',Base_1)
#     恰等于 Tool_1 世界坐标 − 基座坐标 ⇒ 第三参数是参考系）
#
# 【Python 2 / 3 双兼容】
#   Sim IPT 内嵌解释器是 IronPython 2.7，但本文件刻意只用两边都合法的语法
#   （except X as e / print(...)），这样也能在本地 Py3 下做回归测试。
# ==============================================================================

import socket
import struct
import sys
import time

# ⚠️【2026-10-27】**`import clr` 不能放模块顶层**。
#   `clr` 是 Sim IPT 注入的模块，只在它的进程里存在；
#   放顶层 ⇒ 模块加载就抛 ModuleNotFoundError ⇒ main() 根本没被调用
#   ⇒ 现场表现是「点启动完全没反应」且无任何线索。
#   源文件里已经在 get_scene() 内部导入，本生成器**不再重复注入**。
#   （tools/check_sim_scripts.py 会静态拦这个问题。）

# -*- coding: utf-8 -*-
# ★★ 双文件版（自包含）—— 与 lite 版逻辑完全一致
#   ★ 由 tools/sync_drive_logic.py 从 lite 版生成，**不要手改**
#   （历史上手改过，导致 move_tcp_dragframe 有 10 份重复定义）
# ==============================================================================
#  孪生搬运 · 极简启动版（给 Sim IPT 内置脚本编辑器用）
# ==============================================================================
#  【为什么有这个文件】
#  完整版 aiplc_pickplace_single.py 有 1200 行 / 37KB，
#  万一 Sim IPT 编辑器加载大文件出问题，现场就废了。
#  本文件是**同一套逻辑的精简版**：
#    · 删掉大段历史注释（逻辑一行没改）
#    · 关键信息浓缩成短注释
#    · 目标：足够小，稳进编辑器
#
#  【和完整版的关系】
#  逻辑完全一致（由 backend/tests/test_pickplace_logic.py 同一套断言验证）。
#  完整版留在 docs/twin_scripts/ 供答辩讲解用；
#  这个精简版专供「粘贴/打开进 Sim IPT」。
#
#  【坐标（探针3/4 实测，基座系 mm）】
#    工件 Cuboid_1 = (-387.1412, 1354.0158, 0)
#    工位 工作台    = ( 933.8835,       0, 0)
#  【TCP 目标契约（探针4 实测）】
#    16 元素 4x4 矩阵展开，平移在 [12][13][14]，单位毫米，基座系
# ==============================================================================


#: 日志输出路径。
#: ⚠️【2026-10-27 17:38】**带时间戳**，否则每次运行都覆盖上一份
#:    ⇒ 排查「上次到底跑到哪」时看不到历史。
#:    同时把最新一份复制到 pickplace_log.txt，方便监控脚本读固定路径。
#: ★ 可用环境变量 AIPLC_LOG_OUT 覆盖（本地回归测试用；
#:   否则测试会写到真实路径，测试读不到 ⇒ 假失败）。
import os as _os_mod
import time as _time_mod
_TS = _time_mod.strftime('%H%M%S')
OUT = _os_mod.environ.get('AIPLC_LOG_OUT') or \
    r'D:\机器人大赛\pickplace_log_%s.txt' % _TS
OUT_LATEST = _os_mod.environ.get('AIPLC_LOG_LATEST') or \
    r'D:\机器人大赛\pickplace_log.txt'
result = ["OK", None, "None"]

# ★★ 脚本版本戳 —— **每次改脚本都要改这里**
#    用途：日志里打出来，一眼就知道 Sim IPT 跑的是哪一版。
#    背景：2026-10-27 用户重跑后报错一字不差 ——
#    磁盘文件已修好，但 Sim IPT 编辑器里还是**旧缓冲区内容**，
#    改磁盘它不知道 ⇒ 白跑一趟还以为是修复无效。
#    ⇒ 有版本戳就能立刻分辨「没生效」还是「真没修好」。
SCRIPT_VERSION = 'v19-20261027-2310'

# ---- 配置 ----
MODBUS_HOST = '127.0.0.1'
MODBUS_PORT = 1502
MODBUS_UNIT = 1
# ★★ 命令通道（HR200 起）与触发位
#:
#: 【协议】2026-10-27 20:30 改版 —— **不再用「一次性触发位」判断有无命令**
#:
#:   旧协议：平台写 HR200=cmd + 拉高 Coil5 ⇒ 孪生看到 trigger=True 才执行
#:          ⇒ 脚本执行完复位 Coil5 ⇒ **第二次点【启动】必然空转**
#:          ⇒ 用户问「为什么不是每次点启动都能成功」（2026-10-27 20:27）
#:
#:   v12 协议：HR200 不清零 ⇒ 执行完就没命令了 ⇒ 第二次点【启动】仍空转
#:          （用户实测反馈：「还是只动了一次」，2026-10-27 20:40）
#:
#:   ★★ v13 协议（最终）：**用「完成码」区分新旧命令**
#:          · HR200（命令码）= 平台写的命令，**永不 clear**
#:          · HR206（完成码）= 上次**已成功执行**的命令码
#:          · 判定：`HR200 != HR206` ⇒ 这是**新命令** ⇒ 执行
#:          · 执行完写 HR206 = HR200（标记已处理）
#:
#:   ⇒ **平台写一次命令码，之后每次点【启动】都能重复执行**（演示随便来），
#:      平台想换命令时改写 HR200 即可。
#:   ⇒ 反馈码 HR204 单独用，表示本次执行结果。
HR_CMD_CODE = 200        # 命令码：平台写，**不清**（=「最近一次下发的命令」）
HR_CMD_FEEDBACK = 204    # 反馈码：本次执行的命令码（成功）或 0（失败）
HR_CMD_DONE = 206        # 完成码：**上次已成功执行的命令码**
COIL_CMD_EXECUTING = 5   # 触发位：仅作**状态指示**（平台可读），不再用于判定
CMD_PICK_PLACE = 4001     # 完整搬运（抓取 + 搬运 + 放下）
CMD_GO_HOME = 4002        # 回原点
CMD_GRASP_ONLY = 4003     # ★ 只抓取（走到工件处夹住，不搬走）
CMD_RELEASE_ONLY = 4004   # ★ 只放下（把手上物料放到工位）
ROBOT_NAME = 'IRB 2600-12/1.85'
WORKPIECE_NAME = 'Cuboid_1'
STATION_NAME = '工作台'

#: 运行时缓存的当前 TCP 矩阵（定位与插值都要用）
POSE_CACHE = {'tcp': None}

# 基座系目标坐标 (mm)
#: ★★【2026-10-27 23:00】**坐标改为运行时自动定位**（不再硬编码）
#:
#: 【为什么必须改】
#:   硬编码值 (-387.1412, 1354.0158) 是早期探针的局部测量，
#:   **参照系从未验证过** ⇒ 探针19b 实测：IK 往返误差 **129.9mm**，
#:   且解出的腕角 152.9°（腕部翻跟头）⇒ 就是现场截图里的怪姿态。
#:   ⇒ **场景一摆，硬编码就废** ⇒ 必须运行时读。
#:
#: 【运行时定位的依据（探针21/22 实测）】
#:   · Base_1 世界平移 = (0,0,0) ⇒ **基座系原点 = 世界系原点**
#:   · 工作台 世界平移 = (617.483, 0, 0)
#:   · 工件 Cuboid_1 是「工作台」的**子节点**（探针17 场景树）
#:   · 工具朝下 ⇒ TCP 必须在 **Y=0 平面**（探针19b 扫描结论）
#:
#: 【占位值】下面的 PICK_XYZ / PLACE_XYZ 只是**兜底**，
#:   运行时若能定位到真实位置，会被覆盖（见 locate_scene_targets）。
PICK_XYZ = (-387.1412, 1354.0158, 0.0)
PLACE_XYZ = (933.8835, 0.0, 0.0)

#: ★★【2026-10-27 22:20】**TCP 原位高度**（探针17/18 实测：关节全0 时
#:   TCP 平移 = [1030.000, 0.000, **1460.000**]）
#:
#: 【★★ 这是「后仰」的真正根因 —— 之前一直算错高度！】
#:   旧代码：`pick_at = (PICK_XYZ[0], PICK_XYZ[1], PICK_XYZ[2] + GRASP_DZ)`
#:         = (-387.141, 1354.016, **30.000**)   ← TCP 目标 Z 只有 30mm！
#:   而 TCP 原位在 Z=**1460mm** ⇒ 机械臂要**趴到地上 1400mm** 去抓
#:   ⇒ 视觉上就是「后仰/趴下」（用户 21:34 截图正是这个姿态）
#:
#: 【正确算法】所有高度都是**相对 TCP 原位的偏移**：
#:     上方位 Z = TCP_HOME_Z - APPROACH_DZ   = 1460 - 250 = 1210
#:     抓取位 Z = TCP_HOME_Z - GRASP_DZ      = 1460 - 30  = 1430
TCP_HOME_Z = 1460.0
APPROACH_DZ = 250.0     # 上方位比抓取位高多少（毫米）
GRASP_DZ = 30.0         # 抓取位比 TCP 原位低多少（毫米）
PLACE_DZ = 30.0         # 放置位比 TCP 原位低多少（毫米）
REL_HOME_JOINTS = [0.0] * 6   # 回原点目标（度），与双文件版同名
#: ★★【2026-10-27 17:45】**自建插值的步数与每步间隔**
#:
#: 为什么要插值：`ReachJoints` 是**瞬时到位**（直接设定关节角，0.2s 返回），
#: 六步搬运全程 ≈ 1 秒 ⇒ **肉眼几乎看不见** ⇒ 现场演示像是「没反应」。
#: ⇒ 自己在 `ReachJoints` 之前插几帧，逐帧 sleep ⇒ 运动有过程，看得清。
#:
#: ★ 为什么不直接用官方的 `Move*`（自带插值动画）：
#:   探针14 实测 MoveTcpTarget / MoveJointsWithTcpTarget /
#:   MoveTcpTargetWithJoints **全部阻塞**（要等仿真循环推进，
#:   而脚本在 GUI 线程同步执行 ⇒ 死等）⇒ 官方动画在脚本里用不了。
#: ⇒ 自己插值是**唯一可行**的平滑方案。
#: ★ 本地回归测试时置 1（跳过插值里的 sleep）—— 见 reach_joints_interp 里的说明
SKIP_INTERP_SLEEP = bool(_os_mod.environ.get('AIPLC_SKIP_INTERP_SLEEP'))

#: （旧的固定 12 帧插值参数已废弃 ⇒ 改用下面的 TRAJ_* 轨迹规划器）

# ══════════════════════════════════════════════════════════════
#  轨迹规划 v2（内联版 traj_plan_v2.py —— 2026-10-27 21:40）
#  ★ 笛卡尔直线(LIN) + 关节点到点(PTP) 混合
# ══════════════════════════════════════════════════════════════
#:
#: 【为什么 v1（纯关节空间）会「后仰」—— 用户 21:34 实测反馈】
#:   v1 在关节空间同步插值：A1 0→-68°、A2 0→+83°、A3 0→-60° 同步推进
#:   ⇒ 两个转动轴同时大幅旋转 ⇒ TCP 走出**弧线**
#:   ⇒ 视觉上机械臂先「往后仰」再绕到目标 ⇒ **后仰式运动**
#:
#: 【真实工业机器人的标准做法】
#:   · PTP（点到点）：关节空间插值，TCP 走弧线，**最快** ⇒ 用于大范围转位
#:   · LIN（直线）：笛卡尔空间插值，TCP 走**直线**，姿态不变
#:                   ⇒ 用于接近/离开/插入（垂直下降）
#:   ⇒ 正确做法是**分段混合**，不是全程一个模式。

#: ★★【2026-10-27 22:10】**固定抓取姿态**（工具 Z 轴朝下）
#:
#: 【为什么必须固定】
#:   v16 之前 `build_tcp_target` 用「**姿态沿用当前值**」——
#:   每段运动的目标姿态 = 上一段结束时的姿态 ⇒ **姿态逐段漂移**
#:   ⇒ 反算关节角出现腕部翻转（实测 A4/A5/A6 摆动 ±95~107 度）
#:   ⇒ 视觉上机械臂「后仰」（探针17 F 段：PTP 时 TCP 的 X 摆动 1764mm）
#:
#: 【探针18 实测】
#:   抓取姿态矩阵（3x3 行主序）=
#:       [  0.0000   0.0000  -1.0000]
#:       [  0.0000   0.0000   1.0000]
#:       [  0.0000   0.0000   1.0000]
#:   ⇒ 工具 Z 轴朝下（-Z 方向是工具前进方向）
#:
#: 【固定姿态后的效果（探针18 C 段实测）】
#:   工件上方: [-70.78, -64.22, -81.77,  78.96, 105.84,  54.45]
#:   抓取位:   [-70.78, -58.12, -81.77,  77.34, 104.59,  48.27]
#:   工位上方: [ -0.00,  -5.98,  23.53,  -0.00, -17.55,   0.00]
#:   放置位:   [ -0.00,  -6.33,   8.10,  -0.00,  -1.76,   0.00]
#:   ⇒ A4/A5/A6 **不再翻转**（从 ±95~107 度变成 54→0 的连续变化）★
GRASP_POSE = [
    0.0000, 0.0000, -1.0000,
    0.0000, 0.0000, 1.0000,
    0.0000, 0.0000, 1.0000,
    0.0000, 0.0000, 0.0000,
]

#: ★★【2026-10-27 22:10】**真实速度限制**（探针18 实测 GetJointsVelLimits）
#:   原值（rad/s）= [1.75, 1.75, 1.75, 3.60, 3.60, 5.00]
#:   换算（度/秒）= [100.3, 100.3, 100.3, 206.3, 206.3, 286.5]
#:   ⇒ A1~A3（大臂）只有 100 度/秒，A4~A6（腕部）快得多
#:   ⇒ **帧数由「最慢关节按限速所需时间」决定**，而不是拍脑袋的固定值
JOINT_VEL_LIMITS_DEG = [100.3, 100.3, 100.3, 206.3, 206.3, 286.5]

#: 演示用的速度缩放（1.0 = 真实限速；小于 1 更慢，便于评委看清）
TRAJ_SPEED_SCALE = 0.85

#: ── 关节空间(PTP)参数 ──
TRAJ_PTP_MAX_DEG_PER_FRAME = 5.0     # 每帧最大关节变化（度）
TRAJ_PTP_MIN_FRAMES = 6
TRAJ_PTP_MAX_FRAMES = 40
TRAJ_PTP_FRAME_INTERVAL = 0.055       # 每帧间隔（秒）

#: ── 笛卡尔空间(LIN)参数 ──
TRAJ_LIN_MAX_MM_PER_FRAME = 18.0     # 每帧最大 TCP 直线位移（毫米）
TRAJ_LIN_MIN_FRAMES = 6
TRAJ_LIN_MAX_FRAMES = 40
TRAJ_LIN_FRAME_INTERVAL = 0.055       # 每帧间隔（秒）
TRAJ_LIN_KEEP_ORIENTATION = True      # LIN 段保持起点姿态（真实机器人行为）

#: ── 何时用 LIN / 何时用 PTP ──
#: 直线距离小于这个值（毫米）⇒ 用 LIN（笛卡尔直线）
#: 超过 ⇒ 用 PTP（关节空间，更快，且转位本来就不需要直线）
TRAJ_LIN_MAX_DIST_MM = 400.0


def _traj_smoothstep(t):
    """S 曲线 s(t)=3t²-2t³：s(0)=0,s(1)=1,s'(0)=s'(1)=0 ⇒ 起步/停止平滑。"""
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return t * t * (3.0 - 2.0 * t)


def _traj_frames_ptp(cur, tgt):
    """关节空间插值（PTP）：按行程分配时间 + S 曲线。"""
    nj = min(len(cur), len(tgt))
    if nj == 0:
        return []
    deltas = []
    for k in range(nj):
        try:
            deltas.append(float(tgt[k]) - float(cur[k]))
        except Exception:
            deltas.append(0.0)
    d_max = 0.0
    for d in deltas:
        if abs(d) > d_max:
            d_max = abs(d)
    if d_max < TRAJ_MIN_MOVE_DEG:
        return [[float(tgt[k]) for k in range(nj)]]

    # ★★【2026-10-27 22:10】**按真实速度限制算帧数**
    #   探针18 实测 GetJointsVelLimits = [100.3, 100.3, 100.3,
    #                                      206.3, 206.3, 286.5] 度/秒
    #   ⇒ 总时长由**最慢的那个关节**决定：
    #       T = max_k |Δ_k| / limit_k
    #   ⇒ 帧数 = T / 每帧间隔
    #   ⇒ 这样既**不超速**（真实机器人做不到更快），
    #     又**各关节同时到位**（不会快的早早停下等慢的）
    n = 0
    try:
        t_need = 0.0
        for k in range(nj):
            lim = JOINT_VEL_LIMITS_DEG[k] if k < len(JOINT_VEL_LIMITS_DEG)                 else 100.0
            if lim <= 0:
                lim = 100.0
            tk = abs(deltas[k]) / (lim * TRAJ_SPEED_SCALE)
            if tk > t_need:
                t_need = tk
        n = int(t_need / TRAJ_PTP_FRAME_INTERVAL) + 1
    except Exception:
        n = int(d_max / TRAJ_PTP_MAX_DEG_PER_FRAME) + 1
    if n < TRAJ_PTP_MIN_FRAMES:
        n = TRAJ_PTP_MIN_FRAMES
    if n > TRAJ_PTP_MAX_FRAMES:
        n = TRAJ_PTP_MAX_FRAMES

    t_arrive = []
    for d in deltas:
        ad = abs(d)
        t_arrive.append((ad / d_max) if d_max > 0 else 1.0)
        if ad < 1e-9:
            t_arrive[-1] = 1.0

    frames = []
    for i in range(1, n + 1):
        t = float(i) / n
        frame = []
        for k in range(nj):
            ta = t_arrive[k]
            u = 1.0 if ta <= 1e-9 else min(t / ta, 1.0)
            u = _traj_smoothstep(u)
            frame.append(float(cur[k]) + deltas[k] * u)
        frames.append(frame)
    return frames


def _traj_frames_lin(cur_tcp, tgt_tcp, ik_fn, cur_joints):
    """
    笛卡尔直线插值（LIN）—— 每帧在 TCP 空间直线插值后**反解 IK**。

    【姿态】只插值平移(12/13/14)，旋转矩阵保持起点值 ⇒ 纯平移，姿态不变
           （这正是真实工业机器人 LIN 的行为）
    【鲁棒】任何一帧 IK 失败 ⇒ 整体退回关节空间 PTP（保证能到位，不卡死）
    【返回】(frames, mode)  mode ∈ 'LIN' / 'PTP' / 'FAIL'
    """
    try:
        c = [float(x) for x in cur_tcp]
        t = [float(x) for x in tgt_tcp]
    except Exception:
        return [], 'FAIL'
    try:
        dx, dy, dz = t[12] - c[12], t[13] - c[13], t[14] - c[14]
        dist = (dx * dx + dy * dy + dz * dz) ** 0.5
    except Exception:
        return [], 'FAIL'
    if dist < 0.5:
        return [], 'FAIL'

    n = int(dist / TRAJ_LIN_MAX_MM_PER_FRAME) + 1
    if n < TRAJ_LIN_MIN_FRAMES:
        n = TRAJ_LIN_MIN_FRAMES
    if n > TRAJ_LIN_MAX_FRAMES:
        n = TRAJ_LIN_MAX_FRAMES

    # ★★【2026-10-27 22:10】姿态用**固定的抓取姿态**（不是起点姿态）
    #   起点姿态可能是「上一段漂移后的姿态」⇒ 用它做 LIN 的姿态
    #   ⇒ 又会漂移。固定抓取姿态 ⇒ 每次 LIN 都是纯平移、姿态恒定。
    frames = []
    for i in range(1, n + 1):
        frac = _traj_smoothstep(float(i) / n)
        mid = list(c)
        for k in range(16):
            if k < 12:
                # ★ 固定抓取姿态（目标与起点都用它 ⇒ 纯平移）
                mid[k] = GRASP_POSE[k] if k < len(GRASP_POSE) else c[k]
            else:
                mid[k] = c[k] + (t[k] - c[k]) * frac
        try:
            j = ik_fn(mid)
        except Exception:
            break
        if not j:
            break
        frames.append([float(x) for x in j])

    if not frames:
        if cur_joints is not None:
            return _traj_frames_ptp(cur_joints, cur_joints), 'PTP'
        return [], 'FAIL'
    try:
        j_end = ik_fn(t)
        if j_end:
            frames[-1] = [float(x) for x in j_end]
    except Exception:
        pass
    return frames, 'LIN'


# ══════════════════════════════════════════════════════════════
#  轨迹规划 v1（内联版 traj_plan.py —— 2026-10-27 21:20 优化）
# ══════════════════════════════════════════════════════════════
#: ★ 每帧最大关节变化（度）= 速度上限。
#:   实测对比：18 度/帧 → 109° 只要 6 帧（0.33 秒）⇒ 一闪而过；
#:             5 度/帧 → 17 帧（0.94 秒）⇒ 起步/停止平滑，视觉最自然。
TRAJ_MAX_DEG_PER_FRAME = 5.0
TRAJ_MIN_FRAMES = 6
TRAJ_MAX_FRAMES = 40
TRAJ_FRAME_INTERVAL = 0.055    # 每帧间隔（秒）
TRAJ_USE_SMOOTHSTEP = True     # S 曲线加减速（起步/停止速度为零）
TRAJ_MIN_MOVE_DEG = 1.0        # 小于这个角度直接到位


def _traj_smoothstep(t):
    """S 曲线 s(t)=3t²-2t³：s(0)=0,s(1)=1,s'(0)=s'(1)=0 ⇒ 起步/停止平滑。"""
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return t * t * (3.0 - 2.0 * t)


def _traj_frames(cur, target):
    """
    生成关节空间插值帧序列（**按行程分配时间 + S 曲线**）。

    【与 v14 的差别】
    v14：所有关节按同比例同步走（快的早早等终点）
    现在：关节 k 的到达时刻 T_k = |Δ_k| / max|Δ|
          ⇒ 变化小的先到并等待，变化大的最后到 ⇒ **同时到位**

    【返回值】帧列表（不含起点，含终点）；每帧是一组关节角
    """
    nj = min(len(cur), len(target))
    if nj == 0:
        return []
    deltas = []
    for k in range(nj):
        try:
            deltas.append(float(target[k]) - float(cur[k]))
        except Exception:
            deltas.append(0.0)
    d_max = 0.0
    for d in deltas:
        if abs(d) > d_max:
            d_max = abs(d)
    if d_max < TRAJ_MIN_MOVE_DEG:
        return [[float(target[k]) for k in range(nj)]]

    n = int(d_max / TRAJ_MAX_DEG_PER_FRAME) + 1
    if n < TRAJ_MIN_FRAMES:
        n = TRAJ_MIN_FRAMES
    if n > TRAJ_MAX_FRAMES:
        n = TRAJ_MAX_FRAMES

    # 每个关节的到达时刻（0~1）
    t_arrive = []
    for d in deltas:
        ad = abs(d)
        t_arrive.append((ad / d_max) if d_max > 0 else 1.0)
        if ad < 1e-9:
            t_arrive[-1] = 1.0

    frames = []
    for i in range(1, n + 1):
        t = float(i) / n
        frame = []
        for k in range(nj):
            ta = t_arrive[k]
            if ta <= 1e-9:
                u = 1.0
            else:
                u = t / ta
                if u > 1.0:
                    u = 1.0
            if TRAJ_USE_SMOOTHSTEP:
                u = _traj_smoothstep(u)
            frame.append(float(cur[k]) + deltas[k] * u)
        frames.append(frame)
    return frames


#: 每次运动后的等待（秒）
#: ⚠️【2026-10-27 17:15】ReachJoints 是**瞬时到位**（探针14 实测 0.2s 返回），
#:    原值 1.0 秒 × 5 步 = 5 秒，测试会超时 ⇒ 降到 0.15。
MOVE_SETTLE = 0.15

_LOG = []

def log(msg):
    """
    记一条日志。

    ⚠️【2026-10-27 17:00】**不要用 print 输出到控制台**。
       Python 2 的 print 语句绕过 `sys.stdout` 的替换
       （IronPython 同理）⇒ 就算把 sys.stdout 指向 DEVNULL 也拦不住。
       ⇒ 日志一多就填满控制台/管道缓冲区 ⇒ print 永久阻塞
       ⇒ 脚本看起来「卡在最后一步」。
    ⇒ 现在：**只进内存列表**，由 flush_log() 统一落盘。
       需要看控制台时用 flush_log 的文件，或在 Sim IPT 的输出窗格看。
    """
    try:
        _LOG.append(msg)
    except Exception:
        pass


def flush_log():
    """
    落盘。IronPython 2.7 不支持 gbk ⇒ utf-8 优先，逐级降级。
    一次 write(整串) 遇中文会在 close() 刷缓冲时炸 ⇒ 文件变 0 字节。
    必须用 open(OUT,'wb') 二进制模式。
    """
    lines = list(_LOG)
    for enc in ('utf-8', 'gb18030', 'gbk'):
        try:
            encoded = []
            for line in lines:
                if isinstance(line, bytes):
                    encoded.append(line)
                    continue
                try:
                    encoded.append(line.encode(enc))
                except Exception:
                    encoded.append(None)
        except Exception:
            continue
        if any(b is None for b in encoded):
            continue
        try:
            f = open(OUT, 'wb')
        except Exception:
            continue
        try:
            for b in encoded:
                if not b.endswith(b'\n'):
                    b = b + b'\n'
                f.write(b)
            f.close()
            # ★ 同时写一份「最新」到固定路径，方便监控脚本读
            try:
                f2 = open(OUT_LATEST, 'wb')
                for b in encoded:
                    if not b.endswith(b'\n'):
                        b = b + b'\n'
                    f2.write(b)
                f2.close()
            except Exception:
                pass
            return
        except Exception:
            try:
                f.close()
            except Exception:
                pass
    try:
        f = open(OUT, 'wb')
        for idx, line in enumerate(lines):
            try:
                b = line if isinstance(line, bytes) else \
                    ('[enc-fail] %s' % line).encode('ascii', 'replace')
                if not b.endswith(b'\n'):
                    b = b + b'\n'
                f.write(b)
            except Exception:
                try:
                    f.write(b'(write-failed line %d)\n' % idx)
                except Exception:
                    pass
        f.close()
    except Exception:
        pass


def fmt(v):
    try:
        return '[' + ', '.join(['%.3f' % float(x) for x in v]) + ']'
    except Exception:
        return str(v)


def mkarr(vals):
    """
    造真正的 System.Array[float]。
    IronPython 不会自动把 list 转 Double[]（实测报 expected Array[float]）。
    System 不可用时降级为 list（本地 mock 场景）。
    """
    try:
        import System
        return System.Array[float]([float(x) for x in vals])
    except Exception as e:
        log('  mkarr 降级为 list（System 不可用: %s）'
            % str(e).split('\n')[0][:60])
        return [float(x) for x in vals]


# ==============================================================================
#  Modbus TCP 客户端（内联，不能 import 外部模块）
# ==============================================================================
class ModbusClient(object):
    """
    极简 Modbus TCP 客户端（内联，不能 import 外部模块）。

    ⚠️⚠️ 【协议细节，2026-10-27 修正】第一版自己写的实现有**三处**协议错误，
       导致脚本卡在「读取命令通道」这一步（日志到此为止）：
         1. **MBAP 少了 unit_id** —— MBAP 是 7 字节：
            [tid_hi, tid_lo, pid_hi, pid_lo, len_hi, len_lo, unit_id]
            少一个字节 ⇒ 从站解析错位 ⇒ 无响应 ⇒ 读超时。
         2. **响应解析偏移错** —— `_transact` 返回的是**含功能码**的响应体：
            body[0]=功能码, body[1]=字节数, body[2:2+n]=数据。
            第一版把 body[0] 当成数据 ⇒ 读出来的全是错的。
         3. **异常码判断错** —— 异常响应是 body[0] & 0x80，
            异常码在 body[1]，不是 body[1] 当字节数。
       ⇒ 修法：**直接沿用 mbmini.py 的成熟实现**（那份是现场实测通的）。
    """

    def __init__(self, host, port, unit=1, timeout=5.0):
        self.host = host
        self.port = port
        self.unit = unit
        self.timeout = timeout
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect((host, port))
        self.tid = 0

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass

    def _recv_exact(self, n):
        buf = b''
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise IOError('连接被关闭')
            buf += chunk
        return buf

    def _transact(self, pdu):
        """发一帧收一帧，返回响应 PDU（含功能码，不含 MBAP）。"""
        self.tid = (self.tid + 1) & 0xFFFF
        # ★ MBAP 7 字节，最后一个字节是 unit_id
        head = struct.pack('>HHHB', self.tid, 0, len(pdu) + 1, self.unit)
        self.sock.sendall(head + pdu)
        rsp_head = self._recv_exact(7)
        tid, pid, length, uid = struct.unpack('>HHHB', rsp_head)
        if pid != 0:
            raise IOError('协议标识异常: %d' % pid)
        if length < 2:
            raise IOError('响应长度异常: %d' % length)
        body = self._recv_exact(length - 1)
        fc = ord(body[0:1])     # ★ ord：IronPython 的 str[0] 返回 str 不是 int
        if fc & 0x80:
            if len(body) < 2:
                raise IOError('异常响应不完整')
            raise IOError('从站异常码 %d (功能码 %d)'
                          % (ord(body[1:2]), fc & 0x7F))
        return body

    def read_hr(self, addr, count=1):
        """读保持寄存器（FC03）。返回整数列表。"""
        pdu = struct.pack('>BHH', 3, addr, count)
        body = self._transact(pdu)
        n = ord(body[1:2])               # ★ ord：IronPython 的 str[i] 不是 int
        data = body[2:2 + n]             # ★ 数据从 body[2] 开始
        if len(data) < n:
            raise IOError('响应数据不完整')
        return list(struct.unpack('>%dH' % (n // 2), data))

    def read_coil(self, addr):
        """读单个线圈（FC01）。"""
        pdu = struct.pack('>BHH', 1, addr, 1)
        body = self._transact(pdu)
        return bool(ord(body[2:3]) & 0x01)   # ★ ord + 数据从 body[2] 开始

    def write_hr(self, addr, value):
        """写单个保持寄存器（FC06）。"""
        pdu = struct.pack('>BHH', 6, addr, value & 0xFFFF)
        self._transact(pdu)
        return True

    def write_coil(self, addr, on):
        """写单个线圈（FC05）。"""
        pdu = struct.pack('>BHH', 5, addr, 0xFF00 if on else 0x0000)
        self._transact(pdu)
        return True


# ==============================================================================
#  场景访问
# ==============================================================================
def get_scene():
    """返回 (World, ObjectSet)。import clr 放这里（不能放模块顶层）。"""
    import clr
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    world = Lab3dCore.Lab3dPart.World.CurrentWorld
    return world, world.GetObjectSet()


def get_robot_manager(oset):
    """从 ActionList 里认出 RobotManager。"""
    robot = oset.FindPartByName(ROBOT_NAME)
    if robot is None:
        log('!! 找不到机器人 %s' % ROBOT_NAME)
        return None, None
    for i in range(len(robot.ActionList)):
        act = robot.ActionList[i]
        try:
            if act.ActionType == 'RobotManager':
                return robot, act
        except Exception:
            pass
    log('!! 机器人上没有 RobotManager 动作')
    return robot, None


def read_joints(mgr):
    """读关节角。Joint part 没有 jointValue 字段（探针4 实测），只能用这个。"""
    try:
        vals = mgr.GetJointsValue()
        if vals is not None and len(vals) > 0:
            return [float(x) for x in vals]
    except Exception as e:
        log('  GetJointsValue err: %s' % e)
    return None


def find_mount_point(mgr, oset):
    """
    找抓取挂载点。
    探针4 实测：场景里没有 Flange/TCP/Tool_* 节点；
    唯一正确的是 RobotUtil.GetCurrentTool(mgr) 返回的 Tool_1（与法兰重合）。
    """
    try:
        import Lab3dCore
        RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
        t = RobotUtil.GetCurrentTool(mgr)
        if t is not None:
            log('  末端挂载点 [GetCurrentTool] = %s' % getattr(t, 'PartName', '?'))
            return t
    except Exception as e:
        log('  GetCurrentTool err: %s' % str(e).split('\n')[0][:80])
    for nm in ('IRB 2600-12/1.85::Flange', 'IRB 2600-12/1.85::Tool_1',
               'Flange', 'TCP', 'Tool_1'):
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is not None:
            log('  末端挂载点 [按名 %s]' % nm)
            return p
    return None


# ==============================================================================
#  TCP 目标自标定
# ==============================================================================
class TcpCal(object):
    """
    TCP 目标契约（探针4 实测）：16 元素 4x4 矩阵展开，
    平移在 [12][13][14]，单位毫米，基座系。
    scale = 目标数组 1 单位对应多少毫米（毫米制 = 1.0）。
    """
    def __init__(self):
        self.ok = False
        self.length = 0
        self.pos_idx = (12, 13, 14)
        self.scale = 1.0
        self.base_tcp = None
        self.joints = None
        self.note = 'not calibrated'


def calibrate_tcp(mgr, RobotUtil):
    """运行时标定长度与单位。闭环判定：平移+10 → 反算关节角 → 变了才算对。"""
    cal = TcpCal()
    cal.joints = read_joints(mgr)
    if cal.joints is None:
        cal.note = 'cannot read joints'
        return cal

    tcp = None
    for label, arg in (('Array', mkarr(cal.joints)), ('list', cal.joints)):
        try:
            r = RobotUtil.GetTcpTargetFromJointsValue(mgr, arg, None)
            if r is not None and len(r) >= 3:
                tcp = [float(x) for x in r]
                log('  标定：GetTcpTargetFromJointsValue(%s) len=%d' % (label, len(tcp)))
                break
        except Exception as e:
            log('  标定：GetTcpTargetFromJointsValue(%s) err: %s'
                % (label, str(e).split('\n')[0][:90]))
    if tcp is None:
        cal.note = 'GetTcpTargetFromJointsValue failed'
        return cal

    cal.length = len(tcp)
    cal.base_tcp = tcp
    pos_idx = (12, 13, 14) if cal.length == 16 else (0, 1, 2)
    try:
        mag = max(abs(float(tcp[i])) for i in pos_idx)
    except Exception:
        mag = 0.0
    scales = [1.0] if mag > 50.0 else ([1000.0] if mag < 5.0 else [1.0, 1000.0])
    log('  标定：平移下标=%s 量级=%.3f scale候选=%s' % (pos_idx, mag, scales))

    for sc in scales:
        test = list(tcp)
        try:
            test[pos_idx[0]] = float(test[pos_idx[0]]) + 10.0
        except Exception:
            continue
        try:
            j2 = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(test), None)
            if j2 is None or len(j2) < len(cal.joints):
                continue
            j2 = [float(x) for x in j2]
        except Exception as e:
            log('  标定：GetJointsValueFromTcpTarget err: %s'
                % str(e).split('\n')[0][:80])
            continue
        delta = 0.0
        for i in range(len(cal.joints)):
            d = abs(cal.joints[i] - j2[i])
            if d > delta:
                delta = d
        log('  标定：scale=%-7s 关节角变化 %.4f 度 %s'
            % (sc, delta, 'OK' if delta > 0.001 else '无效'))
        if delta > 0.001:
            cal.pos_idx = pos_idx
            cal.scale = sc
            cal.ok = True
            cal.note = 'len=%d pos_idx=%s scale=%s' % (cal.length, pos_idx, sc)
            log('  ★ 标定成功：%s' % cal.note)
            return cal
    cal.note = 'no scale changed joints'
    log('  标定失败')
    return cal


def locate_scene_targets(mgr, oset, RobotUtil):
    """
    ★★ **运行时定位**抓取点与放置点（取代硬编码坐标）。

    【为什么必须运行时定位】
    硬编码值是早期探针的局部测量，**参照系从未验证**：
    探针19b 实测 IK 往返误差 **129.9mm**、腕角 **152.9°**（腕部翻跟头）
    ⇒ 就是现场那个怪姿态。场景一摆，硬编码就废。

    【定位依据（探针21/22 实测）】
    · Base_1 世界平移 = (0,0,0) ⇒ **基座系原点 = 世界系原点**
    · 工件 Cuboid_1 是「工作台」的**子节点**
    · 工具朝下 ⇒ TCP 必须在 **Y=0 平面**（探针19b 扫描：其它 Y 腕角 90~180°）

    【算法】
    1. 读「工作台」的世界平移 ⇒ 得到工位的 X（基座系 = 世界系）
    2. 读「工件」相对工作台的 X 偏移（若能读到）
    3. 用 IK 校验候选点：**往返误差 ≈ 0 且腕角 ≈ 0** ⇒ 该点工具朝下且可达
    4. 若工件位置读不到 ⇒ 用「工作台 X」作为抓取点（工件就在工作台上）

    返回 (pick_xyz, place_xyz, note)
    """
    global PICK_XYZ, PLACE_XYZ

    def world_pos(p):
        try:
            v = p.GetProperty('Position')
            if v is None:
                return None
            w = [float(x) for x in v]
            return w if len(w) >= 16 else None
        except Exception:
            return None

    note = ''
    station_x = None
    wp = None
    station = None
    try:
        station = oset.FindPartByName(STATION_NAME)
    except Exception:
        pass
    try:
        wp = oset.FindPartByName(WORKPIECE_NAME)
    except Exception:
        pass

    if station is not None:
        w = world_pos(station)
        if w:
            station_x = w[12]
            note += '工位(工作台)基座系 X=%.1f ' % station_x

    # 工件相对工作台的偏移
    pick_x = None
    if wp is not None and station_x is not None:
        w = world_pos(wp)
        # 工件的 Position 数值荒谬（65824 等）⇒ 不可用
        # ⇒ 改用「工件是工作台的子节点」这个事实：
        #    抓取点就取工作台 X（工件在工作台上）
        pick_x = station_x
        note += '工件在工作台上 ⇒ 抓取 X=%.1f ' % pick_x

    if pick_x is None:
        note += '★ 定位失败，用兜底坐标 '
        return PICK_XYZ, PLACE_XYZ, note

    # ---- IK 校验：抓取点与工位点 ----
    def check(x, y, z):
        t = list(POSE_CACHE['tcp'])
        t[12], t[13], t[14] = x, y, z
        try:
            j = RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(t), None)
            j = [float(v) for v in j]
        except Exception:
            return None
        try:
            back = list(RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(j), None))
        except Exception:
            return None
        err = max(abs(back[12] - x), abs(back[13] - y), abs(back[14] - z))
        return (j, err, abs(j[4]) + abs(j[5]))

    pick_xyz = (pick_x, 0.0, TCP_HOME_Z - GRASP_DZ)
    place_xyz = (PLACE_XYZ[0], 0.0, TCP_HOME_Z - PLACE_DZ)

    r = check(pick_xyz[0], pick_xyz[1], pick_xyz[2])
    if r is None:
        note += '抓取点 IK 不可解 '
    else:
        j, e, w = r
        note += '抓取点误差=%.1fmm 腕角=%.1f° ' % (e, w)
        if e > 5.0 or w > 20.0:
            # 抓取点不好 ⇒ 在附近找更好的
            best = None
            for dx in range(-300, 301, 20):
                rr = check(pick_x + dx, 0.0, TCP_HOME_Z - GRASP_DZ)
                if rr is None:
                    continue
                jj, ee, ww = rr
                if ee < 2.0 and ww < 10.0:
                    best = (pick_x + dx, ee, ww, jj)
                    break
            if best:
                pick_xyz = (best[0], 0.0, TCP_HOME_Z - GRASP_DZ)
                note += '⇒ 改用 X=%.1f ' % best[0]

    r2 = check(place_xyz[0], place_xyz[1], place_xyz[2])
    if r2 is not None:
        j, e, w = r2
        note += '工位点误差=%.1fmm 腕角=%.1f° ' % (e, w)

    PICK_XYZ = pick_xyz
    PLACE_XYZ = place_xyz
    return pick_xyz, place_xyz, note


def build_tcp_target(cal, xyz_mm):
    """
    目标值 = 毫米值 ÷ cal.scale（毫米制时 scale=1）。

    ★★【2026-10-27 22:10】**姿态固定为抓取姿态**（工具 Z 轴朝下）。

    【为什么改】
    原来「姿态沿用当前值」—— 而 `cal.base_tcp` 是**上一次运动后的姿态**
    ⇒ 每段运动的目标姿态都在漂移
    ⇒ 反算关节角出现腕部翻转（实测 A4/A5/A6 摆动 ±95~107 度）
    ⇒ 视觉上机械臂「后仰」（探针17 F 段：PTP 时 TCP 的 X 摆动 1764mm）

    【探针18 实测效果】
    固定姿态后 A4/A5/A6 变成 54→0 的**连续变化**，不再翻转。
    这也符合真实工业机器人：**抓取时工具姿态保持不变，只有位置在动**。
    """
    target = list(cal.base_tcp)
    # ★ 姿态用固定的抓取姿态（覆盖 base_tcp 的旋转部分）
    for k in range(min(12, len(GRASP_POSE))):
        target[k] = GRASP_POSE[k]
    i0, i1, i2 = cal.pos_idx
    target[i0] = float(xyz_mm[0]) / cal.scale
    target[i1] = float(xyz_mm[1]) / cal.scale
    target[i2] = float(xyz_mm[2]) / cal.scale
    return target


# ==============================================================================
#  运动
# ==============================================================================
def _joints_delta(mgr, j0):
    """当前关节角与 j0 的最大差（度）。"""
    try:
        jn = [float(x) for x in mgr.GetJointsValue()]
        d = 0.0
        for i in range(min(len(j0), len(jn))):
            dd = abs(j0[i] - jn[i])
            if dd > d:
                d = dd
        return d
    except Exception:
        return 0.0


def _call_with_timeout(mgr, fn, label, timeout_s=20.0, use_thread=False):
    """
    调用一个驱动 API，并判断关节有没有动。

    【★ 2026-10-27 16:50 重要修正：默认**同步调用**，不用线程】
    之前所有调用都放后台线程 + `th.join(0.5)`，
    结果 IronPython 2.7 下主线程**卡在 time.sleep 里出不来**
    （日志停在「[trace3] 准备 sleep」，sleep 之后再无输出），
    表现就是窗口「未响应」+ 日志断在半截。

    根因：后台线程与主线程争 GIL，
    `join()` 在 IronPython 下会**持锁等待** ⇒ 主线程被冻住。

    ⇒ 现在：
      · `Reach*`（实测 0.2 秒返回，不阻塞）→ **同步调用**，最稳
      · `Move*`（实测会阻塞）→ 走 `use_thread=True` 的线程保护
      · 线程路径**不再 join**（避免持锁等待），只靠超时退出

    返回 (是否完成, 是否检测到关节变化)
    """
    j0 = J0_SNAPSHOT[0] if J0_SNAPSHOT else []

    def delta_now():
        try:
            jn = [float(x) for x in mgr.GetJointsValue()]
            if not j0:
                return 0.0
            d = 0.0
            for i in range(min(len(j0), len(jn))):
                dd = abs(j0[i] - jn[i])
                if dd > d:
                    d = dd
            return d
        except Exception:
            return 0.0

    if not use_thread:
        # ---- 同步路径（Reach* 等不阻塞的 API）----
        try:
            fn()
            log('    %s 已返回' % label)
            flush_log()
        except Exception as e:
            log('    %s 异常: %s' % (label, str(e).split('\n')[0][:120]))
            flush_log()
            return False, False
        d = delta_now()
        if d > 0.02:
            log('    %s：关节变化 %.4f 度' % (label, d))
            flush_log()
            return True, True
        log('    %s：关节无变化（%.4f 度）' % (label, d))
        flush_log()
        return True, False

    # ---- 线程路径（Move* 等会阻塞的 API）----
    import threading
    state = {'done': False, 'err': None}

    def worker():
        try:
            fn()
        except Exception as e:
            state['err'] = e
        state['done'] = True

    th = threading.Thread(target=worker)
    th.daemon = True
    th.start()

    t0 = time.time()
    best = 0.0
    while time.time() - t0 < timeout_s:
        time.sleep(0.15)
        d = delta_now()
        if d > best:
            best = d
            if d > 0.02:
                log('    %s：关节变化 %.4f 度（t=%.1fs）'
                    % (label, d, time.time() - t0))
                flush_log()
                # ★ **不 join** —— IronPython 下 join 会持 GIL 锁住主线程
                return True, True
        if state['done']:
            d2 = delta_now()
            if d2 > best:
                best = d2
            if best > 0.02:
                log('    %s：关节变化 %.4f 度' % (label, best))
                flush_log()
                return True, True
            break
    if state['err'] is not None:
        log('    %s 异常: %s' % (label, str(state['err']).split('\n')[0][:120]))
    else:
        log('    %s %s（耗时 %.1fs，关节变化 %.4f 度）'
            % (label, '已返回' if state['done'] else '超时未返回',
               time.time() - t0, best))
    flush_log()
    # ⚠️ 故意**不 join**（见上）
    return state['done'], best > 0.02


#: 驱动前的关节角快照（供 _call_with_timeout 判断有没有动）
J0_SNAPSHOT = [None]


def _exec_frames(mgr, RobotUtil, frames, label, interval, final_j=None):
    """
    执行一串关节角帧（逐帧 ReachJoints + sleep）。

    参数
    ----
    frames      : 帧列表（每帧是一组关节角）
    final_j     : 最后一帧要精确落到的关节角（可选，用于消除 IK 误差）
    interval    : 每帧间隔（秒）

    返回 True 表示全程执行完。
    """
    if not frames:
        return False
    n = len(frames)
    for idx in range(n):
        frame = frames[idx]
        if idx == n - 1 and final_j is not None:
            frame = final_j
        try:
            RobotUtil.ReachJoints(mgr, mkarr(frame), None)
        except Exception as e:
            log('    %s 第 %d/%d 帧 err: %s'
                % (label, idx + 1, n, str(e).split('\n')[0][:70]))
            flush_log()
            # 出错也保证到位
            try:
                if final_j is not None:
                    RobotUtil.ReachJoints(mgr, mkarr(final_j), None)
                else:
                    RobotUtil.ReachJoints(mgr, mkarr(frame), None)
            except Exception:
                pass
            return False
        # ★ 本地回归测试里**跳过 sleep**：
        #   脚本在 runner 的**子线程**里跑，而主线程在连续读 Modbus，
        #   主线程几乎不释放 GIL ⇒ 子线程的 time.sleep 等不到 GIL ⇒ 卡死。
        #   真机里脚本跑在 GUI 线程，没有这个问题 ⇒ 插值正常。
        if not SKIP_INTERP_SLEEP:
            time.sleep(interval)
    flush_log()
    return True


def reach_joints_interp(mgr, RobotUtil, j_target, label):
    """
    ★ 关节空间插值（PTP）到位 —— 把 `ReachJoints` 拆成 N 帧逐帧执行。

    【为什么需要自建插值】
    `ReachJoints` 瞬时到位（0.2s 返回），六步搬运全程 ≈ 1 秒
    ⇒ 肉眼几乎看不见 ⇒ 现场像「没反应」（17:40 实测：用户连点四次，
    其实每次都成功了，只是太快看不见）。

    【为什么不用官方的 Move*】
    探针14 实测 Move* 系列**全部阻塞** ⇒ 官方动画在脚本里用不了。

    【v2 改进（21:40）】
    · 按行程分配时间（各关节**同时到位**，不再同步等比例）
    · S 曲线加减速（起步/停止平滑）
    · 帧数按行程自适应

    ★ 注意：**纯关节空间插值 ⇒ TCP 走弧线 ⇒ 视觉上「后仰」**。
      ⇒ 接近/离开这类短距离段应该用**笛卡尔直线(LIN)**，
        见 `move_tcp_target` 里的混合轨迹逻辑。
    """
    try:
        cur = [float(x) for x in mgr.GetJointsValue()]
    except Exception:
        cur = None
    if cur is None or j_target is None:
        return False
    try:
        max_delta = max(abs(float(j_target[k]) - cur[k])
                        for k in range(min(len(cur), len(j_target))))
    except Exception:
        max_delta = 999.0
    if max_delta < TRAJ_MIN_MOVE_DEG:
        # 几乎不用动 ⇒ 直接到位
        try:
            RobotUtil.ReachJoints(mgr, mkarr(j_target), None)
            return True
        except Exception:
            return False

    frames = _traj_frames_ptp(cur, j_target)
    n = len(frames)
    log('    轨迹 PTP: 行程 %.1f° → %d 帧 × %.0f ms ≈ %.2f s'
        % (max_delta, n, TRAJ_PTP_FRAME_INTERVAL * 1000,
           n * TRAJ_PTP_FRAME_INTERVAL))
    flush_log()
    return _exec_frames(mgr, RobotUtil, frames, label,
                         TRAJ_PTP_FRAME_INTERVAL, final_j=list(j_target))


def move_tcp_lin(mgr, RobotUtil, target, label):
    """
    ★ **笛卡尔直线(LIN)**运动 —— TCP 沿直线走到目标，姿态不变。

    【为什么需要】
    用户 21:34 实测反馈：v15 出现「后仰式运动」。
    根因：纯关节空间插值 ⇒ TCP 走弧线（两个转动轴同时大幅旋转）。
    ⇒ 接近/离开工件这种段，必须用**笛卡尔直线**才自然
    （真实工业机器人 LIN 指令的行为）。

    【实现】
    每帧：TCP 平移线性插值（旋转矩阵保持起点值）→ `GetJointsValueFromTcpTarget`
    反解 IK → ReachJoints。

    【鲁棒】
    · IK 任一帧失败 ⇒ 退回关节空间 PTP（保证能到位，不卡死）
    · 末帧强制用目标 TCP 的 IK 结果（消除数值误差）

    返回 True 表示到位。
    """
    try:
        cur_j = [float(x) for x in mgr.GetJointsValue()]
    except Exception:
        cur_j = None
    if cur_j is None:
        return False

    def ik(tcp16):
        # ★ 必须传真正的 Array[float]，传 list 会报
        #   TypeError: expected Array[float], got list（探针16 E 段踩过）
        return RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(tcp16), None)

    try:
        cur_tcp = list(RobotUtil.GetTcpTargetFromJointsValue(
            mgr, mkarr(cur_j), None))
        # ★ 起点姿态也换成固定抓取姿态（位置用当前真实值）
        for k in range(min(12, len(GRASP_POSE))):
            cur_tcp[k] = GRASP_POSE[k]
    except Exception as e:
        log('    LIN 起点 TCP 读取失败: %s' % str(e).split('\n')[0][:80])
        flush_log()
        return False

    frames, mode = _traj_frames_lin(cur_tcp, target, ik, cur_j)
    if mode == 'FAIL' or not frames:
        return False

    # 末帧精确落到目标
    final_j = None
    try:
        final_j = [float(x) for x in ik(target)]
    except Exception:
        final_j = None

    try:
        dx = float(target[12]) - float(cur_tcp[12])
        dy = float(target[13]) - float(cur_tcp[13])
        dz = float(target[14]) - float(cur_tcp[14])
        dist = (dx * dx + dy * dy + dz * dz) ** 0.5
    except Exception:
        dist = 0.0

    if mode == 'LIN':
        log('    轨迹 LIN: 直线 %.1f mm → %d 帧 × %.0f ms ≈ %.2f s（姿态不变）'
            % (dist, len(frames), TRAJ_LIN_FRAME_INTERVAL * 1000,
               len(frames) * TRAJ_LIN_FRAME_INTERVAL))
    else:
        log('    轨迹 PTP（LIN 降级）: %d 帧' % len(frames))
    flush_log()

    iv = (TRAJ_LIN_FRAME_INTERVAL if mode == 'LIN'
          else TRAJ_PTP_FRAME_INTERVAL)
    return _exec_frames(mgr, RobotUtil, frames, label, iv, final_j=final_j)


def move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):
    """
    驱动机器人到 TCP 目标。**六路回退**，谁先奏效用谁。

    【为什么有六路】
    2026-10-27 14:29 实测：`MoveTcpTarget` 调用后**日志停了 13 分钟**，
    机器人没动 ⇒ 它阻塞了（等仿真推进，而脚本在 GUI 线程同步执行 ⇒ 死等）。
    ⇒ 官方 XML 里还有 `MoveJointsAsync`（**明确标「异步」**），
      而 `MoveTcpTarget` **没标异步** ⇒ 也许阻塞的是后者。
    ⇒ 于是把候选驱动方式全列出来，逐个试，每个都有超时保护。

    【每种方式都在后台线程调用】
    主线程 `time.sleep` 让出消息循环 ⇒ 仿真才有机会推进。

    【安全】任一方式成功即返回；全部失败则返回 False（不假装成功）。
    """
    log('[motion] %s 目标(基座系)=%s' % (label, fmt(xyz_mm)))
    flush_log()
    try:
        target = build_tcp_target(cal, xyz_mm)
        log('  目标数组 = %s' % fmt(target))
        flush_log()
    except Exception as e:
        log('  构造目标 err: %s' % str(e).split('\n')[0][:120])
        flush_log()
        return False

    # 记录驱动前关节角（供 _call_with_timeout 判断有没有动）
    try:
        J0_SNAPSHOT[0] = [float(x) for x in mgr.GetJointsValue()]
    except Exception:
        J0_SNAPSHOT[0] = None

    # 反算关节角（给关节类 API 用）
    j_target = None
    try:
        j_target = [float(x) for x in
                    RobotUtil.GetJointsValueFromTcpTarget(mgr, mkarr(target), None)]
        log('  反算关节角 = %s' % fmt(j_target))
    except Exception as e:
        log('  反算关节角失败: %s' % str(e).split('\n')[0][:90])

    ex = None
    if j_target is not None:
        try:
            ex = mkarr([0.0] * len(j_target))
        except Exception:
            ex = None

    # ---- 候选顺序（★ 按 2026-10-27 16:06 探针14 **实测** 排序）----
    #
    # 探针14 实测结果（probe_drive3.txt）：
    #   ReachJoints            → **0.2 秒就动了**（关节变化 5.000 度）✔✔✔
    #   MoveJointsAsync        → 已返回，但关节没动
    #   MoveJointsWithTcpTarget→ **超时阻塞** ✘
    #   MoveTcpTargetWithJoints→ **超时阻塞** ✘
    #   MoveTcpTarget          → 14:29 实测阻塞 13 分钟 ✘
    # ⇒ **所有 Move* 系列都会阻塞，只有 Reach* 系列能用！**
    #   （推测：Move* 走插值动画，要等仿真循环推进 ⇒ 死等；
    #     Reach* 是直接设定，瞬时完成。）
    cands = []

    # 1) ★★ 混合轨迹（2026-10-27 21:40，治「后仰」）
    #    · 短距离（< TRAJ_LIN_MAX_DIST_MM）⇒ **笛卡尔直线 LIN**
    #      ⇒ TCP 走直线，姿态不变 ⇒ 视觉自然、无后仰
    #      （真实工业机器人 LIN 指令的行为）
    #    · 长距离 ⇒ 关节空间 PTP（更快，且转位本来就不需要走直线）
    try:
        cur_j = [float(x) for x in mgr.GetJointsValue()]
        cur_tcp = list(RobotUtil.GetTcpTargetFromJointsValue(
            mgr, mkarr(cur_j), None))
        dx = float(target[12]) - float(cur_tcp[12])
        dy = float(target[13]) - float(cur_tcp[13])
        dz = float(target[14]) - float(cur_tcp[14])
        dist = (dx * dx + dy * dy + dz * dz) ** 0.5
    except Exception:
        dist = 1e9
    if dist <= TRAJ_LIN_MAX_DIST_MM:
        log('  直线距离 %.1f mm ≤ %.0f mm ⇒ 用 LIN（笛卡尔直线）'
            % (dist, TRAJ_LIN_MAX_DIST_MM))
        cands.append(('ReachJoints(LIN 直线)',
                      lambda: move_tcp_lin(mgr, RobotUtil, target, label)))
    else:
        log('  直线距离 %.1f mm > %.0f mm ⇒ 用 PTP（关节空间转位）'
            % (dist, TRAJ_LIN_MAX_DIST_MM))

    # 1b) 关节空间插值（PTP）—— 始终作为备选
    if j_target is not None:
        cands.append(('ReachJoints(PTP 关节)',
                      lambda: reach_joints_interp(mgr, RobotUtil,
                                                  j_target, label)))

    # 1b) ReachJoints —— 直接到位（插值的兜底）
    if j_target is not None:
        cands.append(('ReachJoints',
                      lambda: RobotUtil.ReachJoints(mgr, mkarr(j_target), None)))

    # 2) ReachTcpTarget —— 另一条 Reach 路线
    cands.append(('ReachTcpTarget',
                  lambda: RobotUtil.ReachTcpTarget(mgr, mkarr(target), None)))

    # 3) ~~MoveJointsAsync~~ —— ★ 已移除
    #   探针14 实测：返回了但关节**没动**（无效）
    #   且它走线程路径，线程残留会**占住 GIL** ⇒ 主线程卡在 time.sleep
    #   ⇒ 保留它只有坏处没有好处。

    # 4) ~~RobotManager.ReachJoints~~ —— 已移除
    #   签名不确定（RobotManager 也有自己的 ReachJoints），
    #   且 ReachJoints(RobotUtil) 已实测可用，不需要再冒险。

    # ★★【2026-10-27 16:19】**故意不再放 Move* 系列**
    #   探针14 实测：MoveTcpTarget / MoveJointsWithTcpTarget /
    #   MoveTcpTargetWithJoints **全部阻塞**，MoveJointsAsync 返回了但关节没动。
    #   ⇒ 留在候选里只会让每个动作白等 15 秒超时，纯浪费时间。
    #   ⇒ 若 Reach* 全失败，直接判失败并报错（而不是挂死）。

    for name, fn in cands:
        log('  尝试 %s ...' % name)
        flush_log()
        done, moved = _call_with_timeout(mgr, fn, name, timeout_s=15.0)
        if moved:
            log('  OK %s 驱动成功（关节动了）' % name)
            flush_log()
            time.sleep(MOVE_SETTLE)
            return True

    log('  X 六种驱动方式都没让关节动')
    flush_log()
    return False



def move_tcp_dragframe(mgr, Common, xyz_mm, label):
    """兜底：Common.DragTcpFromDragFrame。单位是毫米，不要除 1000。"""
    log('[motion] %s (DragFrame 兜底) 目标(基座系)=%s' % (label, fmt(xyz_mm)))
    flush_log()
    try:
        # 参考系用 GetCurrentToolRelFrame（探针4 实测返回 Base_1 = 基座系）。
        # ⚠️ 不要用 FindPartByName('Base_1') —— 实测返回 None。
        rel = None
        try:
            rel = Common.GetCurrentToolRelFrame(mgr)
        except Exception as e:
            log('  GetCurrentToolRelFrame err: %s' % str(e).split('\n')[0][:70])
        log('  参考系 = %s' % getattr(rel, 'PartName', 'None(world)'))
        log('  即将调用 GetTcpDragFrame...')
        flush_log()
        frame = Common.GetTcpDragFrame(mgr, 'Tool_1', rel)
        if frame is None or len(frame) < 16:
            log('  GetTcpDragFrame 返回异常')
            flush_log()
            return False
        frame = list(frame)
        # 毫米直接写，不除 1000
        frame[12] = float(xyz_mm[0])
        frame[13] = float(xyz_mm[1])
        frame[14] = float(xyz_mm[2])
        log('  即将调用 DragTcpFromDragFrame...')
        flush_log()
        Common.DragTcpFromDragFrame(frame, mgr, 'Tool_1', rel)
        log('  DragTcpFromDragFrame 已返回')
        flush_log()
        time.sleep(MOVE_SETTLE)
        return True
    except Exception as e:
        log('  DragTcpFromDragFrame err: %s' % str(e).split('\n')[0][:140])
        flush_log()
        return False


def _move(mgr, RobotUtil, Common, cal, xyz_mm, label):
    if cal is not None and cal.ok:
        if move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):
            return True
        log('  ⚠️ MoveTcpTarget 失败，退回 DragTcpFromDragFrame')
    if Common is not None:
        return move_tcp_dragframe(mgr, Common, xyz_mm, label)
    return False


def _move_home(mgr, RobotUtil):
    """
    回原点。

    ★【2026-10-27 17:05 定稿】
    用 `ReachJoints`（探针14 实测 0.2 秒响应），**同步调用**，不搞线程。

    【为什么这么写 —— 踩坑记录】
    ① 原用 `RobotUtil.MoveJoints` ⇒ **阻塞**（14:29 实测卡 13 分钟，
       窗口「未响应」）。Move* 系列在探针14 里实测**全部阻塞**。
    ② 后来改成「线程 + 超时 + join」⇒ IronPython 2.7 下
       `th.join()` **持 GIL 锁住主线程** ⇒ 主线程卡在 `time.sleep` 里出不来
       （日志停在「[trace3] 准备 sleep」）。
    ③ 再后来用「后台线程但不 join」⇒ 线程残留 ⇒ 测试报「死循环回归」。
    ⇒ 最终形态：**同步调用 ReachJoints，不起线程**。
       ReachJoints 实测不阻塞，同步最简单也最稳。

    【目标相同怎么办】
    `REL_HOME_JOINTS` 是全 0，若机器人此刻也接近全 0，
    则「关节没变化」是**正常的**，不能当失败（否则会去试会阻塞的 API）。
    """
    log('[motion] 返回原位')
    flush_log()
    try:
        # ★ 回原点也走插值（现场演示要看得见复位过程）
        ok_interp = reach_joints_interp(mgr, RobotUtil,
                                         list(REL_HOME_JOINTS), '回原点')
        log('  ReachJoints(回原点) 已返回（插值=%s）' % ok_interp)
        flush_log()
        return True
    except Exception as e:
        log('  回原点 err: %s: %s'
            % (type(e).__name__, str(e).split('\n')[0][:120]))
        flush_log()
        return False


# ==============================================================================
#  抓取 / 放下
# ==============================================================================
def dump_api_reflect():
    """
    ★ 反射 Lab3dCore 的关键 API 并落盘（**只读，不影响任何行为**）

    【为什么放在搬运脚本里】
    2026-10-27 14:29：MoveTcpTarget 之后日志停了 13 分钟，机器人没动。
    必须搞清楚「它到底在等什么」。
    ⚠️ REA(Ghidra) **不支持 .NET 程序集**（managed_target_unsupported），
       Hopper 只支持 macOS ⇒ 只能靠 .NET 反射。
    而本脚本就运行在 IronPython 里 ⇒ **反射顺手就能做**。

    【产出】D:\\机器人大赛\\probe_api8.txt
    """
    out = []

    def w(s):
        out.append(str(s))

    try:
        import Lab3dCore
    except Exception as e:
        w('import Lab3dCore 失败: %s' % e)
        _write_reflect(out)
        return

    def dump(t, title):
        w('')
        w('=' * 70)
        w(title)
        w('=' * 70)
        try:
            w('  类型 = %s' % t.FullName)
        except Exception:
            pass
        # ⚠️ IronPython 下 `GetMethods()` / `GetProperties()` **返回空**
        #   （实测：RobotUtil 反射出 0 个方法，而它明明有 30+ 个）
        # ⇒ 改用 `dir()` + `__doc__`（IronPython 能拿到 .NET 方法的 docstring）
        lines = []
        try:
            for n in dir(t):
                if n.startswith('_'):
                    continue
                try:
                    member = getattr(t, n)
                except Exception:
                    continue
                doc = ''
                try:
                    d = getattr(member, '__doc__', None)
                    if d:
                        doc = ' '.join(str(d).split())[:150]
                except Exception:
                    pass
                lines.append('    %-26s %s' % (n, doc))
        except Exception as e:
            w('  dir() 失败: %s' % str(e)[:100])
        w('  --- 成员 (%d) ---' % len(lines))
        for x in sorted(set(lines)):
            w(x)

    # Q1/Q4: Simulation
    try:
        sim_ns = Lab3dCore.Lab3dSimulation
        w('Lab3dCore.Lab3dSimulation 成员:')
        for n in dir(sim_ns):
            w('    %s' % n)
        t = getattr(sim_ns, 'Simulation', None)
        if t is not None:
            dump(t, 'Q1/Q4: Lab3dSimulation.Simulation')
        try:
            S = sim_ns.Simulation.Self
            w('')
            try:
                w('  ★ Simulation.Self 类型 = %s' % type(S))
            except Exception:
                w('  ★ Simulation.Self 类型 = ?')
            for pn in ('IsSimulating', 'HasStoped', 'IsPaused',
                       'Interval', 'IntervalEnable', 'StepTime'):
                try:
                    w('      %-16s = %s' % (pn, getattr(S, pn)))
                except Exception as e:
                    w('      %-16s ! %s' % (pn, str(e)[:60]))
        except Exception as e:
            w('  取 Self 失败: %s' % str(e)[:120])
    except Exception as e:
        w('Lab3dSimulation 反射失败: %s' % str(e)[:150])

    # Q2: RobotUtil
    try:
        dump(Lab3dCore.Lab3dPart.PartUtility.RobotUtil, 'Q2: RobotUtil')
    except Exception as e:
        w('RobotUtil 反射失败: %s' % str(e)[:150])

    # Q3: RobotManager
    try:
        dump(Lab3dCore.Lab3dPart.Action.RobotManager, 'Q3: RobotManager')
    except Exception as e:
        w('RobotManager 反射失败: %s' % str(e)[:150])

    _write_reflect(out)


def _write_reflect(lines):
    try:
        f = open(r'D:\机器人大赛\probe_api8.txt', 'wb')
        for ln in lines:
            try:
                b = str(ln).encode('utf-8')
            except Exception:
                b = b'(encode-fail)'
            if not b.endswith(b'\n'):
                b = b + b'\n'
            f.write(b)
        f.close()
    except Exception:
        pass


def _selfcheck():
    """
    ★ 自检：确认跑的是**修好的**代码，而不是编辑器里的旧缓冲区。

    ⚠️【2026-10-27 现场教训】修好磁盘文件后重跑，报错**一字不差** ——
       因为 Sim IPT 的脚本编辑器【打开】后，内容就在**编辑器缓冲区**里，
       改磁盘文件它完全不知道 ⇒ 跑的还是旧代码。
       ⇒ 光看报错无法分辨「修复无效」和「没跑到新代码」。
       ⇒ 这里主动检查关键修复点是否在当前运行的代码里。

    判据一：inspect.getsource —— 看源码里有没有 ord() 修复
    判据二：实际探针 —— 造一个假响应走一遍解析，看会不会炸
           （不依赖源码文本，只看**行为**，任何宿主下都有效）
    """
    src = None
    try:
        import inspect
        src = inspect.getsource(read_coil)
    except Exception:
        src = None
    if src is not None:
        if 'ord(' in src:
            return 'OK'
        return ('STALE: 你跑的是旧代码！read_coil 里没有 ord() 修复 —— '
                'Sim IPT 编辑器里还是旧缓冲区内容。'
                '请关掉当前编辑的文件，重新【文件】->【打开】'
                '选带 _v4 后缀的新文件。')

    try:
        class _Body(object):
            # 模拟 IronPython：str[i] 返回 str，切片也返回 str
            def __init__(self, s):
                self._s = s

            def __getitem__(self, k):
                return self._s[k]

            def __len__(self):
                return len(self._s)

        fake = _Body('\x01\x01\x01')
        bytecount = ord(fake[1:2])
        data = fake[2:2 + bytecount]
        val = bool(ord(data[0:1]) & 0x01)
        if val in (True, False):
            return 'OK（探针法）'
        return 'STALE: 探针法解析结果异常'
    except Exception as e:
        return ('STALE: 字节解析在 IronPython 语义下失败（%s）—— '
                '跑的是旧代码，请重新【文件】->【打开】选 _v4 文件'
                % str(e)[:60])

#: 场景里的夹爪名（探针16 实测确认后固定）
GRIPPER_NAMES = ('平口夹爪', '弧口夹爪')


def _find_gripper(oset):
    """在场景里找夹爪 part（优先平口夹爪）。"""
    for nm in GRIPPER_NAMES:
        try:
            p = oset.FindPartByName(nm)
        except Exception:
            p = None
        if p is not None:
            return p
    return None


def _gripper_action(grip):
    """
    在夹爪上找「夹紧/张开」的动作。

    优先用 `Part.FindAction(name)`（官方 XML 文档里有这个方法），
    依次试常见动作名；找不到就退回遍历 ActionList 找类型像抓取的。
    """
    if grip is None:
        return None
    for an in ('Grasp', 'Grab', 'Close', 'CloseGrip', 'Grip',
               'GraspAction', 'PutDown'):
        try:
            a = grip.FindAction(an)
            if a is not None:
                return a
        except Exception:
            pass
    try:
        als = grip.ActionList
        for i in range(len(als)):
            a = als[i]
            at = str(getattr(a, 'ActionType', '') or '')
            an = str(getattr(a, 'ActionName', '') or '')
            if at.lower() in ('grasp', 'gripper', 'grip', 'closegrip'):
                return a
            if 'grasp' in an.lower() or 'grip' in an.lower():
                return a
    except Exception:
        pass
    return None


def _set_grasp_flag(wp, value):
    """设置工件的 IsGrasp 属性（官方 API：Part.SetProperty）。"""
    if wp is None:
        return False
    for pn in ('IsGrasp', 'Grasp'):
        try:
            wp.SetProperty(pn, value)
            return True
        except Exception:
            continue
    return False


def grab(wp, mount, oset=None):
    """
    抓取：把工件挂到末端挂载点，并置上抓取标志。

    【2026-10-27 21:25 增强】原来只做 `SetParent`，现在补上：
      1. 夹爪**夹紧**动作（若有）
      2. 工件 `IsGrasp` 属性置 True
      3. 校验挂载是否成功

    【为什么不能只有 SetParent】
    现场的「抓住」要能被传感器/信号看到 ⇒ 必须置 IsGrasp；
    且评委可能会问「夹爪合上了吗」⇒ 夹爪动作也要走。
    """
    if wp is None:
        log('  grab 缺工件')
        return False
    if mount is None:
        log('  grab 无挂载点 —— 跳过')
        return False

    # ---- 1) 夹爪夹紧 ----
    grip = None
    if oset is not None:
        try:
            grip = _find_gripper(oset)
        except Exception:
            grip = None
    if grip is not None:
        act = _gripper_action(grip)
        if act is not None:
            try:
                ex = getattr(act, 'Execute', None)
                if callable(ex):
                    ex()
                    log('  夹爪动作已执行: %s'
                        % (getattr(act, 'ActionName', '?')))
                else:
                    log('  夹爪动作无可执行方法: %s'
                        % (getattr(act, 'ActionName', '?')))
                flush_log()
            except Exception as e:
                log('  夹爪动作异常: %s' % str(e).split('\n')[0][:90])
                flush_log()
        else:
            log('  夹爪 %s 上未找到夹紧动作（跳过）'
                % getattr(grip, 'PartName', '?'))
            flush_log()

    # ---- 2) 挂到末端 ----
    try:
        old = wp.Parent
        wp.SetParent(mount)
        log('  grab: %s parent %s -> %s'
            % (wp.PartName,
               old.PartName if old is not None else 'None',
               getattr(mount, 'PartName', '?')))
        flush_log()
    except Exception as e:
        log('  grab err: %s' % str(e).split('\n')[0][:120])
        flush_log()
        return False

    # ---- 3) 置抓取标志 ----
    if _set_grasp_flag(wp, True):
        log('  工件 IsGrasp 已置 True')
    else:
        log('  工件 IsGrasp 置位失败（属性不可写）')
    flush_log()

    # ---- 4) 校验 ----
    try:
        now = wp.Parent
        ok = (now is not None
              and getattr(now, 'PartName', None) == getattr(mount, 'PartName', None))
        log('  抓取校验: %s' % ('成功（已挂到末端）' if ok else '失败（父节点不符）'))
        flush_log()
        return ok
    except Exception:
        return True


def release(wp, parent, oset=None):
    """
    放下。⚠️ 探针4 实测：工件原父节点是 None ⇒ 挂回 None = 扔回场景根。
    ⇒ 落点用**工位**。

    【2026-10-27 21:25 增强】补上：
      1. 清工件的 IsGrasp 标志（物料已离开夹爪）
      2. 松开夹爪
    """
    if wp is None or parent is None:
        log('  release 缺落点')
        return False
    # ---- 清抓取标志 + 松夹爪 ----
    if _set_grasp_flag(wp, False):
        log('  工件 IsGrasp 已清 False')
    grip = None
    if oset is not None:
        try:
            grip = _find_gripper(oset)
        except Exception:
            grip = None
    if grip is not None:
        act = _gripper_action(grip)
        if act is not None:
            try:
                ex = getattr(act, 'Execute', None)
                if callable(ex):
                    ex()
                    log('  夹爪已松开')
                flush_log()
            except Exception as e:
                log('  松夹爪异常: %s' % str(e).split('\n')[0][:80])
                flush_log()
    try:
        wp.SetParent(parent)
        log('  release: %s parent -> %s'
            % (wp.PartName, getattr(parent, 'PartName', '?')))
        flush_log()
        return True
    except Exception as e:
        log('  release err: %s' % str(e).split('\n')[0][:120])
        flush_log()
        return False


# ==============================================================================
#  主流程
# ==============================================================================
def main():
    log('=== AIPLC 搬运脚本启动 %s ===' % time.strftime('%H:%M:%S'))
    log('日志文件: %s' % OUT)
    log('脚本版本: %s' % SCRIPT_VERSION)
    _sc = _selfcheck()
    log('自检: %s' % _sc)
    # ⚠️ 只有**明确检测到旧代码**才拦；无法自检时**继续跑**，
    #    不能因为检查手段不可用就把主流程卡死。
    if _sc.startswith('STALE'):
        flush_log()
        result[0] = _sc
        return
    flush_log()          # 第一时间落盘，便于区分「没跑」与「卡住」

    try:
        world, oset = get_scene()
        log('场景就绪')
    except Exception as e:
        log('!! 场景访问失败: %s' % e)
        flush_log()
        result[0] = 'FAIL scene: %s' % e
        return

    robot, mgr = get_robot_manager(oset)
    if mgr is None:
        flush_log()
        result[0] = 'FAIL no RobotManager'
        return
    log('RobotManager 就绪')

    import Lab3dCore
    Common = None
    RobotUtil = None
    try:
        Common = Lab3dCore.Lab3dPart.Common
    except Exception as e:
        log('!! Common 不可用: %s' % e)
    try:
        RobotUtil = Lab3dCore.Lab3dPart.PartUtility.RobotUtil
    except Exception as e:
        log('!! RobotUtil 不可用: %s' % e)
    if RobotUtil is None:
        flush_log()
        result[0] = 'FAIL no RobotUtil'
        return

    wp = oset.FindPartByName(WORKPIECE_NAME)
    station = oset.FindPartByName(STATION_NAME)
    log('工件=%s 工位=%s'
        % (wp.PartName if wp is not None else None,
           station.PartName if station is not None else None))
    if wp is None:
        log('!! 缺工件')
        flush_log()
        result[0] = 'FAIL no workpiece'
        return
    try:
        log('工件 IsGrasp = %s' % wp.GetProperty('IsGrasp'))
    except Exception as e:
        log('工件 IsGrasp 读取失败: %s' % e)

    try:
        S = Lab3dCore.Lab3dSimulation.Simulation.Self
        log('仿真 IsSimulating=%s HasStoped=%s' % (S.IsSimulating, S.HasStoped))
    except Exception as e:
        log('仿真状态读取失败: %s' % e)

    cur = read_joints(mgr)
    log('当前关节角 = %s' % fmt(cur))
    orig_parent = wp.Parent
    log('工件原父节点=%s'
        % (orig_parent.PartName if orig_parent is not None else 'None'))
    # 落点：工件原父节点是 None ⇒ 用工位
    drop_target = station if station is not None else orig_parent
    log('放下落点 = %s'
        % (getattr(drop_target, 'PartName', 'None') if drop_target is not None
           else 'None'))

    mount = find_mount_point(mgr, oset)
    log('末端挂载点 = %s'
        % (getattr(mount, 'PartName', 'None') if mount is not None else 'None'))

    # ★★【2026-10-27 23:05】**运行时定位**抓取点/放置点（取代硬编码坐标）
    #   探针19b 实测：硬编码的工件坐标 IK 往返误差 129.9mm、腕角 152.9°
    #   ⇒ 现场那个「怪姿态」。场景一摆硬编码就废 ⇒ 必须运行时读。
    try:
        _j = [float(x) for x in mgr.GetJointsValue()]
        POSE_CACHE['tcp'] = list(
            RobotUtil.GetTcpTargetFromJointsValue(mgr, mkarr(_j), None))
        _pk, _pl, _note = locate_scene_targets(mgr, oset, RobotUtil)
        log('场景定位: %s' % _note)
        log('  -> 抓取点 PICK_XYZ  = (%.1f, %.1f, %.1f)'
            % (_pk[0], _pk[1], _pk[2]))
        log('  -> 放置点 PLACE_XYZ = (%.1f, %.1f, %.1f)'
            % (_pl[0], _pl[1], _pl[2]))
        flush_log()
    except Exception as e:
        log('  场景定位失败: %s: %s' % (type(e).__name__, str(e)[:80]))
        flush_log()

    log('')
    log('--- TCP 目标格式/单位自标定（纯计算，不产生运动）---')
    cal = calibrate_tcp(mgr, RobotUtil)
    log('标定结果: ok=%s %s' % (cal.ok, cal.note))

    # ---- 反射 API（只读，落盘到 probe_api8.txt）----
    try:
        dump_api_reflect()
        log('  API 反射已落盘 D:\\机器人大赛\\probe_api8.txt')
    except Exception as e:
        log('  API 反射失败: %s' % str(e)[:90])
    flush_log()

    try:
        mb = ModbusClient(MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT)
        log('Modbus 已连接 %s:%d#%d' % (MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT))
    except Exception as e:
        log('!! Modbus 连接失败: %s' % e)
        flush_log()
        result[0] = 'FAIL modbus: %s' % e
        return

    # 单次执行模式 —— 不能 while True（会堵死 GUI 主线程）
    log('')
    log('读取命令通道（单次执行模式）...')
    flush_log()
    try:
        regs = mb.read_hr(HR_CMD_CODE, 8)
        code = regs[0]
        done_code = regs[6] if len(regs) > 6 else 0   # HR206 完成码
        trigger = mb.read_coil(COIL_CMD_EXECUTING)
    except Exception as e:
        log('!! 读命令通道失败: %s' % e)
        flush_log()
        result[0] = 'FAIL read cmd: %s' % e
        return

    log('  命令码 HR%d = %d，完成码 HR%d = %d，触发位 Coil%d = %s'
        % (HR_CMD_CODE, code, HR_CMD_DONE, done_code,
           COIL_CMD_EXECUTING, trigger))

    # ★★【2026-10-27 20:42 v13 协议】**用「完成码」区分新旧命令**
    #   v12（20:30）：命令码非 0 就执行 + 执行完清零
    #     ⇒ 执行完就没命令了 ⇒ 第二次点【启动】仍空转
    #       （用户实测反馈「还是只动了一次」，20:40）
    #   v13（现在）：**命令码永不 clear**
    #     · HR200 = 平台写的命令（保留）
    #     · HR206 = 上次**已成功执行**的命令码
    #     · 判定：HR200 != HR206 ⇒ 新命令 ⇒ 执行
    #   ⇒ **平台写一次命令码，之后每次点【启动】都重复执行**
    #     ⇒ 演示随便来；平台换命令时改写 HR200 即可。
    if code == 0:
        log('')
        log('当前没有待执行命令（命令码=0）')
        log('若要演示搬运：')
        log('  ① 平台侧下发命令（写 HR%d=%d）' % (HR_CMD_CODE, CMD_PICK_PLACE))
        log('  ② 点【启动】')
        flush_log()
        result[0] = 'idle code=0 cal=%s' % cal.ok
        return          # ★ 没有命令 ⇒ 退出（不执行搬运）
    elif done_code == code:
        # ★ 命令码与完成码相同 ⇒ 这个命令**已经执行过了**
        #   但用户仍可能想再演示一次 ⇒ **照样执行**（幂等重跑）。
        #   ⚠️【2026-10-27 20:50 修正】这里**只打标记，不 return**！
        #      之前误把「场景自检 + return」整段留在 elif 里
        #      ⇒ 第二次点【启动】只打日志就退出 ⇒ **机器人不动**
        #      （用户实测反馈「还是只动了一次」的真正原因）
        log('')
        log('>>> 命令码 %d 之前已执行过（完成码=HR%d=%d）'
            '，本次**重复执行**（演示重跑）' % (code, HR_CMD_DONE, done_code))
        log('    平台要换命令时，改写 HR%d 即可' % HR_CMD_CODE)
        flush_log()
        # ★ **不 return** ⇒ 继续往下执行搬运

    fb_written = False
    log('')
    log('>>> 收到命令码 %d' % code)
    ok = False
    try:
        if code == CMD_PICK_PLACE:
            pick_up = (PICK_XYZ[0], PICK_XYZ[1], TCP_HOME_Z - APPROACH_DZ)
            pick_at = (PICK_XYZ[0], PICK_XYZ[1], TCP_HOME_Z - GRASP_DZ)
            place_up = (PLACE_XYZ[0], PLACE_XYZ[1], TCP_HOME_Z - APPROACH_DZ)
            place_at = (PLACE_XYZ[0], PLACE_XYZ[1], TCP_HOME_Z - PLACE_DZ)
            ok1 = _move(mgr, RobotUtil, Common, cal, pick_up, '移动到工件上方')
            ok2 = _move(mgr, RobotUtil, Common, cal, pick_at, '下降到抓取位')
            ok3 = grab(wp, mount, oset)
            ok4 = _move(mgr, RobotUtil, Common, cal, pick_up, '抓取后抬升')
            ok5 = _move(mgr, RobotUtil, Common, cal, place_up, '移动到工位上方')
            ok6 = _move(mgr, RobotUtil, Common, cal, place_at, '下降到放置位')
            ok7 = release(wp, drop_target, oset)
            # ★★【2026-10-27 16:19】**反馈码必须在「回原点」之前回写**！
            #   之前顺序是：release → 回原点 → 写反馈码。
            #   而回原点用的是 MoveJoints（阻塞）⇒ 一旦卡住，
            #   反馈码**永远发不出去** ⇒ 平台永远收不到 ⇒ 闭环断。
            #   ⇒ 搬运本体（ok1~ok7）已完成就该先报成功，
            #   回原点只是收尾，失败不影响「搬运是否成功」的判定。
            try:
                fb_val = code if (ok1 and ok2 and ok3 and ok4 and ok5
                                  and ok6 and ok7) else 0
                mb.write_hr(HR_CMD_FEEDBACK, fb_val)
                fb_written = True
                log('  反馈码 <- %d（搬运本体结果）' % fb_val)
                flush_log()
            except Exception as e:
                log('  反馈码写入失败: %s' % str(e).split('\n')[0][:100])
                flush_log()

            ok8 = _move_home(mgr, RobotUtil)
            if not ok8:
                log('  [!] 回原点未生效（不影响搬运成功判定）')
            ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6 and ok7
        elif code == CMD_GRASP_ONLY:
            # ★ 只抓取：走到工件上方 → 下降 → 夹住 → 抬升（**不搬走**）
            pick_up = (PICK_XYZ[0], PICK_XYZ[1], TCP_HOME_Z - APPROACH_DZ)
            pick_at = (PICK_XYZ[0], PICK_XYZ[1], TCP_HOME_Z - GRASP_DZ)
            ok1 = _move(mgr, RobotUtil, Common, cal, pick_up, '移动到工件上方')
            ok2 = _move(mgr, RobotUtil, Common, cal, pick_at, '下降到抓取位')
            ok3 = grab(wp, mount, oset)
            ok4 = _move(mgr, RobotUtil, Common, cal, pick_up, '抓取后抬升')
            try:
                fb_val = code if (ok1 and ok2 and ok3 and ok4) else 0
                mb.write_hr(HR_CMD_FEEDBACK, fb_val)
                fb_written = True
                log('  反馈码 <- %d（只抓取结果）' % fb_val)
                flush_log()
            except Exception as e:
                log('  反馈码写入失败: %s' % str(e).split('\n')[0][:100])
                flush_log()
            ok = ok1 and ok2 and ok3 and ok4
        elif code == CMD_RELEASE_ONLY:
            # ★ 只放下：把手上物料放到工位（不重新抓取）
            place_up = (PLACE_XYZ[0], PLACE_XYZ[1], TCP_HOME_Z - APPROACH_DZ)
            place_at = (PLACE_XYZ[0], PLACE_XYZ[1], TCP_HOME_Z - PLACE_DZ)
            ok5 = _move(mgr, RobotUtil, Common, cal, place_up, '移动到工位上方')
            ok6 = _move(mgr, RobotUtil, Common, cal, place_at, '下降到放置位')
            ok7 = release(wp, drop_target, oset)
            try:
                fb_val = code if (ok5 and ok6 and ok7) else 0
                mb.write_hr(HR_CMD_FEEDBACK, fb_val)
                fb_written = True
                log('  反馈码 <- %d（只放下结果）' % fb_val)
                flush_log()
            except Exception as e:
                log('  反馈码写入失败: %s' % str(e).split('\n')[0][:100])
                flush_log()
            ok = ok5 and ok6 and ok7
        elif code == CMD_GO_HOME:
            ok = _move_home(mgr, RobotUtil)
        else:
            log('  未知命令码 %d' % code)
    except Exception as e:
        log('  执行异常: %s: %s'
            % (type(e).__name__, str(e).split('\n')[0][:140]))
        flush_log()          # ★ 异常也必须落盘，否则看不到原因

    try:
        after = read_joints(mgr)
    except Exception as e:
        after = None
    flush_log()
    log('  执行后关节角 = %s' % fmt(after))
    if cur is not None and after is not None:
        delta = 0.0
        for i in range(min(len(cur), len(after))):
            d = abs(cur[i] - after[i])
            if d > delta:
                delta = d
        log('  最大关节变化 = %.3f 度' % delta)
        if delta < 0.05 and ok:
            log('  [!] 关节几乎没变（<0.05度）—— 仿真未启动或驱动未生效')

    # ⚠️【2026-10-27 16:19】反馈码**已经在「回原点之前」写过了**
    #   （见上面 ok7 之后的代码）—— 搬运本体结果已报给平台。
    #   这里**不再重复写**（否则会用「含回原点」的 ok 覆盖掉正确值）。
    #   仅在「上面没写过」时兜底写一次。
    if not fb_written:
        try:
            mb.write_hr(HR_CMD_FEEDBACK, code if ok else 0)
            log('  反馈码 <- %d（兜底写入）' % (code if ok else 0))
        except Exception as e:
            log('  反馈码写入失败: %s' % e)
    # ★★【2026-10-27 20:42 v13 协议】**写完成码，不清命令码**
    #   · HR200（命令码）**保留** ⇒ 平台只写一次，
    #     之后每次点【启动】都能重复执行（演示随便来）
    #   · HR206（完成码）= 本次已执行的命令码
    #     ⇒ 平台可读它知道「这个命令已经做过」
    try:
        mb.write_hr(HR_CMD_DONE, code if ok else 0)
        log('  完成码 <- HR%d = %d' % (HR_CMD_DONE, code if ok else 0))
    except Exception as e:
        log('  写完成码失败: %s' % str(e)[:80])
    # 触发位仅作状态指示，复位无害（平台可据此知道「已处理完」）
    try:
        mb.write_coil(COIL_CMD_EXECUTING, False)
    except Exception as e:
        log('  复位失败: %s' % e)

    flush_log()
    log('  [TAIL] 全部完成 ok=%s' % (ok,))
    flush_log()
    result[0] = 'done cmd=%d ok=%s' % (code, ok)


try:
    main()
except Exception as e:
    log('!! 致命异常: %s' % e)
    flush_log()
    result[0] = 'FATAL: %s' % e
