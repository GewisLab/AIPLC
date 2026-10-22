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

    def __init__(self):
        if getattr(self, "_started", False):
            return

        # 缓存的最新一帧数据，结构见 _empty_frame()
        self._latest: dict[str, Any] = self._empty_frame()

        # 订阅者集合 + 主事件循环引用（见 _broadcast 的说明）
        self._subscribers: set[Any] = set()
        # 待清理的订阅者（2026-10-22 新增）。
        # 推送失败是**在协程内部**发生的，异常封装在 Future 里，
        # 而 done_callback 运行在事件循环线程——
        # 不能在那里直接改 self._subscribers（采集线程正在遍历它，
        # 跨线程改会触发 RuntimeError: Set changed size during iteration）。
        # 所以回调只往这个集合里塞，由采集线程在下一轮 _broadcast 统一清理。
        self._dead_subscribers: set[Any] = set()
        # 单槽邮箱：ws -> 待发帧。2026-10-22 新增。
        # 语义：每个订阅者最多一帧在途 + 一帧待发，
        # 防止事件循环被阻塞时帧无界堆积（详见 _broadcast 里的说明）。
        self._pending_push: dict[Any, Any] = {}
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
                with self._lock:
                    self._latest["connected"] = False
                    self._latest["error"] = str(e)
                    self._latest["alarm_worst"] = diag["worst"]
                    self._latest["alarms"] = diag["alarms"]
                    self._latest["diagnosis_ms"] = diag["diagnosis_ms"]
                logger.warning("采集失败（第 %d 次）: %s", self._errors, e)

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
        self._subscribers.add(websocket)
        logger.info("新增订阅者，当前订阅数 %d", len(self._subscribers))
        await websocket.send_json(self.get_latest())

    def unsubscribe(self, websocket) -> None:
        """
        注销一个 WebSocket 客户端。

        【2026-10-22】同时清掉单槽邮箱里的待发帧——
        否则这个 ws 对象会被 _pending_push 继续持有，
        内存一样泄漏不下（只是换了个地方藏）。
        """
        self._subscribers.discard(websocket)
        self._dead_subscribers.discard(websocket)
        self._pending_push.pop(websocket, None)
        logger.info("移除订阅者，当前订阅数 %d", len(self._subscribers))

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
        # ---------- 先清理上一轮标记的死亡订阅者（2026-10-22 新增）----------
        # 推送失败的订阅者由 _on_push_done 标记到这里（运行在事件循环线程），
        # 在采集线程里统一移除，避免跨线程改动正在遍历的集合。
        if self._dead_subscribers:
            for ws in list(self._dead_subscribers):
                self._subscribers.discard(ws)
                self._dead_subscribers.discard(ws)
            logger.info("已清理 %d 个失效的 WebSocket 订阅者",
                        len(self._subscribers))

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

        # ---------- 2026-10-22 修复：死订阅者永不回收 + 帧堆积 ----------
        #
        # 【原实现的 bug】
        #     asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)
        # 这一句的**同步**部分只负责把协程排进 loop 的队列，
        # 立刻返回 concurrent.futures.Future 就结束了。
        # 真正的网络错误（客户端已断开、TCP 写失败）发生在**协程内部**，
        # 异常被封装在返回的 Future 里——
        # 而那个 Future 被直接丢弃、从未 .result()，
        # 所以 except 分支几乎永远抓不到，dead 列表恒为空。
        #
        # 后果：
        #   1. 客户端异常断开（关标签页、网络抖动、笔记本休眠）时，
        #      该 WebSocket 对象永久滞留在 self._subscribers 里
        #   2. 采集线程每帧（10Hz）仍向这个死对象 send_json，
        #      每次都创建一个注定失败的协程 + Future
        #      → 永久性的内存泄漏 + 无效 CPU 开销
        #   3. 长时间答辩（反复开关页面）后 _subscribers 会积累几十个死对象
        #
        # 【修法】
        #   - 保存 Future 引用，加 done_callback 在**事件循环线程**里检查异常，
        #     失败则把该订阅者加入待清理集合
        #   - 待清理集合由采集线程在下一次 _broadcast 时统一处理
        #     （回调在 loop 线程执行，不能直接碰 self._subscribers 集合）
        dead = []
        for ws in list(self._subscribers):
            # ---------- 单槽邮箱：同一订阅者最多只有一帧在途 ----------
            #
            # 【为什么需要】
            # 事件循环被阻塞时（改端点前的旧代码：一次 LLM 调用能占 1.6 秒），
            # 采集线程仍以 10Hz 往 loop 的队列里投递。
            # 8 秒阻塞 = 80 帧/订阅者堆积在队列里，
            # 阻塞结束后这 80 帧会**连续全部发送**——
            # 前端看到的是「曲线突然疯狂刷新 8 秒的数据」而不是平滑的 10Hz。
            #
            # 【怎么做】
            # 每个订阅者只保留「一帧在途」：
            #   上一帧还没发出去时，新帧直接**替换**待发的那一帧，不排队。
            # 对实时监控来说这是**语义正确**的——
            # 中间那些帧本来就没有价值，
            # 客户端要的是「现在是什么样」，不是「过去 8 秒每一刻是什么样」。
            #
            # 代价：极端阻塞时会丢中间帧。
            # 这是刻意的取舍：宁可丢帧，也不要让客户端收到一串过期数据。
            if ws in self._pending_push:
                # 上一帧还在途，用新帧覆盖待发内容
                self._pending_push[ws] = frame
                continue
            self._pending_push[ws] = frame
            try:
                fut = asyncio.run_coroutine_threadsafe(
                    self._send_one(ws, frame), loop)
            except Exception as e:                   # noqa: BLE001
                # 投递阶段就失败（loop 已关闭等）——立刻标记清理
                dead.append(ws)
                self._pending_push.pop(ws, None)
                logger.debug("推送投递失败，移除该订阅者：%s", e)
                continue
            # 投递成功不代表发送成功：send_json 的异常在协程内部，
            # 只能通过 Future 的 done_callback 观察
            fut.add_done_callback(
                lambda f, _ws=ws: self._on_push_done(_ws, f))

        # 统一清理（采集线程执行，与回调线程解耦）
        for ws in dead:
            self._subscribers.discard(ws)

    async def _send_one(self, ws, frame) -> None:
        """
        发送一帧给订阅者，并在发送后补发「待发的新帧」。

        【为什么要这个协程而不是直接 ws.send_json(frame)】
        单槽邮箱的「一帧在途」语义需要在这里收尾：
        发送完成后检查待发槽位，若有新帧就立刻补发一帧，
        然后清空在途标志，让下一轮的 _broadcast 继续投递。

        这样无论事件循环堵多久，队列里最多只有 1 帧在途 + 1 帧待发，
        不会出现「80 帧排队后集中爆发」。
        """
        try:
            await ws.send_json(frame)
        finally:
            # 无论成功失败都要清在途标志，否则这个订阅者会被永久卡住
            # （永远处于「有帧在途」状态，新帧只会覆盖待发槽而发不出去）
            self._pending_push.pop(ws, None)

    def _on_push_done(self, ws, fut) -> None:
        """
        一次推送完成后的回调（运行在事件循环线程）。

        检查 Future 是否有异常；有则把订阅者加入待清理集合。
        **不直接操作 self._subscribers** —— 那是采集线程在遍历的集合，
        在别的线程里改它会触发 RuntimeError: Set changed size during iteration。
        """
        if fut.cancelled():
            return
        exc = fut.exception()
        if exc is None:
            return
        # 标记为待清理，由采集线程在下一轮 _broadcast 时统一移除
        self._dead_subscribers.add(ws)
        logger.debug("推送失败，标记该订阅者待清理：%s", exc)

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
            return {
                "ok": False, "text": text, "action": "unknown",
                "reply": "没听懂。可说：启动机器人 / 停止机器人 / "
                         "夹爪闭合 / 夹爪张开 / 查看状态",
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
        else:  # gripper_open
            r = self.set_gripper(False)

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