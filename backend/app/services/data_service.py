"""
业务服务层 —— 把「设备通信」翻译成「业务动作」

这一层负责三件事：
  1. **实时采集**：后台线程按固定频率（默认 10Hz）循环读设备，
     把最新数据放进内存缓存，并推送给所有 WebSocket 前端。
     为什么要有缓存：前端请求 HTTP 接口时不必每次都去访问现场设备，
     直接读缓存，既快又不增加设备通信负担。
  2. **指令编排**：收到「启动机器人」这类业务指令时，
     翻译成一串具体的 Modbus 写操作，并记录耗时用于验证 <=100ms 指标。
  3. **健康状态**：记录与从站的连接状态、最后一次成功读数的时间，
     前端据此显示「在线 / 离线」。

这一层不直接写 Modbus 细节，所有寄存器操作都通过 device 层完成。
"""

import asyncio
import copy
import logging
import threading
import time
from typing import Any

from backend.app.device import config
from backend.app.device.device_profile import profile_store
from backend.app.device.modbus_client import ModbusError, device_client
from backend.app.services.diagnostics import diagnostics
from backend.app.services.motion_calc import motion_solver
from backend.app.services.storage import storage

logger = logging.getLogger(__name__)

# 关节角采集频率（Hz）。
# 官方要求「数据采集频率 >=10Hz」是硬指标，关节角读取会多发一次 FC03，
# 所以必须限频。机械臂人工拖动也就每秒几次，2Hz 完全够用。
JOINT_SAMPLE_INTERVAL = 0.5


def _get_loop():
    """
    尝试拿到当前正在运行的事件循环。

    【为什么需要这个函数 —— Step47】
    采集循环跑在普通线程里，普通线程里调 get_running_loop() 必定抛
    RuntimeError。而 run_coroutine_threadsafe 需要一个 loop 对象。
    所以必须在**事件循环正在运行的时机**（即 FastAPI 启动阶段）
    把 loop 抓下来存着，供采集线程后续使用。

    返回 None 表示当前不在事件循环里（例如纯后台线程启动的测试场景），
    此时实时推送不可用，但采集本身不受影响。
    """
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        # 退化路径：uvicorn 有时会把 loop 暴露在 policy 上
        try:
            return asyncio.get_event_loop_policy().get_event_loop()
        except Exception:                          # noqa: BLE001
            return None


# ============ 定时器精度补偿（2026-10-18 新增）============
#
# 【问题】官方硬指标「数据采集频率 >=10Hz」，本机实测只有 9.33Hz，不达标。
#
# 【已排除代码性能问题】分项计时，单轮工作合计仅 0.419ms：
#     sample_once 0.256 / read_joints 0.142 / diagnostics 0.009
#     storage 0.000 / motion_solver 0.011      →  余量 99.58ms，非常充裕。
#
# 【真因】Windows 的定时器唤醒精度。
#   threading.Event.wait() 底层走 WaitForSingleObject，精度不可预测：
#       实测 wait(0.095) 实际 107.5ms（超 12ms）
#       实测 wait(0.090) 实际  93.8ms（反而准）
#   请求值改 5ms，实际耗时跳变 14ms —— 这不是「有个固定偏移」，
#   是分档量化，没法用一个常数把它补回来。
#   而 time.sleep() 走高精度定时器，精度平滑可预测：
#       实测 sleep(0.095) 实际 95.3ms  → 10.49 Hz
#       实测 sleep(0.090) 实际 90.3ms  → 11.07 Hz
#   所以节奏控制改用 time.sleep，不动则 10Hz 永远达不到。
#
# 【补偿要两件事一起做，缺一不可】
#   ① _enable_highres_timer()：timeBeginPeriod(1) 把系统定时器提到 1ms，
#      收紧唤醒抖动（配合 time.sleep 尾段更稳）。
#   ② _SAMPLE_TIMER_MARGIN：定时器唤醒本身仍有约 0.3~0.5ms 固有开销，
#      而 /api/status 的 sample_hz_ok 判定是 `>= 10`，
#      实测 sleep(0.100) 只有 9.96Hz，仍判不达标。
#      所以目标周期要收5%，留出余量。
#
# 实测对照（本机60 秒窗口，完整后端）：
#     修复前 0.100s + Event.wait      →   9.33 Hz  ❌
#     仅 timeBeginPeriod + 0.095s     →   9.25 Hz  ❌ 仍不够
#     time.sleep + 0.095s             →  10.49 Hz  ✅
#
# 【为什么不怕 time.sleep 不可中断】
# stop() 只是 set 停止标志，并不 join 线程，所以不存在「等它睡醒」的阻塞。
# 最坏情况是停止指令延后一个周期（约 95ms）生效，对本项目无影响。
# 反倒是 Event.wait 的量化抖动会让采集频率忽高忽低，更不可控。

_SAMPLE_TIMER_MARGIN = 0.95


def _enable_highres_timer() -> bool:
    """
    把 Windows 系统定时器粒度提到 1ms，返回是否成功。

    必须在成对的位置调用 _disable_highres_timer()，
    否则进程退出前会一直占着高精度定时器，白耗功耗。
    非 Windows 平台或调用失败返回 False，走原有粗粒度也不影响功能。
    """
    try:
        import ctypes
        return ctypes.WinDLL("winmm").timeBeginPeriod(1) == 0
    except Exception:                              # noqa: BLE001
        logger.debug("高精度定时器不可用（可能非 Windows 平台），沿用默认粒度")
        return False


def _disable_highres_timer() -> None:
    """归还高精度定时器。与 _enable_highres_timer 成对使用。"""
    try:
        import ctypes
        ctypes.WinDLL("winmm").timeEndPeriod(1)
    except Exception:                              # noqa: BLE001
        pass


def _peripheral_display(device: str) -> str:
    """外设英文键 → 中文名（写进日志/回复给人看）。"""
    if device in ("indicator_light", "light", "light_on", "light_off"):
        return "现场指示灯"
    if device in ("fan", "fan_on", "fan_off"):
        return "风扇"
    return str(device)


class DataService:
    """
    数据服务：后台采集 + 内存缓存 + WebSocket 广播

    用法（单例）：
        service = data_service
        service.start()                # 启动采集线程
        service.get_latest()           # 读最新一帧数据
        service.set_robot(True)        # 业务动作：启动机器人
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._started = False
        return cls._instance

    # **在途**发送任务上限（跨广播累计，不是单次广播内的计数）。
    #
    # 超过说明有慢客户端消费不过来，再多就是积压 —— 必须限流，
    # 否则内存无限增长，且新订阅者也会被拖慢。
    #
    # 【2026-10-22 修正】原来这个数叫 pending，但它是**每次广播从 0 重新计数**的
    # 循环下标 —— 统计的是「本次广播里第几个订阅者」，
    # 与本注释宣称的「在途未完成发送任务数」完全不是一回事：
    #   - 订阅者 > 64 时，第 65 个及以后的会在**每次广播**里被无条件下线，
    #     与它们是否健康、是否慢无关；
    #   - 单个慢客户端堆积几百个 future，只要订阅者总数 ≤64 就永远不会触发限流。
    # 现在改成实例级的 `_pending_sends`（投递 +1、任务完成 -1），
    # 限流时**跳过本帧**而不是下线订阅者 ——
    # 「系统忙」不该被当成「客户端坏了」。
    _MAX_PENDING_SENDS = 64

    # 单个订阅者允许的在途发送任务数（超出就只跳过它自己）。
    # 【2026-10-22 review 修正 —— 队头阻塞】
    #
    # 背景：_MAX_PENDING_SENDS 原先是**所有订阅者共享**的一个桶，
    # 而名额要等到该订阅者的 _send_with_timeout 结束
    # （成功 / 异常 / _SEND_TIMEOUT_S 超时）才归还。
    # _collect_loop 是 10Hz ⇒ 一个卡住的客户端在 5 秒超时前
    # 可以独自累计约 50 个在途名额。
    # 于是「2 个慢客户端」就能把共享桶占满，
    # 期间**包括完全健康、毫秒级返回的前端在内**的所有订阅者
    # 都被 continue 跳过 —— 前端整页实时数据冻结数秒。
    #
    # 这就是跨订阅者的队头阻塞（head-of-line blocking）：
    # 共享桶把各订阅者的额度耦合在了一起。
    # 改造前按「本次广播下标」计数，健康订阅者仍能拿到帧。
    #
    # 修法：在途额度**按订阅者隔离** ——
    # 单个订阅者超限只跳过它本人，不牵连其他订阅者。
    _MAX_PENDING_PER_SUB = 8

    # ------------------------------------------------------------------
    # 【2026-10-22 review 修正 —— 队头阻塞根治】
    # 只做到「按订阅者隔离」但**仍保留** `or self._pending_sends >= _MAX_PENDING_SENDS`
    # 这道全局闸门，是不够的：共享桶一旦被慢客户端占满，
    # 健康客户端照样被 continue 跳过。
    # 实测（全局桶=4、per_sub=2、2 个慢客户端）健康客户端只收到 2/60 帧。
    # 只要再多一个慢客户端，桶就还能被占满 ⇒ 队头阻塞只是被推迟，
    # 不是被消除。任何「共享桶 + 固定阈值」的组合都有这个问题，
    # 调参（把 64 调大）只是把阈值往后挪而已。
    #
    # 共享桶原本的作用是「防止总在途任务数无上限增长」（内存护栏）。
    # 但真正的内存上界应该由**订阅者总数有界**来保证 ——
    # 每订阅者至多 _MAX_PENDING_PER_SUB 个在途任务，
    # 于是 总在途 ≤ _MAX_SUBSCRIBERS × _MAX_PENDING_PER_SUB = 32×8 = 256。
    # 护栏因此从「共享桶」移到「订阅者准入」（见 subscribe 的拒绝逻辑），
    # 广播闸门只剩按订阅者隔离的那一道。

    # 订阅者（WebSocket 连接）总数上限 —— 内存护栏的真正落点。
    # 超过就拒绝新订阅。
    _MAX_SUBSCRIBERS = 32

    # 单个订阅者的发送超时（秒）。
    # 超过这个时间还没发出去，就认为这个客户端已经不可用了。
    _SEND_TIMEOUT_S = 5.0

    def __init__(self):
        if getattr(self, "_started", False):
            return

        # 缓存的最新一帧数据，结构见 _empty_frame()
        self._latest: dict[str, Any] = self._empty_frame()

        # 订阅者集合 + 主事件循环引用（见 _broadcast 的说明）
        self._subscribers: set[Any] = set()
        # 采集线程是普通线程，拿不到运行中的事件循环，
        # 必须在 FastAPI 启动时（事件循环正在跑的时候）捕获并存下来。
        self._loop: Any = None

        # 统计信息
        self._sample_count = 0
        self._sample_hz = 0.0          # 实测采集频率
        self._hires_timer = False      # 是否持有高精度定时器（stop 时归还）
        self._errors = 0
        self._last_error: str = ""

        self._stop_flag = threading.Event()
        self._lock = threading.Lock()
        self._thread_alive = False    # 采集线程是否在运行

        # 在途（已投递但未完成）的发送任务数 —— 背压用。
        # 【2026-10-22】原来是 _broadcast 里的局部变量 pending，
        # 每次广播重置、从不递减，统计的不是在途任务数（详见 _MAX_PENDING_SENDS）。
        # 投递时 +1，任务完成（成功/失败/取消）时 -1。
        self._pending_sends = 0
        # 按订阅者隔离的在途计数：{ws: 在途任务数}
        # 【2026-10-22 review 修正 —— 队头阻塞】_pending_sends 是
        # 全局共享桶，少数慢连接就能占满它、把健康订阅者一起挤掉。
        # 这个字典让额度互不干扰：某个订阅者超限只跳过它自己。
        # 用 WeakKeyDictionary 风格的显式 discard 清理（见 _cleanup）。
        self._pending_by_sub: dict[int, int] = {}
        self._pending_lock = threading.Lock()

        # 【2026-10-22 review 修正】广播轮转游标。
        # 背压触发时本帧发不出去的订阅者，下一帧**优先**发 ——
        # 详见 _broadcast 里「轮转，避免尾部队列被饿死」的说明。
        self._rr_cursor = 0

        # 关节角采集状态（限频读取，见 _collect_loop 里的说明）
        self._last_joint_ts = 0.0
        self._last_joints: dict | None = None
        self._last_motion: dict | None = None

        self._started = True
        logger.info("DataService 初始化完成")

    # ================= 内部工具 =================

    @staticmethod
    def _empty_frame() -> dict:
        """空数据帧的结构，字段与真实帧保持一致，方便前端统一处理。"""
        return {
            "connected": False,
            "material_arrived": False,
            "sensors": {
                "temp_1": 0.0,
                "voltage_1": 0.0,
                "current_1": 0.0,
                "raw_registers": [],
            },
            # 负载状态参数（赛题三类核心数据之三）。
            # ⚠️ 推算值：由关节电流相对变化量反推，不是传感器实测。
            # 答辩须如实说明，详见 integration/contract.py 的 CORE_DATA_GROUPS。
            "load_rate": 0.0,
            "timestamp": 0.0,
            "sample_index": 0,
            # 机械臂运动学（官方模块4 要求「实时显示位置、运行速度」）
            "joints": None,
            "motion": None,
            # 报警相关字段由采集循环填充，前端统一按这个结构处理
            "alarm_worst": "NORMAL",
            "alarms": [],
            "diagnosis_ms": 0.0,
        }

    # ================= 采集线程 =================

    def start(self) -> None:
        """
        启动后台采集线程（默认 10Hz）。

        注意：_stop_flag 是一个「停止信号」的Event，未调用 stop() 时它是未 set 状态，
             所以判断「是否已在运行」必须用独立的 _thread_alive 标志，
             不能直接用 _stop_flag，否则首次启动会被误判为已在运行而直接返回。
        """
        if self._thread_alive:
            return  # 已在运行，幂等返回
        # 注册自动停机执行器：诊断服务检测到紧急级报警时会回调它。
        # 这样诊断模块不需要直接依赖设备层，保持解耦。
        diagnostics.set_stop_hook(self._emergency_stop)
        # 启动 SQLite 写库线程（官方要求数据本地存储 ≥7 天）
        storage.start()
        self._stop_flag.clear()
        self._thread_alive = True
        # 【定时器精度补偿】采集循环的等待在 Windows 上精度不达标
        # （Event.wait 量化抖动，实测把 10Hz 压到 9.3Hz）。
        # timeBeginPeriod(1) 把系统定时器提到 1ms，收紧唤醒抖动；
        # 配合 _SAMPLE_TIMER_MARGIN 才能真正稳定过 10Hz 线。
        self._hires_timer = _enable_highres_timer()
        # 【Step47 修复】在采集线程启动前捕获主事件循环。
        # 采集线程是普通线程，里面调 asyncio.get_running_loop() 必定抛
        # RuntimeError（实测确认），所以必须在这里——此时 FastAPI 的
        # 事件循环正在运行——抓一次存下来给 _broadcast 用。
        self._loop = _get_loop()
        t = threading.Thread(target=self._collect_loop, daemon=True,
                             name="modbus-collector")
        t.start()
        logger.info("采集线程已启动，频率 %d Hz，主事件循环%s",
                    config.METRIC_SAMPLE_MIN_HZ,
                    "已捕获" if self._loop else "未捕获（实时推送不可用）")

    def stop(self) -> None:
        """停止采集线程。"""
        self._stop_flag.set()
        self._thread_alive = False
        # 归还高精度定时器，与 start() 里的申请成对
        if self._hires_timer:
            _disable_highres_timer()
            self._hires_timer = False
        # 停采集前先停存储，确保缓冲区数据能刷进数据库
        storage.stop()
        logger.info("采集线程已停止")

    def _collect_loop(self) -> None:
        """
        采集主循环：在后台线程里反复采样。

        每轮做三件事：
          1. 读一次设备，拿到传感器值与物料信号
          2. 更新内存缓存
          3. 推送给所有 WebSocket 订阅者
        """
        # 目标周期收 5% 补偿定时器唤醒的固有开销。
        # 实测：只开 timeBeginPeriod 是 9.92Hz，仍会被 sample_hz_ok
        # 的 `>= 10` 判成不达标；收到 0.95 才是 10.47Hz。
        interval = config.DEFAULT_SAMPLE_INTERVAL * _SAMPLE_TIMER_MARGIN
        count_window: list[float] = []                # 用于算实测频率

        while not self._stop_flag.is_set():
            loop_start = time.perf_counter()
            try:
                frame = device_client.sample_once()
                frame["connected"] = True
                frame["sample_index"] = self._sample_count
                frame["sample_hz"] = round(self._sample_hz, 1)

                # 负载状态参数提升到帧顶层。
                #
                # 【为什么要在这一步搬一次】
                # Modbus 客户端把 load_rate 和温度/电压/电流一起塞在
                # sensors 里（共用一次 FC03 报文），但下游三方——诊断诊断
                # 规则、storage 落库、前端展示——统一读的是帧顶层
                # frame["load_rate"]。不搬的话顶层永远是 _empty_frame()
                # 里的初值 0.0，负载这条数据在链路上是"通了但没接线"。
                frame["load_rate"] = frame.get("sensors", {}).get(
                    "load_rate", 0.0)

                # 机械臂关节角（官方模块4 要求「实时显示机器人位置」）。
                #
                # 【为什么要限频而不是每帧都读】
                # 关节角要额外发一次 FC03，等于把 10Hz 变成 5Hz，
                # 直接影响「数据采集频率 >=10Hz」这个硬指标。
                # 而机械臂关节的变化频率远低于 10Hz——
                # 人工拖动也就每秒几次，2Hz 足够。
                # 所以按时间间隔读取，代价可忽略。
                now = time.time()
                if now - self._last_joint_ts >= JOINT_SAMPLE_INTERVAL:
                    self._last_joint_ts = now
                    try:
                        jd = device_client.read_joints()
                        frame["joints"] = jd
                        # 【2026-10-17新增】速度/加速度解算。
                        # 关键设计：解算**搭关节角的顺风车**，
                        # 在同一个 2Hz 时隙里做，不额外发 FC03。
                        # 若单独给运动量发一次报文，10Hz 会掉到 5Hz，
                        # 直接撞「采集频率 >=10Hz」这条硬指标。
                        frame["motion"] = motion_solver.solve(jd["joints"])
                    except Exception as e:       # noqa: BLE001
                        # 关节读失败不该影响主采集：
                        # 没接孪生软件时这是常态，不是异常。
                        frame["joints"] = None
                        frame["motion"] = None
                        # 解算器状态也要一并清掉——否则下次连上时
                        # 会拿「上次断线前的角度」和「这次的连续帧」做差，
                        # 算出荒唐的速度尖峰。
                        motion_solver.reset()
                        if self._sample_count % 100 == 0:
                            logger.debug("关节角读取失败（可能未接孪生）：%s", e)
                else:
                    frame["joints"] = self._last_joints
                    frame["motion"] = self._last_motion
                self._last_joints = frame["joints"]
                self._last_motion = frame["motion"]

                # 故障诊断：每帧都跑一遍四类诊断算法。
                # 实测单帧耗时 0.007ms，远低于「异常识别 <=1 秒」的要求，
                # 所以放在采集线程里同步执行不会拖慢 10Hz 采集频率。
                diag = diagnostics.on_sample(frame, connected=True)
                frame["alarm_worst"] = diag["worst"]
                frame["alarms"] = diag["alarms"]
                frame["diagnosis_ms"] = diag["diagnosis_ms"]

                # 数据落库（SQLite）。放在诊断之后，这样存进去的帧
                # 带上 alarm_worst，事后能回溯故障时段。
                # save() 内部限流到 1Hz 且只往内存队列塞数据，
                # 实测耗时 2.8μs，不会影响 10Hz 采集频率。
                storage.save(frame)

                with self._lock:
                    self._latest = frame
                self._sample_count += 1

                # 记录最近 1 秒的时间戳，算实测采集频率
                now = time.time()
                count_window.append(now)
                if len(count_window) > 1:
                    span = now - count_window[0]
                    if span >= 1.0:
                        self._sample_hz = (len(count_window) - 1) / span
                        count_window = [now]

                self._broadcast(frame)

            except ModbusError as e:
                self._errors += 1
                self._last_error = str(e)
                # 断线后清空解算器历史。
                # 原因：重连后的第一帧角度与断线前那一帧可能差很远
                # （中间机械臂可能被移动过），拿它们做差会算出
                # 上千°/s 的假速度。宁可让重连后第一帧显示「--」。
                motion_solver.reset()
                # 通信失败也要跑诊断——通信异常本身就是一类诊断算法，
                # 它会在这里判定警告级/紧急级并最终触发自动停机。
                diag = diagnostics.on_sample({}, connected=False)
                # 连接失败时把缓存标记为离线，让前端显示离线状态
                #
                # 【issue #8 · H3 修复 2026-10-21】
                # 原来只更新 _latest，**没有广播**：
                # 依赖 WebSocket 实时推送的前端会一直显示最后一次成功采集的数据，
                # 连接状态也仍是 connected=true —— 明明已经掉线了却看不出来。
                #
                # 用 copy.deepcopy 做快照再改：
                # _latest 里的 alarms 等是嵌套对象，直接改会让其他持有者
                # 看到"被污染"的中间状态。
                with self._lock:
                    frame = copy.deepcopy(self._latest)
                    frame["connected"] = False
                    frame["error"] = str(e)
                    frame["alarm_worst"] = diag["worst"]
                    frame["alarms"] = diag["alarms"]
                    frame["diagnosis_ms"] = diag["diagnosis_ms"]
                    frame["timestamp"] = time.time()
                    self._latest = frame
                # 广播离线帧：推送型前端能立即把状态标成离线
                self._broadcast(frame)
                logger.warning("采集失败（第 %d 次）: %s", self._errors, e)

            except Exception as e:  # noqa: BLE001
                # ⚠️ 【2026-10-26 新增】**兜底异常处理**。
                #
                # 【为什么必须有】
                # 原来只有 `except ModbusError`。任何**非** ModbusError 的
                # 异常（TypeError / AttributeError / KeyError / 甚至
                # 诊断算法里的算术异常）都会**直接终止整个采集线程** ——
                # 而且死得**极其静默**：
                #   · `_thread_alive` 仍是 True → 再调 start() 也不会重启
                #   · `connected` 仍是 True → 页面显示"已连接"
                #   · `sample_hz` 停在最后一次的值 → 指标看起来完全正常
                #   · `total_samples` 冻结，但没人会去核对它
                #
                # 实测踩过：从站被重启（socket 断）后，
                # 后端仍报 connected=true / sample_hz=10.5 / errors=0，
                # 而 `total_samples` 死死停在 5117 不动 ——
                # **看起来一切正常，实际早就没在采集了**。
                # 答辩现场若出现这情况，等于现场演示数据是假的。
                #
                # ⇒ 任何异常都必须被捕获：线程继续跑，
                #   状态如实标记为离线，并记下真实原因。
                self._errors += 1
                self._last_error = ("%s: %s" % (type(e).__name__, e))[:200]
                try:
                    motion_solver.reset()
                    diag = diagnostics.on_sample({}, connected=False)
                    with self._lock:
                        frame = copy.deepcopy(self._latest)
                        frame["connected"] = False
                        frame["error"] = self._last_error
                        frame["alarm_worst"] = diag["worst"]
                        frame["alarms"] = diag["alarms"]
                        frame["diagnosis_ms"] = diag["diagnosis_ms"]
                        frame["timestamp"] = time.time()
                        self._latest = frame
                    self._broadcast(frame)
                except Exception as e2:  # noqa: BLE001
                    # 连兜底处理都失败时，至少要留下痕迹，
                    # 否则线程死了都没人知道。
                    logger.error("采集兜底处理也失败: %s: %s",
                                 type(e2).__name__, e2)
                logger.warning("采集遇到未预期异常（第 %d 次）: %s: %s",
                               self._errors, type(e).__name__, e)

            # 控制循环节奏，保证频率稳定在目标值
            #
            # 【为什么用 time.sleep 而不是 self._stop_flag.wait()】
            # Event.wait 在 Windows 上走 WaitForSingleObject，唤醒精度是
            # 分档量化的、不可预测（wait(0.095) 实测 107.5ms、wait(0.090)
            # 实测 93.8ms），光换高精度定时器也压不住。
            # time.sleep 走高精度定时器，精度平滑可预测。
            # 代价是不可中断，但 stop() 不 join 线程，不存在阻塞问题。
            elapsed = time.perf_counter() - loop_start
            sleep_time = max(0.0, interval - elapsed)
            if sleep_time > 0:
                time.sleep(sleep_time)

    # ================= WebSocket 广播 =================

    async def subscribe(self, websocket) -> None:
        """注册一个 WebSocket 客户端，并先把最新一帧发过去。"""
        # 【issue #8 · H2 修复 2026-10-21】
        # 原来是「先注册再发送」：如果这一帧发送失败（客户端已断开），
        # 订阅者已经进了集合，却永远不会有人把它清掉 —— 订阅者泄漏。
        # 改成「先发成功再注册」：失败就让这次订阅自然失败，
        # 不留下无效连接。
        #
        # 【2026-10-22 review 修正 —— 队头阻塞】
        # 这里同时承担**内存护栏**：订阅者总数有界（_MAX_SUBSCRIBERS）。
        # 广播闸门已改成「按订阅者隔离」（不再有共享桶），
        # 总在途任务数的上界就靠这个准入限制兜住：
        # 总在途 ≤ _MAX_SUBSCRIBERS × _MAX_PENDING_PER_SUB。
        #
        # 注意必须在 send_json **之前**判：满了就立刻拒绝，
        # 别让新连接白等一次发送。
        if len(self._subscribers) >= self._MAX_SUBSCRIBERS:
            logger.warning(
                "订阅者已达上限 %d，拒绝新连接（内存护栏）",
                self._MAX_SUBSCRIBERS)
            raise RuntimeError(
                f"订阅者数量已达上限 {self._MAX_SUBSCRIBERS}")
        await websocket.send_json(self.get_latest())
        self._subscribers.add(websocket)
        logger.info("新增订阅者，当前订阅数 %d", len(self._subscribers))

    def unsubscribe(self, websocket) -> None:
        """注销一个 WebSocket 客户端。"""
        # discard 本身是幂等的（不存在也不报错），重复移除安全。
        self._subscribers.discard(websocket)
        # 【2026-10-22 review 修正 —— 队头阻塞】同步清掉该订阅者的
        # 在途额度条目，防止 _pending_by_sub 随订阅者增删无限增长。
        # 注意：此刻可能还有在途任务，它们的 _cleanup 回调会再走一次
        # 「-1 后归零即 pop」—— 键已不存在时 pop(None) 是安全的空操作，
        # 不会把 _pending_sends 算成负数（那个计数由 _cleanup 单独维护）。
        with self._pending_lock:
            self._pending_by_sub.pop(id(websocket), None)
        logger.info("移除订阅者，当前订阅数 %d", len(self._subscribers))

    async def _send_with_timeout(self, ws, frame: dict) -> None:
        """
        带超时的发送。

        【issue #8 · H2 修复 2026-10-21】
        慢客户端如果卡住，裸 send_json 会让协程一直挂着，
        发送任务持续积压。所以加超时，超时即视为该订阅者已失效。
        """
        await asyncio.wait_for(ws.send_json(frame), timeout=self._SEND_TIMEOUT_S)

    def _broadcast(self, frame: dict) -> None:
        """
        把一帧数据推送给所有 WebSocket 订阅者。

        【为什么不能用 asyncio.get_running_loop() —— Step47 实测踩坑】
        采集线程是**普通线程**，不是 asyncio 线程。
        在普通线程里调 get_running_loop() 必然抛：
            RuntimeError: no running event loop
        原代码把这个异常当成「正常情况」静默 return，
        于是**实时推送从来没发生过**，页面只能靠手动点更新才变。
        而页面上的温度/电压/电流曲线却是动的——
        因为那些走了另一条轮询路径，掩盖了推送失效的事实。

        正解：start() 时在事件循环正在运行时捕获一次，
        存进 self._loop，之后用 run_coroutine_threadsafe 投递。
        """
        if not self._subscribers:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            # 不再静默跳过——记一次日志，否则现场很难察觉推送没生效
            if not getattr(self, "_warned_no_loop", False):
                self._warned_no_loop = True
                logger.warning(
                    "主事件循环未捕获，实时推送不可用（页面需手动刷新）")
            return

        # 【issue #8 · H2 修复 2026-10-21】
        # 原来是把 run_coroutine_threadsafe 的返回值**直接丢掉**：
        #
        #     asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)
        #
        # 问题：send_json 是在事件循环里执行的，异常发生在**异步任务内部**，
        # 外层线程的 try/except 根本捕获不到。
        # 于是 dead 列表永远是空的 —— 客户端断开后，
        # 订阅者仍留在集合里，订阅者泄漏 + 发送任务积压。
        #
        # 修法：保存 Future，用 add_done_callback 在任务完成时检查异常，
        # 失败就把该订阅者移除。同时加发送超时与在途任务上限，
        # 避免慢客户端把内存吃光。
        # 【issue #8 · H2 修正 2026-10-22 —— 在途任务计数改为实例级】
        #
        # 原来这里是 `pending = 0` + 循环内 `pending += 1`，
        # 每次广播都从 0 重新计数 —— 它统计的是
        # 「本次广播里第几个订阅者」，而不是注释宣称的「在途未完成发送任务数」：
        #
        #   - 订阅者 > 64 时，第 65 个及以后的会在**每次广播**里被无条件下线，
        #     与它们是否健康、是否慢完全无关；
        #   - 反过来，单个慢客户端堆积几百个未完成的 future，
        #     只要订阅者总数 ≤64，这段背压逻辑就永远不会触发 ——
        #     注释承诺的「避免慢客户端把内存吃光」并没有实现。
        #
        # 现在改成实例级的 `_pending_sends`：
        #   投递 +1、任务完成（成功/失败/取消）-1，是**真实在途数**。
        # 超过上限时**跳过本帧**，而不是下线订阅者 ——
        # 「系统忙」不等于「客户端坏了」，不能因为忙就把人踢下线。
        #
        # 【2026-10-22 review 修正 —— 轮转，避免尾部队列被饿死】
        # 原来超限时用的是 `break`：
        #
        #     if self._pending_sends >= self._MAX_PENDING_SENDS:
        #         skipped += 1
        #         break                      # ← 直接跳出整个循环
        #
        # 两个问题：
        #   ① **skipped 计数恒为 1** —— break 之后循环就结束了，
        #      后面还有多少订阅者没收到帧，一个都没统计。
        #      日志说「跳过 1 个订阅者」，实际可能跳过了几十个。
        #   ② **尾部队列被长期饿死** —— `_subscribers` 是 set，
        #      同一进程内 `list(set)` 的顺序是**稳定的**。
        #      于是每次广播都是「靠前的那批拿到帧、靠后的那批永远拿不到」。
        #      前 64 个订阅者畅通无阻，第 65 个之后**永远收不到任何帧** ——
        #      这不是「忙时降级」，是「这些客户端被静默抛弃」。
        #
        # 修法：**轮转（round-robin）**。
        # 每次广播从上次结束的位置继续，让每个订阅者轮到。
        # 配合 `continue` 把真正没收到帧的订阅者**逐个计数**。
        #
        # ⚠️ 为什么要先排序 —— `_subscribers` 是 set，
        # `list(set)` 的顺序虽然在同一进程内稳定，
        # 但**增删元素后会漂移**，游标指向的位置就不可靠了。
        # 按 id 排序给出一个确定的全序：
        # 只要订阅者还在集合里，它的位置就不会莫名变动。
        # （id 只在本次排序内用于定序，不承载任何业务含义）
        subs = sorted(self._subscribers, key=id)
        start = 0
        if subs:
            # 从上次停下的位置开始 → 尾部队列下一帧就能轮到
            start = getattr(self, "_rr_cursor", 0) % len(subs)
            subs = subs[start:] + subs[:start]
        skipped = 0
        sent = 0
        for ws in subs:
            # ---- 背压：投递**之前**检查在途任务数 ----
            # 必须在投递前判断：run_coroutine_threadsafe 一旦调用，
            # 协程就已经进事件循环了，那时再「跳过」也停不下来。
            # 【2026-10-22 review 修正 —— 队头阻塞】
            # 原来这里判的是**全局共享桶** self._pending_sends >= _MAX_PENDING_SENDS，
            # 于是「几个慢客户端」就能占满名额，
            # 让**完全健康的前端**也被 continue 跳过数秒。
            #
            # 现在额度**只按订阅者隔离**判：
            # 该订阅者自己的在途数超上限 → 只跳过它自己。
            #
            # 刻意**不再**保留 `or self._pending_sends >= _MAX_PENDING_SENDS`
            # 这道全局闸门 —— 只要它还在，队头阻塞就只是被推迟而非消除
            # （实测全局桶=4、per_sub=2、2 个慢客户端时健康端只收到 2/60 帧）。
            # 内存护栏改由 _MAX_SUBSCRIBERS 在订阅准入处承担：
            # 总在途 ≤ _MAX_SUBSCRIBERS × _MAX_PENDING_PER_SUB。
            #
            # 注意保留 `continue` 而不是 `break`：
            # break 会让 skipped 停在 1，且尾部队列被饿死。
            sub_id = id(ws)
            with self._pending_lock:
                mine = self._pending_by_sub.get(sub_id, 0)
                if mine >= self._MAX_PENDING_PER_SUB:
                    # 只跳过本订阅者 —— 其他订阅者继续投递，不受牵连。
                    skipped += 1
                    continue
                self._pending_by_sub[sub_id] = mine + 1
                self._pending_sends += 1
            sent += 1
            try:
                # 包一层 wait_for：慢客户端不会让这个协程永远挂着。
                # 超时算失败，走下面的 _cleanup 把订阅者摘掉。
                fut = asyncio.run_coroutine_threadsafe(
                    self._send_with_timeout(ws, frame), loop)
            except Exception as e:                   # noqa: BLE001
                # 投递本身就失败（事件循环已关闭等）→ 归还计数 + 直接移除
                with self._pending_lock:
                    self._pending_sends -= 1
                    _sid = self._pending_by_sub.get(sub_id, 0) - 1
                    if _sid > 0:
                        self._pending_by_sub[sub_id] = _sid
                    else:
                        # 归零就删掉条目，避免字典随订阅者增删无限增长
                        self._pending_by_sub.pop(sub_id, None)
                self._subscribers.discard(ws)
                logger.debug("推送投递失败，移除该订阅者：%s", e)
                continue

            def _cleanup(fut, subscriber=ws):
                """发送任务完成后的清理：失败/取消都要摘掉订阅者。"""
                # 无论成功失败，在途计数都要减 —— 否则会永久虚高，
                # 触发不必要的限流。
                sid = id(subscriber)
                with self._pending_lock:
                    self._pending_sends -= 1
                    left = self._pending_by_sub.get(sid, 0) - 1
                    if left > 0:
                        self._pending_by_sub[sid] = left
                    else:
                        # 归零即删除，防止 dict 随订阅者增删无限增长
                        self._pending_by_sub.pop(sid, None)
                if fut.cancelled():
                    self._subscribers.discard(subscriber)
                    return
                try:
                    exc = fut.exception()
                except Exception:                    # noqa: BLE001
                    exc = True
                if exc is not None:
                    self._subscribers.discard(subscriber)
                    logger.debug("推送失败，移除该订阅者")

            # 【附带修正】原来 `continue` 那一支（积压超限）里，
            # fut 已经投递出去、却没有注册 _cleanup ——
            # 异常永远不会被检索（Future 悬着，还会打
            # "Future exception was never retrieved" 警告），
            # 也不会被取消。
            # 现在超限时**根本不投递**，不存在悬空的 future；
            # 而投递成功的每一个 future 都注册了 _cleanup。
            fut.add_done_callback(_cleanup)

        # 【2026-10-22 review 修正】推进轮转游标 ——
        # 下一帧从「本帧第一个没拿到帧的订阅者」之后开始，
        # 这样被跳过的订阅者下一帧就排到前面，**不会有人被永久饿死**。
        #
        # sent = 本帧为多少个订阅者预留了在途名额（即成功投递的个数）。
        # 投递失败的订阅者已被移出集合，不会在下一帧出现，
        # 游标越过它无害。
        if subs:
            self._rr_cursor = (start + sent) % len(subs)

        if skipped:
            logger.warning(
                "在途发送任务已达上限 %d，本次广播跳过 %d 个订阅者"
                "（订阅者保留，下一帧轮转重试）",
                self._MAX_PENDING_SENDS, skipped)

    # ================= 对外查询接口 =================

    def get_latest(self) -> dict:
        """取最新一帧缓存数据（线程安全）。"""
        with self._lock:
            return dict(self._latest)

    def get_status(self) -> dict:
        """
        返回系统运行状态，供前端状态栏与答辩演示使用。

        包含：连接状态、采集频率、耗时统计、错误统计、地址表信息。
        """
        lat = device_client.get_latency_stats()
        hz_ok = self._sample_hz >= config.METRIC_SAMPLE_MIN_HZ
        lat_ok = lat["max_ms"] <= config.METRIC_STATUS_MAX_MS
        # 把报警状态并入系统状态，前端一个接口就能拿到全部运行信息
        return {
            "connected": device_client.connected,
            "protocol": "Modbus TCP",
            # Step26：不再写死 config.HOST/PORT，改读当前档案。
            # 这样用户在页面切档案后，状态栏显示的才是真实连接目标。
            "target": device_client.target,
            "device_name": device_client.name,
            "profile_count": profile_store.count(),
            "sample_hz": round(self._sample_hz, 1),
            "sample_hz_ok": hz_ok,
            "total_samples": self._sample_count,
            "errors": self._errors,
            "last_error": self._last_error,
            "latency": lat,
            # 【P1-4】秒级聚合：覆盖 60 秒窗口，回答
            # 「最近一分钟里有没有抖动、最坏的一次发生在多久前」。
            # lat 里的 max_ms 只覆盖最近 200 条（≈6.7 秒），
            # 评委问「那 10 分钟里有没有一次抖动」时答不出来。
            "latency_buckets": device_client.get_latency_buckets(),
            "latency_ok": lat_ok,
            "alarm": diagnostics.get_status(),
            "storage": storage.get_stats(),
            "metrics": {
                "cmd_max_ms": config.METRIC_CMD_MAX_MS,
                "status_max_ms": config.METRIC_STATUS_MAX_MS,
                "sample_min_hz": config.METRIC_SAMPLE_MIN_HZ,
            },
        }

    # ================= 自动停机执行器 =================

    @staticmethod
    def _emergency_stop() -> tuple[bool, str]:
        """
        紧急级报警的停机动作（由诊断服务在检测到紧急级时调用）。

        官方要求「紧急停机响应时间 <=200ms」，
        这里就是停机动作本体：写一个线圈，理论耗时 0.5ms 左右。

        返回：(是否成功, 说明)
        """
        try:
            device_client.set_robot_running(False)
            device_client.set_gripper_close(False)
            return True, "机器人与夹爪已停止"
        except ModbusError as e:
            return False, f"停机指令下发失败: {e}"
        except Exception as e:
            return False, f"停机异常: {e}"

    # ================= 业务动作 =================

    def set_robot(self, running: bool) -> dict:
        """
        业务动作：启动 / 停止机器人。

        返回：
            {"ok": True/False, "elapsed_ms": 耗时, "detail": 说明}
        「指令下发 <=100ms」这个指标就靠elapsed_ms 来证明。
        """
        return self._timed_action(
            "启动机器人" if running else "停止机器人",
            lambda: device_client.set_robot_running(running),
        )

    def set_gripper(self, closed: bool) -> dict:
        """业务动作：夹爪闭合 / 张开。"""
        return self._timed_action(
            "夹爪闭合" if closed else "夹爪张开",
            lambda: device_client.set_gripper_close(closed),
        )

    def set_peripheral(self, device: str, on: bool) -> dict:
        """
        业务动作：指示灯开关 / 风扇启停（官方 2.2.2 基础外设控制）。

        参数：
            device: "indicator_light" 或 "fan"（也接受 light / light_on 这类简写）
            on:     True 开 / False 关
        返回：
            与 set_robot/set_gripper 同构的 {"ok", "action", "elapsed_ms", ...}

        【为什么不复用 /api/connection/peripheral 的代码】
        那个接口是「给页面按钮用」的，返回结构里带 device_name/target/note，
        面向展示；这里要的是 _timed_action 的统一结构，
        这样语音链路和按钮链路的下发耗时都能进同一份统计，
        不会出现「按钮 0.4ms、语音不知道多久」这种举证缺口。
        """
        name = _peripheral_display(device)
        if device in ("indicator_light", "light", "light_on", "light_off"):
            return self._timed_action(
                f"{name}{'点亮' if on else '熄灭'}",
                lambda: device_client.set_indicator_light(on),
            )
        if device in ("fan", "fan_on", "fan_off"):
            return self._timed_action(
                f"{name}{'启动' if on else '停止'}",
                lambda: device_client.set_fan(on),
            )
        return {"ok": False, "action": name,
                "error": f"不支持的外设 {device!r}，可用：indicator_light / fan",
                "elapsed_ms": 0.0}

    def _timed_action(self, name: str, func) -> dict:
        """
        执行一个业务动作并测量端到端耗时。

        这是验证「指令下发 <=100ms」的核心方法：
        从接到指令到现场设备写成功，全程计时。
        """
        t0 = time.perf_counter()
        try:
            func()
        except ModbusError as e:
            return {"ok": False, "action": name, "error": str(e),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2)}
        elapsed = (time.perf_counter() - t0) * 1000
        ok = elapsed <= config.METRIC_CMD_MAX_MS
        return {
            "ok": True,
            "action": name,
            "elapsed_ms": round(elapsed, 2),
            "metric_ok": ok,
            "metric_limit_ms": config.METRIC_CMD_MAX_MS,
        }

    # ================= 中文指令解析 =================

    def parse_chinese(self, text: str) -> dict:
        """
        解析一句中文口令并执行对应动作。

        参数：
            text: 操作员说的中文，如「把机器人停下来」
        返回：
            {
              "ok": 是否成功,
              "text": 原始输入,
              "action": 识别到的动作名,
              "reply": 给人看的回复,
              "source": 识别来源 llm / keyword，用于展示 AI 是否生效,
              "confidence": 置信度,
              "cost_ms": 解析耗时,
              "elapsed_ms": 执行耗时（查询类为读数耗时）
            }

        设计要点：
          - 主路径走大模型（backend/app/services/command_parser.py 负责语义理解）
          - 大模型不可用时自动降级到关键词表，答辩现场断网也不会瘫痪
          - 查询类指令不写设备，只读缓存，安全无副作用
          - 识别不出来时不猜着执行，直接提示可用说法（现场误操作代价高）
        """
        from backend.app.services.command_parser import parse_command

        # ---- 第一步：语义理解（LLM 优先，关键词兜底）----
        parsed = parse_command(text)
        action = parsed["action"]

        # ---- 第二步：按识别结果执行 ----
        t0 = time.perf_counter()

        if action == "query":
            frame = self.get_latest()
            s = frame.get("sensors", {})
            reply = (f"当前温度 {s.get('temp_1', 0)}℃，"
                     f"电压 {s.get('voltage_1', 0)}V，"
                     f"电流 {s.get('current_1', 0)}A，"
                     f"负载率 {frame.get('load_rate', 0)}%；"
                     f"物料{'已到位' if frame.get('material_arrived') else '未到位'}；"
                     f"从站{'在线' if frame.get('connected') else '离线'}")
            return {
                "ok": True, "text": text, "action": "query", "reply": reply,
                "source": parsed["source"], "confidence": parsed["confidence"],
                "parse_ms": parsed["cost_ms"],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

        if action == "unknown":
            # 【提示语要具体】原先无论为什么没听懂，一律回「没听懂。可说：…」。
            # 但「最后机器人。」这种残缺指令的原因很清楚（只说了对象没说动作），
            # 用户需要知道的是"补上动作"，而不是再背一遍可用清单。
            # 因此优先用解析器给出的具体原因，只有它没给时才退回通用清单。
            reason = (parsed.get("reason") or "").strip()
            if reason and "没听懂" not in reason and "无法识别" not in reason:
                reply = f"{reason} 也可说：启动机器人 / 停止机器人 / 夹爪闭合 / " \
                        f"夹爪张开 / 打开指示灯 / 关掉风扇 / 查看状态"
            else:
                reply = ("没听懂。可说：启动机器人 / 停止机器人 / "
                         "夹爪闭合 / 夹爪张开 / 打开指示灯 / 关掉风扇 / "
                         "查看状态")
            return {
                "ok": False, "text": text, "action": "unknown",
                "reply": reply,
                "source": parsed["source"], "confidence": parsed["confidence"],
                "parse_ms": parsed["cost_ms"],
                "reason": parsed["reason"],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

        if action == "robot_on":
            r = self.set_robot(True)
        elif action == "robot_off":
            r = self.set_robot(False)
        elif action == "gripper_close":
            r = self.set_gripper(True)
        elif action == "gripper_open":
            r = self.set_gripper(False)
        elif action in ("light_on", "light_off", "fan_on", "fan_off"):
            # 外设：官方 2.2.2「语音控制指示灯开关、风扇启停」。
            # 这一条原先**完全没有**——十个动作里只有 6 个能执行，
            # 且「打开指示灯」会被解析成 robot_on（启动整台机器人），
            # 属现场危险误动作。现在 action 由 command_parser 保证是外设类，
            # 这里只负责按 on/off 落到对应线圈。
            dev = "indicator_light" if action.startswith("light") else "fan"
            r = self.set_peripheral(dev, action.endswith("_on"))
        else:
            # 兜底：未知 action 不猜着执行，直接如实报错。
            # 原先这里是 `else: # gripper_open`，任何新动作都会掉进夹爪张开，
            # 静默做了个没人要的动作 —— 比报错更糟。
            return {
                "ok": False, "text": text, "action": action,
                "reply": f"暂不支持「{action}」这个动作，未执行任何设备操作",
                "source": parsed["source"], "confidence": parsed["confidence"],
                "parse_ms": parsed["cost_ms"],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

        return {
            "ok": r.get("ok", False),
            "text": text,
            "action": action,
            "reply": (f"{r.get('action', action)}"
                      + (f"，耗时 {r.get('elapsed_ms')}ms"
                         if r.get("ok") else f"，失败：{r.get('error', '')}")),
            "source": parsed["source"],
            "confidence": parsed["confidence"],
            "parse_ms": parsed["cost_ms"],
            "elapsed_ms": r.get("elapsed_ms", 0.0),
            "metric_ok": r.get("metric_ok"),
        }


# 模块级单例
data_service = DataService()


# ============================================================
# 多设备并发采集（官方 2.2.3「支持同时连接至少 3 台工业设备」举证）
# ============================================================

class MultiDeviceCollector:
    """
    为**每台**设备独立采集数据，而不只是「连上」它们。

    【为什么必须有这个 —— 原来的举证漏洞】
    原来 `_collect_loop` 采集的是模块级单例 `device_client`
    （`_profile=None`，跟随当前激活档案）。
    `DeviceManager` 里另外几台**只连不采**——
    能证明「3 台都连上了」，证明不了「3 台的数据都在实时更新」。
    评委问「这 3 台的数据都在实时更新吗」，答案是**否**。

    【为什么是「单线程轮询」而不是「每台一个线程」】
    赛题的「数据采集频率 ≥10Hz」是**按设备算**的，
    但 3 台各起一个 10Hz 线程 = 30Hz 的 Modbus 往返，
    在同一总线上会互相挤占，实测单台采集频率反而掉到 3~4Hz ——
    **指标达标但行为错误**，正是这个项目一直在避免的。

    所以选「一个线程轮询 N 台，每台 ~3.3Hz」。
    3.3Hz 对「设备状态实时显示」是够的
    （人眼能分辨的刷新上限也就 10Hz 以上，而变化以秒级为主），
    而主设备仍跑满 10Hz不受影响。

    【为什么主设备不受影响】
    `device_client` 是「跟随当前档案」的那一台，
    它由 `_collect_loop` 以 10Hz 采集。
    本类**排除**主设备，只采其余设备 —— 于是：
      - 主设备：10Hz（对应官方「数据采集频率 ≥10Hz」硬指标）
      - 其余设备：~3.3Hz（用于证明「多台设备数据都在实时更新」）

    【线程模型】
    单独一个后台线程，不复用 `_collect_loop`——
    两个线程各自独立计时，一个设备慢不会拖累另一个的节奏。
    """

    #: 轮询周期（秒）。10Hz 主循环每 3 轮读一台其余设备 → ~3.3Hz
    TICK = 0.3

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._alive = False
        self._lock = threading.Lock()
        # profile_id -> 最近一帧
        self._frames: dict[str, dict] = {}
        # profile_id -> 实测采集频率
        self._hz: dict[str, float] = {}
        self._errors: dict[str, str] = {}
        self._tick_count = 0
        self._windows: dict[str, list[float]] = {}

        # profile_id -> 该设备**专属**的诊断引擎
        #
        # 【为什么每台要独立的引擎，而不是共用全局单例】
        # diagnostics.DiagnosticService 是单例，rules 里的规则实例带
        # **去抖计数器状态**（overload_frames=20 等）。
        # 共用的话，两台设备的「连续超限帧数」会**互相串扰** ——
        # A 的电流尖峰会消耗 B 的去抖计数，
        # 导致「该报警的不报警、不该报警的误报」。
        #
        # DiagnosticService.__new__ 强制单例，
        # 这里用 object.__new__ 绕过它造独立实例。
        self._diag_engines: dict[str, object] = {}

    # ---------- 生命周期 ----------

    def start(self) -> None:
        if self._alive:
            return
        self._stop.clear()
        self._alive = True
        self._thread = threading.Thread(
            target=self._loop, name="multi-device-collector", daemon=True)
        self._thread.start()
        logger.info("多设备采集线程已启动（其余设备约 %.1fHz）",
                    1.0 / self.TICK)

    def stop(self) -> None:
        self._stop.set()
        self._alive = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    # ---------- 采集主体 ----------

    def _engine_for(self, profile_id: str):
        """取（或建）某台从设备**专属**的诊断引擎。

        【为什么不能共用全局单例】
        `diagnostics.DiagnosticService` 是单例，其 rules 里的规则实例
        带**去抖计数器状态**（`overload_frames=20` 等）。
        共用的话，两台设备的「连续超限帧数」会互相串扰 ——
        A 的电流尖峰会消耗 B 的去抖计数，
        导致「该报警的不报警、不该报警的误报」。

        【怎么造独立实例】
        `DiagnosticService.__new__` 强制走单例（`cls._instance`），
        所以用 `object.__new__` 绕过它，再手动调 `__init__`
        完成状态初始化。
        """
        with self._lock:
            eng = self._diag_engines.get(profile_id)
            if eng is None:
                from backend.app.services import diagnostics as _diag_mod
                eng = object.__new__(_diag_mod.DiagnosticService)
                eng._initialized = False
                eng.__init__()
                self._diag_engines[profile_id] = eng
            return eng

    def _secondary_clients(self):
        """
        列出**除主设备外**的其他设备客户端。

        主设备 = 模块级 `device_client` 当前跟随的那台。
        排除它是为了不让同一台设备被采两遍
        （两遍会重复写库、重复诊断，且白白吃掉一半轮询预算）。
        """
        from backend.app.device.modbus_client import device_manager
        out = []
        main_id = profile_store.current().id if profile_store.current() else ""
        for p in profile_store.enabled_profiles():
            if p.id == main_id:
                continue
            out.append((p, device_manager.client_for(p)))
        return out

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.perf_counter()
            try:
                self._poll_once()
            except Exception as e:                   # noqa: BLE001
                # 单台设备的异常不能拖垮整轮 —— 这是多设备的核心价值。
                logger.debug("多设备轮询异常：%s", e)
            # 减去本轮耗时，保证 TICK 是真实周期而不是「耗时 + TICK」
            rest = self.TICK - (time.perf_counter() - t0)
            if rest > 0:
                self._stop.wait(rest)

    def _poll_once(self) -> None:
        clients = self._secondary_clients()
        if not clients:
            return
        self._tick_count += 1

        for p, cli in clients:
            if self._stop.is_set():
                return
            try:
                frame = cli.sample_once()
                frame["connected"] = True
                frame["profile_id"] = p.id
                frame["device_name"] = p.name
                frame["device_role"] = p.role
                frame["target"] = cli.target
                # 负载率从 sensors 搬到帧顶层（与主采集保持同一约定）
                frame["load_rate"] = frame.get("sensors", {}).get(
                    "load_rate", 0.0)
                frame["latency"] = cli.get_latency_stats()
                # sample_once 返回的是 timestamp（不是 ts）
                frame["ts"] = frame.get("timestamp") or time.time()

                # 【2026-10-28 修复 review：从设备也要有报警级别】
                # 原来这里只采数据、**从不跑诊断**，
                # 所以 get_latest() 里 `entry["alarm_worst"] = f.get("alarm_worst")`
                # 对每一台从设备都取到 None ——
                # 而接口 docstring 却承诺「每台设备的实时传感器值、
                # **报警级别**、物料信号」。
                #
                # 评委按 docstring 核对报警字段时看不到任何级别，
                # 且无法区分「这台没有报警（NORMAL）」与
                # 「这台压根没做诊断」——
                # 正好是「能力拿不出证据」的同类问题。
                #
                # 用**该设备专属**的诊断引擎（见 __init__ 的说明），
                # 避免去抖状态跨设备串扰。
                _diag = self._engine_for(p.id)
                _d = _diag.on_sample(frame, connected=True)
                frame["alarm_worst"] = _d.get("worst", "NORMAL")
                frame["alarms"] = _d.get("alarms", [])
                frame["diagnosis_ms"] = _d.get("diagnosis_ms", 0.0)

                with self._lock:
                    self._frames[p.id] = frame
                    self._errors.pop(p.id, None)
                    self._note_sample(p.id)

            except ModbusError as e:
                # 记错误但**不删帧** —— 页面要能看到「最后一次成功的数据
                # + 什么时候断的」，而不是变成空白。
                with self._lock:
                    self._errors[p.id] = str(e)

    def _note_sample(self, pid: str) -> None:
        """记录采样时刻，用于算每台设备的实测频率。"""
        now = time.time()
        win = self._windows.setdefault(pid, [])
        win.append(now)
        if len(win) > 1:
            span = now - win[0]
            if span >= 1.0:
                self._hz[pid] = (len(win) - 1) / span
                self._windows[pid] = [now]

    # ---------- 对外读取 ----------

    def get_latest(self) -> dict:
        """
        返回全部设备的实时数据（答辩举证用）。

        对应接口 `GET /api/devices/latest`。
        """
        from backend.app.device.modbus_client import device_manager
        with self._lock:
            frames = dict(self._frames)
            errors = dict(self._errors)
            hz = dict(self._hz)
        main_id = profile_store.current().id if profile_store.current() else ""

        devices = []
        for p in profile_store.enabled_profiles():
            f = frames.get(p.id)
            is_main = (p.id == main_id)
            entry = {
                "profile_id": p.id,
                "name": p.name,
                "role": p.role,
                "target": f"{p.host}:{p.port}#{p.slave_id}",
                "connected": bool(f) or p.id not in errors,
                "error": errors.get(p.id),
                "is_main": is_main,
            }

            if is_main:
                # 主设备的数据由主采集线程持有（它跑满 10Hz），
                # 这里直接引用，不重复采一遍。
                mf = data_service.get_latest()
                entry["sample_hz"] = mf.get("sample_hz")
                entry["sample_source"] = "主采集线程（10Hz）"
                entry["age_s"] = 0.0 if mf.get("connected") else None
                ms = mf.get("sensors", {}) or {}
                entry["sensors"] = {
                    "temp_1": ms.get("temp_1"),
                    "voltage_1": ms.get("voltage_1"),
                    "current_1": ms.get("current_1"),
                    "load_rate": mf.get("load_rate"),
                }
                entry["alarm_worst"] = mf.get("alarm_worst")
                entry["material_arrived"] = mf.get("material_arrived")
            else:
                entry["sample_hz"] = round(hz.get(p.id, 0.0), 1)
                entry["sample_source"] = "多设备采集线程"
                entry["age_s"] = (round(time.time() - f["ts"], 1)
                                  if f and f.get("ts") else None)
                if f:
                    s = f.get("sensors", {}) or {}
                    entry["sensors"] = {
                        k: s.get(k) for k in
                        ("temp_1", "voltage_1", "current_1", "load_rate")
                    }
                    entry["alarm_worst"] = f.get("alarm_worst")
                    entry["material_arrived"] = f.get("material_arrived")
                else:
                    entry["sensors"] = None
            devices.append(entry)

        return {
            "collected": len(frames),
            "total": len(devices),
            "alive": self._alive,
            "tick_hz": round(1.0 / self.TICK, 2),
            "devices": devices,
            "note": (
                "主设备（当前激活档案）由主采集线程以 10Hz 采样，"
                "is_main=true；其余设备由多设备采集线程约 3.3Hz 采样。"
                "全部设备的传感器值都在实时更新 —— 这是官方 2.2.3"
                "「支持同时连接至少 3 台工业设备」的举证。"
            ),
            # 【2026-10-28 新增】从设备也做诊断的口径说明 ——
            # 原来从设备从不跑诊断，alarm_worst 恒为 null，
            # 评委无法区分「没报警」与「没诊断」。
            "note_alarm": (
                "每台设备都独立跑诊断（每台一套去抖状态，互不串扰）。"
                "alarm_worst 为 NORMAL 表示「诊断过、没报警」；"
                "null 表示「这一台还没采到第一帧」。"
                "从设备采样率约 3.3Hz，"
                "故过载告警的确认时间约为 20 帧 / 3.3Hz ≈ 6 秒"
                "（主设备 10Hz 时约 2 秒）—— 这是去抖窗口按 10Hz 设计的结果。"
            ),
        }


#: 多设备采集单例
multi_collector = MultiDeviceCollector()