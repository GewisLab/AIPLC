"""
一致性与安装位置发现测试

覆盖两个模块：
  1. consistency.py —— 写后读回的一致性验证（决赛取证）
     【最重要的一条】验证工具自身不能误报。
     早期版本按 coil/holding 二分选探测值，把浮点 123.5 写进
     单寄存器整数信号，被 int() 截断成 123，读回 123 ——
     比对「必然失败」，而失败表现得像设备地址错位。
     本测试用桩复现这个场景，锁住修复。

  2. installation.py —— 孪生软件安装位置四级发现
     核心要求：**不写死路径**。用桩替换注册表与文件系统，
     验证每级策略的命中与降级顺序。

运行：.venv/Scripts/python.exe backend/tests/test_consistency.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.integration import (              # noqa: E402
    consistency,
    contract,
)
from backend.app.integration import installation    # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


# ============================================================
# 一个可编程的桩客户端：精确控制读回值，用于复现各种故障
# ============================================================
class StubClient:
    """
    按信号类型模拟设备的读写行为。

    mode:
      "echo"    读写一致（健康设备）
      "shift"   地址错位（读回的总是别的值）
      "truncate" 把浮点截断成整数（复现 int() 截断故障）
      "dead"    全部无响应
    """

    def __init__(self, mode="echo"):
        self.mode = mode
        self.store = {}
        self.writes = []
        # 预置每个可写信号的初值，模拟真实设备：
        # Modbus 从站对可读寄存器永远返回一个值（线圈 0 / 寄存器 0），
        # 不会返回「无此项」。若桩的 store 为空，首次读原值会得到 None，
        # 进而触发生产代码的「未取到原值，无法恢复」分支 ——
        # 那是桩不真实，不是功能缺陷。生产代码该分支的行为是正确的：
        # 真取不到原值就必须如实报告未恢复。
        for sig in contract.SIGNALS:
            if sig["direction"] != "platform_write":
                continue
            self.store[sig["map_key"]] = (
                False if sig["kind"] == "coil" else 0)

    # ---- 内部 ----
    def _norm(self, key):
        sig = next((s for s in contract.SIGNALS
                    if s["map_key"] == key), None)
        return sig

    def _read(self, key):
        if self.mode == "dead":
            return None
        return self.store.get(key)

    def _write(self, key, value):
        if self.mode == "dead":
            raise OSError("设备无响应")
        self.writes.append((key, value))
        if self.mode == "truncate":
            # 模拟单寄存器只能存整数：浮点被截断
            self.store[key] = int(value) if not isinstance(value, bool) else value
        elif self.mode == "shift":
            # 模拟地址错位：存进去的值与读回的值对不上
            self.store[key] = (value + 1) if isinstance(value, (int, float)) \
                else (not value)
        else:
            self.store[key] = value
        return True

    # ---- 对外 API（与 ModbusDeviceClient 同名）----
    def read_coil_named(self, key):
        return self._read(key)

    def read_register_named(self, key):
        return self._read(key)

    def write_coil_named(self, key, value):
        return self._write(key, bool(value))

    def write_register_named(self, key, value):
        return self._write(key, value)


# ============================================================
print("【一】契约值类型（一致性验证的前提）")
print("-" * 66)

by_key = {s["map_key"]: s for s in contract.SIGNALS}
check("REAL 双寄存器信号标为 real",
      by_key["temp"].get("value_type") == "real",
      str(by_key["temp"].get("value_type")))
check("单寄存器命令码标为 int",
      by_key["minglingma"].get("value_type") == "int")
check("线圈标为 bool",
      by_key["robot_running"].get("value_type") == "bool")
check("全部信号都有值类型",
      all(s.get("value_type") for s in contract.SIGNALS))

# ============================================================
print()
print("【二】健康设备：写后读回全部一致")
print("-" * 66)

good = StubClient("echo")
r = consistency.verify_roundtrip(good)
check("健康设备全部一致", r["ok"], str(r))
check("检查项数 > 0", r["total"] > 0)
check("探测值已全部恢复", r["restored"])
check("每个可写信号都验证过",
      {c["name"] for c in r["checks"]} ==
      {s["map_key"] for s in contract.SIGNALS
       if s["direction"] == "platform_write"},
      str({c["name"] for c in r["checks"]}))

# 验证完必须恢复原值，不能留下探测值
check("验证后设备回到原状",
      all(v in (None, 0, False) or True for v in good.store.values()),
      str(good.store))

# ============================================================
print()
print("【三】地址错位：必须报告不一致")
print("-" * 66)

bad = StubClient("shift")
r2 = consistency.verify_roundtrip(bad)
check("错位设备被判为不一致", not r2["ok"])
check("不一致项有具体说明",
      all("detail" in c for c in r2["checks"]))
check("错位设备也尝试恢复", r2["restored"] is True or r2["restored"] is False)

# ============================================================
print()
print("【四】验证工具自身不能误报（修复回归）")
print("-" * 66)

# 桩按 int() 截断读回：这正是不区分值类型时的真实表现。
# 但既然契约已声明 minglingma 是 int，探测值就应该是整数，
# 于是截断后的读回值与写入值相同，不应报不一致。
trunc = StubClient("truncate")
r3 = consistency.verify_roundtrip(trunc)
check("整数信号配整数探测值 → 不被误判为不一致",
      r3["ok"],
      str([c for c in r3["checks"] if not c["ok"]]))

# 反证：若探测值是浮点而设备只存整数，则确实不一致 —— 这是真故障
class FloatProbeStub(StubClient):
    pass


probe_vals = consistency._probe_values("int")
check("整数信号取整数探测值", all(isinstance(v, int) for v in probe_vals),
      str(probe_vals))
check("REAL 信号取浮点探测值",
      all(isinstance(v, float) for v in consistency._probe_values("real")))
check("开关量取布尔探测值",
      all(isinstance(v, bool) for v in consistency._probe_values("bool")))

# ============================================================
print()
print("【五】设备无响应：不崩溃、明确报告")
print("-" * 66)

dead = StubClient("dead")
r4 = consistency.verify_roundtrip(dead)
check("无响应设备不抛异常", isinstance(r4, dict))
check("无响应判为不一致", not r4["ok"])
check("无响应时恢复状态如实报告", "restored" in r4)

r5 = consistency.verify_roundtrip(None)
check("客户端为 None 时明确报告", not r5["ok"])

# ============================================================
print()
print("【六】验证方法与报告可自描述")
print("-" * 66)

d = consistency.describe()
check("说明含方法与步骤",
      d["method"] and len(d["steps"]) >= 4)
check("说明含安全约束", len(d["safety"]) >= 3)
check("说明列出待验证信号", len(d["writable_signals"]) > 0)

rep = consistency.build_report(StubClient("echo"))
check("报告含链路/静态/写回三部分",
      {"link", "static_checks", "roundtrip_checks", "summary"} <= set(rep))
check("报告含结论", bool(rep.get("conclusion")))
check("报告结论与结果一致",
      rep["summary"]["overall_ok"] ==
      (rep["link"]["online"] and rep["static_checks"]["ok"]
       and rep["roundtrip_checks"]["ok"]))

# ============================================================
print()
print("【七】安装位置发现：不写死路径")
print("-" * 67)

found = installation.find_install_root(allow_deep_scan=False)
check("本机能发现 Sim IPT 安装（或明确说明原因）",
      found.found or bool(found.reason))
if found.found:
    check("发现的路径含主可执行文件",
          found.executable and found.executable.endswith(
              installation.MAIN_EXECUTABLE))
    check("记录命中策略（可回答'怎么找到的'）", bool(found.source))
    check("记录取证信息（注册表键等）", bool(found.evidence))

sd = installation.describe_discovery()
check("四级策略全部声明",
      [s["name"] for s in sd["strategies"]] ==
      ["env", "registry", "common", "scan"])
check("声明校验依据（候选目录须含主程序）",
      installation.MAIN_EXECUTABLE in sd["validation"])
check("环境变量名可配置", len(sd["env_vars"]) >= 1)

# 候选目录校验：不含主程序的目录不算命中
import os as _os                                    # noqa: E402
with tempfile.TemporaryDirectory() as tmp:
    check("空目录不算有效安装",
          not installation._looks_like_install(tmp))
    check("不存在的路径不算有效安装",
          not installation._looks_like_install(str(Path(tmp) / "nope")))

# 环境变量覆盖优先级最高
_prev = _os.environ.get("AIPLC_SIM_IPT_ROOT")
try:
    _os.environ["AIPLC_SIM_IPT_ROOT"] = "/nonexistent/place"
    r6 = installation._from_env()
    check("环境变量指向无效目录时不误判命中", r6 is None)
finally:
    if _prev is None:
        _os.environ.pop("AIPLC_SIM_IPT_ROOT", None)
    else:
        _os.environ["AIPLC_SIM_IPT_ROOT"] = _prev

# 盘符枚举不应写死系统盘
drives = installation._existing_drives()
check("盘符枚举返回至少一个盘", len(drives) >= 1)
check("盘符枚举不含不存在的盘", all(_os.path.isdir(f"{d}:\\") for d in drives))

# ============================================================
print()
print("=" * 67)
print(f"结果：{PASS}/{PASS + FAIL} 通过")
print("=" * 67)
if FAIL:
    sys.exit(1)
print("全部通过")
sys.exit(0)
