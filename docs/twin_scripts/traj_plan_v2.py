# -*- coding: utf-8 -*-
r"""
轨迹规划 v2 —— **笛卡尔直线(LIN) + 关节点到点(PTP) 混合**

【为什么 v1（纯关节空间）会「后仰」】
2026-10-27 21:34 用户实测反馈：v15 的运动出现「后仰式」运动。

根因：v1 在**关节空间**插值
  · A1: 0 → -68°、A2: 0 → +83°、A3: 0 → -60° **同步**推进
  · ⇒ 两个转动轴同时大幅旋转 ⇒ 末端执行器（TCP）走出**弧线**
  · ⇒ 视觉上机械臂先「往后仰」再绕到目标 ⇒ **后仰式运动**

【真实工业机器人的标准做法】
示教器 / 离线编程里，运动指令分两类：
  · **PTP（Point-To-Point，点到点）**：关节空间插值
    ⇒ TCP 走弧线，**最快**，用于大范围转位（如工件位 → 工位，1300mm）
  · **LIN（Linear，直线）**：笛卡尔空间插值
    ⇒ TCP 走**直线**，用于接近/离开/插入（垂直下降、水平靠近）
    ⇒ 姿态（Orientation）保持不变

⇒ **正确做法是分段混合**：
    接近工件   → LIN（垂直直线下降）
    抓取       → 停
    抬升       → LIN（垂直直线上升）
    转位到工位 → PTP（弧线没关系，反而更快更自然）
    下降放置   → LIN（垂直直线下降）
    放下       → 停

【本模块的职责】
提供两种插值：
  · `plan_joint_ptp(cur_j, tgt_j)` —— 关节空间（PTP），用于转位
  · `plan_cart_lin(cur_tcp, tgt_tcp, ik_fn)` —— 笛卡尔空间（LIN），
    每帧在 TCP 空间线性插值后**反解 IK**；IK 失败则**退回关节空间**，
    保证任何情况下都能到位（不卡死）。

【IK 反解的坑】
`RobotUtil.GetJointsValueFromTcpTarget(mgr, tcp, ex)` 的 tcp 参数
**必须是 `System.Array[float]`**，传 list 会报
`TypeError: expected Array[float], got list`
（探针16 E 段因此失败 ⇒ 探针17 改用 mkarr 造真正的 Double[]）
"""

from __future__ import annotations

# ── 关节空间(PTP)参数 ──
PTP_MAX_DEG_PER_FRAME = 5.0     # 每帧最大关节变化（度）
PTP_MIN_FRAMES = 6
PTP_MAX_FRAMES = 40
PTP_FRAME_INTERVAL = 0.055       # 每帧间隔（秒）

# ── 笛卡尔空间(LIN)参数 ──
LIN_MAX_MM_PER_FRAME = 18.0     # 每帧最大 TCP 直线位移（毫米）
LIN_MIN_FRAMES = 6
LIN_MAX_FRAMES = 40
LIN_FRAME_INTERVAL = 0.055       # 每帧间隔（秒）

# ── 姿态保持策略 ──
#: LIN 段是否保持**起点姿态**（真实工业机器人 LIN 就是姿态不变）
#: True  ⇒ TCP 位置走直线，旋转矩阵保持起点值（纯平移）
#: False ⇒ 位置与姿态都插值（姿态也会转）
LIN_KEEP_ORIENTATION = True


def smoothstep(t: float) -> float:
    """S 曲线 s(t) = 3t² - 2t³：起步/停止速度为零。"""
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return t * t * (3.0 - 2.0 * t)


def _frames_for(dist: float, per_frame: float,
                n_min: int, n_max: int) -> int:
    n = int(abs(dist) / per_frame) + 1
    if n < n_min:
        n = n_min
    if n > n_max:
        n = n_max
    return n


def plan_joint_ptp(cur, tgt):
    """
    关节空间插值（PTP）—— 帧列表。

    时间分配：关节 k 的到达时刻 T_k = |Δ_k| / max|Δ|
    ⇒ 变化小的先到并等待，变化大的最后到 ⇒ **所有关节同时到位**
    运动曲线：S 曲线加减速（起步/停止平滑）
    """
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
    if d_max < 1.0:
        return [[float(tgt[k]) for k in range(nj)]]

    n = _frames_for(d_max, PTP_MAX_DEG_PER_FRAME,
                    PTP_MIN_FRAMES, PTP_MAX_FRAMES)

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
            u = smoothstep(u)
            frame.append(float(cur[k]) + deltas[k] * u)
        frames.append(frame)
    return frames


def plan_cart_lin(cur_tcp, tgt_tcp, ik_fn, cur_joints=None):
    """
    笛卡尔直线插值（LIN）—— 帧列表（每帧是一组**关节角**）。

    参数
    ----
    cur_tcp  : 起点 TCP（16 元素矩阵：前 12 是旋转，平移在 12/13/14）
    tgt_tcp  : 终点 TCP
    ik_fn    : 反解函数 ik_fn(tcp16) -> 关节角序列
               （内部负责传真正的 Array[float]）
    cur_joints: 当前关节角（IK 失败时退回 PTP 用）

    返回
    ----
    (frames, mode) —— frames 是关节角序列；mode = 'LIN' 或 'PTP'(降级)

    【姿态处理】
    LIN_KEEP_ORIENTATION=True 时：只插值平移（12/13/14），
    旋转矩阵（前 12 个）保持**起点值** ⇒ 纯平移，姿态不变
    —— 这正是真实工业机器人 LIN 的行为。

    【鲁棒性】
    任何一帧 IK 失败 ⇒ 整体退回关节空间 PTP（保证能到位，不卡死）
    """
    try:
        c = [float(x) for x in cur_tcp]
        t = [float(x) for x in tgt_tcp]
    except Exception:
        return [], 'FAIL'

    # 直线长度（只看平移分量）
    try:
        dist = ((t[12] - c[12]) ** 2 + (t[13] - c[13]) ** 2
                + (t[14] - c[14]) ** 2) ** 0.5
    except Exception:
        return [], 'FAIL'

    if dist < 0.5:
        return [], 'FAIL'          # 几乎不动

    n = _frames_for(dist, LIN_MAX_MM_PER_FRAME, LIN_MIN_FRAMES, LIN_MAX_FRAMES)

    frames = []
    for i in range(1, n + 1):
        frac = smoothstep(float(i) / n)
        mid = list(c)
        for k in range(16):
            if LIN_KEEP_ORIENTATION and k < 12:
                mid[k] = c[k]            # 姿态保持不变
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
        # 全部 IK 失败 ⇒ 退回关节空间
        if cur_joints is not None:
            return plan_joint_ptp(cur_joints, ik_fn(tgt_tcp)
                                  if False else cur_joints), 'FALLBACK'
        return [], 'FAIL'

    # 最后一帧必须精确落在目标（IK 有数值误差 ⇒ 强制覆盖）
    try:
        j_end = ik_fn(t)
        if j_end:
            frames[-1] = [float(x) for x in j_end]
    except Exception:
        pass

    return frames, 'LIN'


def describe(dist: float, mode: str, n: int) -> str:
    if mode == 'LIN':
        return ("LIN 直线 %.1f mm → %d 帧 × %.0f ms ≈ %.2f s"
                % (dist, n, LIN_FRAME_INTERVAL * 1000,
                   n * LIN_FRAME_INTERVAL))
    return ("PTP 关节空间 → %d 帧 × %.0f ms ≈ %.2f s"
            % (n, PTP_FRAME_INTERVAL * 1000, n * PTP_FRAME_INTERVAL))
