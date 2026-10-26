"""
第四步 · 测试补强清单第 1 项：命令通道 6 步握手（含超时路径）

官方 2.2.3 核心链路 —— 6 步握手协议：
    1. 下发命令码
    2. 下发命令附加值
    3. 等待参数落稳（0.5s）
    4. 拉高执行标志，触发执行
    5. 轮询反馈寄存器，必须与命令码一致
    6. 撤销执行标志，复位通道

【为什么要离线测】
`scripts/verify_command_loop.py` 需要真实从站在线才能跑，
所以 CI / 答辩前单机自测时这条链路是**零覆盖**的。
而它恰恰是官方明文要求的核心链路。

本文件用**桩客户端**把 6 步的每一条失败路径都走一遍：
    - 反馈无响应（超时）
    - 反馈码与命令码不一致
    - 写入时抛异常
    - 正常成功路径
全部离线、不依赖设备、不依赖网络。

运行：python backend/tests/test_command_channel.py
"""

import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.app.integration import contract
from backend.app.integration.command_channel import (
    CommandResult,
    describe_protocol,
    send_command,
)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 68)
print("第四步 · 命令通道 6 步握手（离线，桩客户端）")
print("=" * 68)


# ============================================================
# 桩客户端
# ============================================================

class StubClient:
    """
    模拟 ModbusDeviceClient 的命令通道相关接口。

    可配置的失败模式：
        feedback       反馈寄存器的值；None = 始终无响应
        fail_on_write  写入时抛出的异常（模拟设备掉线）
        write_log      记录所有写入，供断言核对
    """

    def __init__(self, feedback=None, fail_on_write=None):
        self.feedback = feedback
        self.fail_on_write = fail_on_write
        self.write_log: list[tuple] = []
        self.read_count = 0

    def write_register_named(self, name, value):
        if self.fail_on_write is not None:
            raise self.fail_on_write
        self.write_log.append(("register", name, value))

    def write_coil_named(self, name, value):
        if self.fail_on_write is not None:
            raise self.fail_on_write
        self.write_log.append(("coil", name, value))

    def read_register_named(self, name):
        self.read_count += 1
        return self.feedback


# ============================================================
print("\n--- 一、协议描述（答辩取证）---")

proto = describe_protocol()
check("describe_protocol() 返回可用信息",
      isinstance(proto, dict) and len(proto) > 0,
      f"键：{sorted(proto) if isinstance(proto, dict) else proto}")
check("协议描述里含 6 步（与 contract.command_protocol() 一致）",
      "6" in str(proto.get("steps", "")) or
      len(proto.get("steps", [])) == 6 if isinstance(proto, dict) else False,
      f"steps={proto.get('steps') if isinstance(proto, dict) else '?'}")

# ============================================================
print("\n--- 二、正常成功路径（6 步全过）---")

CODE = 4001
stub = StubClient(feedback=CODE)
res = send_command(stub, CODE, payload=0, timeout=3.0)
# 注：这里原本还有个 `elapsed = (time.perf_counter() - t0) * 1000`，
# 但从没被用过 —— 耗时断言用的是 send_command 自己统计的 res.elapsed_ms，
# 那是**从下发到确认**的通道耗时，比外部 wall time 更贴近要验证的东西。
# 留着那个变量只会让人误以为有两个耗时指标。

check("成功时 ok=True", res.ok is True, f"error={res.error}")
check("成功时无 error", not res.error, repr(res.error))
check("成功时反馈码等于命令码", res.feedback == CODE, f"{res.feedback}")
check("成功时 steps 记录了 6 步",
      len(res.steps) == 6, f"{len(res.steps)} 步")
check("6 步的 ok 全为 True", all(s["ok"] for s in res.steps),
      "; ".join(f"步骤{s['step']}:{s['ok']}" for s in res.steps))
check("步骤编号是 1..6",
      [s["step"] for s in res.steps] == [1, 2, 3, 4, 5, 6],
      str([s["step"] for s in res.steps]))
check("执行标志先置 True 后置 False（触发再复位）",
      [w for w in stub.write_log if w[0] == "coil"] ==
      [("coil", contract.CMD_SIGNAL_EXECUTING, True),
       ("coil", contract.CMD_SIGNAL_EXECUTING, False)],
      str([w for w in stub.write_log if w[0] == "coil"]))
check("命令码与附加值都写到了正确的寄存器",
      ("register", contract.CMD_SIGNAL_CODE, CODE) in stub.write_log
      and ("register", contract.CMD_SIGNAL_PAYLOAD, 0) in stub.write_log,
      str(stub.write_log))
check("成功路径耗时记录在合理范围（含 0.5s 落稳等待）",
      500 <= res.elapsed_ms <= 3000,
      f"{res.elapsed_ms:.0f}ms")

# ============================================================
print("\n--- 三、超时路径（反馈始终无响应）---")

stub_to = StubClient(feedback=None)
t0 = time.perf_counter()
res_to = send_command(stub_to, CODE, timeout=1.2)
wall = (time.perf_counter() - t0) * 1000

check("无响应时 ok=False", res_to.ok is False, f"error={res_to.error}")
check("无响应时 error 明确指出「反馈寄存器无响应」",
      "无响应" in (res_to.error or ""), repr(res_to.error))
check("无响应时在超时附近退出（timeout + 0.5s 落稳 + 余量）",
      # 注意两点：
      #  1. 单位：timeout 参数是**秒**，wall 是**毫秒**
      #  2. 总耗时 = 步骤 3 的 0.5s 落稳 + 步骤 5 的 timeout 轮询
      wall < (1.2 + 0.5 + 0.6) * 1000,
      f"实际耗时 {wall:.0f}ms（timeout=1200ms + 落稳 500ms + 余量）")
check("无响应时步骤 5 记为失败",
      any(s["step"] == 5 and not s["ok"] for s in res_to.steps),
      "; ".join(f"{s['step']}:{s['ok']}" for s in res_to.steps))
check("无响应时**没有**执行第 6 步（不复位执行标志）",
      not any(s["step"] == 6 for s in res_to.steps),
      "步骤列表：" + str([s["step"] for s in res_to.steps]))
check("无响应时执行标志保持为 True（通道未复位，如实反映现场状态）",
      ("coil", contract.CMD_SIGNAL_EXECUTING, True) in stub_to.write_log
      and ("coil", contract.CMD_SIGNAL_EXECUTING, False) not in stub_to.write_log,
      str([w for w in stub_to.write_log if w[0] == "coil"]))
check("无响应时轮询确实发生了（不是一次就放弃）",
      stub_to.read_count >= 2, f"读了 {stub_to.read_count} 次")
check("无响应时返回的是 CommandResult 而不是抛异常",
      isinstance(res_to, CommandResult))

# ============================================================
print("\n--- 四、反馈码不一致 ---")

stub_mismatch = StubClient(feedback=9999)
res_mm = send_command(stub_mismatch, CODE, timeout=1.0)

check("反馈不一致时 ok=False", res_mm.ok is False, f"error={res_mm.error}")
check("反馈不一致时 error 指出反馈值与命令码的差异",
      "9999" in (res_mm.error or "") and str(CODE) in (res_mm.error or ""),
      repr(res_mm.error))
check("反馈不一致时 feedback 字段如实返回实际读到的值",
      res_mm.feedback == 9999, f"{res_mm.feedback}")
check("反馈不一致时也不执行第 6 步",
      not any(s["step"] == 6 for s in res_mm.steps),
      str([s["step"] for s in res_mm.steps]))

# ============================================================
print("\n--- 五、写入时抛异常（设备掉线）---")

stub_err = StubClient(feedback=CODE, fail_on_write=ConnectionError("设备掉线"))
res_err = send_command(stub_err, CODE, timeout=1.0)

check("写入异常时 ok=False", res_err.ok is False, f"error={res_err.error}")
check("写入异常时 error 包含异常类型与信息",
      "ConnectionError" in (res_err.error or "")
      and "设备掉线" in (res_err.error or ""), repr(res_err.error))
check("写入异常时**不向上抛**（统一转成失败结果）",
      isinstance(res_err, CommandResult), "已转成失败结果")
# 异常发生在**第 1 步写入时** → 步骤列表为空是正确的
#（没有任何一步成功完成，不该有「半截步骤」记录）
check("首步就失败时 steps 为空（没有成功完成的步骤可记录）",
      len(res_err.steps) == 0,
      f"{len(res_err.steps)} 步 —— 首步即抛异常，无已完成步骤")


# 补一个「中途失败」场景：前几步成功、后面才抛
class FailAfterClient(StubClient):
    """前 fail_after 次写入成功，之后抛异常。"""

    def __init__(self, code, fail_after):
        super().__init__(feedback=code)
        self._fail_after = fail_after
        self._n = 0

    def write_register_named(self, name, value):
        self._n += 1
        if self._n > self._fail_after:
            raise ConnectionError("中途掉线")
        super().write_register_named(name, value)

    def write_coil_named(self, name, value):
        self._n += 1
        if self._n > self._fail_after:
            raise ConnectionError("中途掉线")
        super().write_coil_named(name, value)


stub_mid = FailAfterClient(CODE, fail_after=1)
res_mid = send_command(stub_mid, CODE, timeout=1.0)
check("中途失败时 ok=False", res_mid.ok is False, f"error={res_mid.error}")
check("中途失败时**已完成的步骤被保留**（现场能复盘卡在哪一步）",
      len(res_mid.steps) >= 1 and res_mid.steps[0]["ok"] is True,
      f"已完成 {len(res_mid.steps)} 步："
      + str([(s["step"], s["action"], s["ok"]) for s in res_mid.steps]))

# ============================================================
print("\n--- 六、client 为 None ---")

res_none = send_command(None, CODE, timeout=1.0)
check("client=None 时 ok=False", res_none.ok is False)
check("client=None 时 error 说清原因",
      "客户端" in (res_none.error or ""), repr(res_none.error))

# ============================================================
print("\n--- 七、反馈在轮询中途才出现 ---")


class LateFeedbackClient(StubClient):
    """前 N 次读返回 None，之后返回命令码（模拟设备响应慢）。"""

    def __init__(self, code, delay_reads):
        super().__init__(feedback=None)
        self._code = code
        self._delay = delay_reads

    def read_register_named(self, name):
        self.read_count += 1
        if self.read_count > self._delay:
            return self._code
        return None


stub_late = LateFeedbackClient(CODE, 3)
res_late = send_command(stub_late, CODE, timeout=5.0)
check("反馈延迟出现时最终仍能成功",
      res_late.ok is True, f"error={res_late.error} 读了 {stub_late.read_count} 次")
check("反馈延迟出现时 6 步全过", len(res_late.steps) == 6,
      f"{len(res_late.steps)} 步")

# ============================================================
print("\n" + "=" * 68)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 68)
sys.exit(0 if passed == total else 1)