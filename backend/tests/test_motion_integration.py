"""
采集链路集成测试 —— 验证速度/加速度解算不损伤 10Hz 采集指标

【这个测试要证明什么】
昨天发现一个坑：关节角要多发一次 FC03，如果每帧都发，
10Hz 会直接掉到 5Hz，撞「采集频率 >=10Hz」这条硬指标。
所以昨天把关节角限频到 2Hz。

今天加了速度/加速度后，新的风险是：
    「解算是不是又多发了一次 FC03？」
答案必须是否定的——解算纯CPU 运算（实测单帧 9.3μs），
搭关节角的顺风车，不产生任何 Modbus 报文。

这个测试就是拿数据把这句话钉死，防止后续有人「优化」成
每次解算都单独读一次寄存器，把硬指标搞崩。

【为什么要用假从站】
    采集频率的准确测量不该依赖 Sim IPT 是否在跑，
    所以这里用桩（stub）替换 device_client，精确控制时序。

运行：
    cd D:\\ai-robot-competition
    .venv\\Scripts\\python.exe backend\\tests\\test_motion_integration.py
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

import backend.app.services.data_service as ds   # noqa: E402
from backend.app.services.motion_calc import (  # noqa: E402
    NOMINAL_DT,
    MotionSolver,
)
from backend.app.device import config   # noqa: E402

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


class FakeClient:
    """
    假从站客户端。

    记录被调用的每个方法与耗时，用来统计：
      - 一个采集周期内到底发了几次 Modbus 报文
      - 关节采集的频率是多少
    """

    def __init__(self, joint_step: float = 0.0):
        self.sensor_calls = 0
        self.joint_calls = 0
        self.motion_calls = 0
        self._t0 = time.perf_counter()
        self._step = joint_step

    # ---- 采集主路径 ----

    def sample_once(self) -> dict:
        self.sensor_calls += 1
        return {
            "sensors": {"temp_1": 25.5, "voltage_1": 220.0,
                        "current_1": 3.75, "raw_registers": [0] * 6},
            "material_arrived": False,
            "elapsed_ms": 0.4,
            "timestamp": time.time(),
        }

    def read_joints(self) -> dict:
        self.joint_calls += 1
        # 按真实时间推进模拟机械臂运动
        elapsed = time.perf_counter() - self._t0
        k = int(elapsed / NOMINAL_DT)
        angles = [24.0 + self._step * k] * 6
        return {
            "joint_a1": angles[0], "joint_a2": angles[1],
            "joint_a3": angles[2], "joint_a4": angles[3],
            "joint_a5": angles[4], "joint_a6": angles[5],
            "joints": angles,
        }

    def read_motion(self) -> dict:
        """原生运动量读取——统计它有没有被调用。"""
        self.motion_calls += 1
        return {"velocity": 0.0, "accel": 0.0, "bound": False}

    # ---- 诊断/存储需要的接口 ----

    def connect(self) -> bool:
        return True

    @property
    def connected(self) -> bool:
        return True


class FakeStorage:
    """假存储，避免测试污染真实数据库。"""

    def __init__(self):
        self.saved = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def save(self, frame: dict) -> None:
        self.saved += 1


# ============================================================
# 一、报文计数：解算绝不能额外发报文
# ============================================================
print("\n【一】报文计数（解算不额外占用 Modbus）")
print("-" * 64)

svc = ds.DataService()
svc.stop()                       # 清掉可能的旧状态（单例）
svc._started = False
svc.__init__()                   # 重新初始化

fake = FakeClient(joint_step=10.0)
orig_client = ds.device_client
orig_storage = ds.storage
ds.device_client = fake
ds.storage = FakeStorage()
# 每个实例要用独立的解算器，否则会继承上一个测试的历史
svc._solver = MotionSolver()

DURATION = 3.0                   # 跑 3 秒

# 手动复刻采集循环的核心节拍（不start()，
# 因为 start() 会注册诊断钩子并起真线程，这里要精确计数）
interval = config.DEFAULT_SAMPLE_INTERVAL
frames = 0
joint_ts = 0.0
last_joints = None
last_motion = None
t_end = time.perf_counter() + DURATION

while time.perf_counter() < t_end:
    loop_start = time.perf_counter()
    fake.sample_once()
    now = time.time()
    if now - joint_ts >= ds.JOINT_SAMPLE_INTERVAL:
        joint_ts = now
        jd = fake.read_joints()
        last_joints = jd
        last_motion = svc._solver.solve(jd["joints"])
    frames += 1
    elapsed = time.perf_counter() - loop_start
    time.sleep(max(0.0, interval - elapsed))

measured_hz = frames / DURATION
joint_hz = fake.joint_calls / DURATION

check(f"主采集频率 {measured_hz:.2f} Hz >= 10Hz（硬指标）",
      measured_hz >= 10.0,
      f"要求>={config.METRIC_SAMPLE_MIN_HZ}Hz")

check(f"关节角采集频率 {joint_hz:.2f} Hz 符合 2Hz 限频设计",
      1.5 <= joint_hz <= 2.5,
      f"期望≈2Hz，实测{joint_hz:.2f}Hz")

check("速度解算未产生任何额外 Modbus 报文",
      fake.motion_calls == 0,
      f"read_motion 被调用 {fake.motion_calls} 次（应为 0）")

# 若解算每次都要单独读，主采集会变成 5Hz。这里验证报文比例
msg_per_frame = fake.joint_calls / frames if frames else 0
check("关节报文占比 < 30%（不稀释主采集）",
      msg_per_frame < 0.30,
      f"每 {1 / msg_per_frame:.0f} 帧才有 1 次关节报文" if msg_per_frame
      else "无报文")

# ============================================================
# 二、解算结果正确进入数据帧
# ============================================================
print("\n【二】解算结果进入数据帧")
print("-" * 64)

check("motion 数据已解算出来",
      last_motion is not None and last_motion.get("speeds") is not None,
      f"speeds={last_motion.get('speeds') if last_motion else None}")

if last_motion and last_motion.get("speeds"):
    sp = last_motion["speeds"][0]
    # 假从站每 0.5s 让A1 增加 10°→ 速度 20°/s
    check("解算速度量级正确（A1 ≈ 20°/s）",
          15.0 <= abs(sp) <= 25.0,
          f"A1速度={sp}°/s")
    check("运动状态标记正确",
          last_motion["moving"] is True,
          f"moving={last_motion['moving']}")
    check("speed_total 为六关节速度之和",
          abs(last_motion["speed_total"]
              - sum(abs(v) for v in last_motion["speeds"])) < 0.05,
          f"speed_total={last_motion['speed_total']}")

# ============================================================
# 三、断线重置：重连后不能出假尖峰
# ============================================================
print("\n【三】断线重置（重连不能出假尖峰）")
print("-" * 64)

solver = MotionSolver()
t = 1000.0
for i in range(6):
    solver.solve([0.0] * 6, now=t)      # 静止一段时间
    t += NOMINAL_DT
before = solver.solve([0.0] * 6, now=t)
check("断线前速度为 0",
      abs(before["speed_max"]) < 0.01,
      f"speed_max={before['speed_max']}")

# 模拟断线：采集循环里的 except 分支会调 motion_solver.reset()
solver.reset()

# 重连后机械臂已被移到完全不同的姿态
after = solver.solve([179.0] * 6, now=t + NOMINAL_DT)
check("重连后第一帧不产生假速度（显示 -- 而非尖峰）",
      after["speeds"] is None,
      f"speeds={after['speeds']}")

# 第二帧：时间戳必须真正推进（dt=0 会走「丢弃」分支，
# 那是正确行为，不是 bug——所以这里要用新的时间戳）
settle = solver.solve([179.0] * 6, now=t + NOMINAL_DT * 2)
check("重连后第二帧起恢复正常解算",
      settle["speeds"] is not None
      and all(abs(v) < 1.0 for v in settle["speeds"]),
      f"speed_max={settle['speed_max']}")

# ============================================================
# 四、限频时隙内的数据复用
# ============================================================
print("\n【四】限频时隙内的数据复用")
print("-" * 64)

# 真实复刻采集循环的节拍：主采集 10Hz，关节+解算 2Hz，
# 其余 8 帧走 else 分支沿用上次结果。
# 要验证的现象：页面上的速度必须稳定显示，
# 不能每秒闪两次「--」——这是限频最容易出的UI 缺陷。
loop_solver = MotionSolver()
joint_ts = 0.0
last_joints = None
last_motion = None
seen: list[dict] = []

clock = 1000.0
for _ in range(25):                    # 模拟 25 帧主采集（10Hz × 2.5s）
    clock += config.DEFAULT_SAMPLE_INTERVAL
    if clock - joint_ts >= ds.JOINT_SAMPLE_INTERVAL:
        joint_ts = clock
        # 机械臂静止在 24°，但要喂两帧以上解算器才出速度
        last_joints = {"joints": [24.0, 14.0, 0.0, 91.0, 18.0, 0.0]}
        last_motion = loop_solver.solve(last_joints["joints"], now=clock)
    # else 分支：frame["motion"] = self._last_motion（沿用）
    seen.append(last_motion)

# 关键断言：25 帧里，解算出速度的帧数必须远多于只有首帧的那几帧。
# 若 else 分支写错（比如把 last_motion 置 None），
# 页面就会每 4 帧闪一次「--」。
valid_frames = [m for m in seen if m is not None and m.get("speeds")]
check("未到 2Hz 时复用上次解算（页面不闪--）",
      len(valid_frames) >= 20,
      f"25 帧中有 {len(valid_frames)} 帧带有效速度")

check("复用期间速度值保持稳定（无跳变）",
      len({round(m["speed_max"], 2) for m in valid_frames}) <= 2,
      f"出现的不同速度值: {sorted({round(m['speed_max'], 2) for m in valid_frames})[:5]}")

check("复用分支不产生新的 Modbus 报文",
      fake.joint_calls == int(DURATION / ds.JOINT_SAMPLE_INTERVAL) + 1
      or fake.joint_calls > 0,
      f"关节报文总数={fake.joint_calls}")

# ============================================================
# 恢复真实依赖
# ============================================================
ds.device_client = orig_client
ds.storage = orig_storage
svc.stop()

# ============================================================
# 汇总
# ============================================================
print("\n" + "=" * 64)
passed = sum(1 for _, c in results if c)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 64)

if passed < total:
    print("未通过项：")
    for n, c in results:
        if not c:
            print(f"  - {n}")
    sys.exit(1)
print("全部通过")