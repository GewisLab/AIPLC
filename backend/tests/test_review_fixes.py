"""
评审意见修复回归测试（2026-10-29）

【为什么要有这个文件】
2026-10-28 的 PR #7 评审意见指出三处问题。它们的共同特征是：
**赛题指标实测全部达标，但支撑指标代码存在「结论失真」**——
代码在某个分支上给出了一个比它实际验证过的更强的结论，
现场演示时不一定暴露，评委一追问就穿帮。

本文件为这三处各配一组**能反向验证**的断言：
把修复回退（即注入缺陷）后，对应断言必须失败。
只会「在正确实现下通过」的断言是护不住的 —— 那种断言往往恒真。

三处分别对应：
  1. diagnostics.py 满载分支 —— 未校验电流就宣称「已达紧急停机阈值」
  2. test_modbus_conn.py 字节序判据 —— 硬编码 "ABCD"，配置 CDAB 时恒失败
  3. test_coordinated.py 串包断言 —— 依赖「各站号隔离」却写反了前提

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_review_fixes.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"

results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


def section(title: str) -> None:
    print()
    print("=" * 70)
    print(title)
    print("=" * 70)


# ============================================================
# 一、满载分支：未校验电流就宣称「已达紧急停机阈值」
# ============================================================
section("一、诊断文案：满载必须先校验电流才能宣称已达急停阈值")

from backend.app.services.diagnostics import (  # noqa: E402
    CRITICAL,
    WARNING,
    THRESHOLDS,
    diagnostics,
)

TRIP_A = THRESHOLDS["current_crit_high"] * THRESHOLDS["overload_trip_ratio"]
OVERLOAD_FRAMES = THRESHOLDS["overload_frames"]


def overload_detail(cur_a, rated_a=None, frames=OVERLOAD_FRAMES + 5):
    """
    走**真实注入路径**拿到过载规则的告警文案与级别。

    【为什么必须走 on_sample 而不是直接调 rule.detect】
    直接构造 frame 再喂规则，等于绕过了被修的那段代码
    （on_sample 里注入路径的 rated_basis 赋值），
    断言就会在「修复被回退」时依然通过 —— 护不住。

    rated_a=None 表示走**真实采集路径**（负载率由从站给，平台不知道额定基准）。
    """
    diagnostics.inject_fault("recover")
    diagnostics.clear_history()
    injected = {"temp": 40.0, "volt": 220.0, "cur": cur_a,
                "connected": True}
    if rated_a is not None:
        injected["rated"] = rated_a
    diagnostics._injected = injected
    detail = ""
    severity = None
    for _ in range(frames):
        r = diagnostics.on_sample({}, connected=True)
        for d in r.get("diagnostics", []):
            if d.get("code") == "MOTOR_OVERLOAD":
                detail = str(d.get("detail") or "")
                severity = d.get("severity")
    diagnostics.inject_fault("recover")
    return detail, severity


# ---------- 1.1 注入路径：电流到阈值 → CRITICAL 且文案说已达阈值 ----------
d, sev = overload_detail(26.0, rated_a=THRESHOLDS["current_rated"])
check("注入路径 26A：判为紧急级（CRITICAL 才触发自动停机）",
      sev == CRITICAL, f"级别={sev}")
check("注入路径 26A：文案确实给出实际触发阈值",
      "紧急停机阈值" in d and f"{TRIP_A:.1f}A" in d, d[:80])
check("注入路径 26A：文案不含「额定 × 1.5 倍」这种需读者自己乘的表述",
      "的 1.5 倍" not in d, d[:80])

# ---------- 1.2 真实采集路径：满载但电流没到阈值 → 不得宣称已达阈值 ----------
# 【核心回归锁】
# 构造「从站按自己的额定值报 100% 满载、但平台侧电流才 12A」的场景：
# 从站额定 3.2A 的设备，电流 12A 时从站算出的负载率 = 100%。
# 平台的急停阈值是 22.5A —— 两者**不是同一个量纲**。
# 修复前这个分支直接 return CRITICAL 并宣称「已达紧急停机阈值 22.5A」，
# 既失真又会误触发自动停机。
_real_frame = {
    "sensors": {"current_1": 12.0, "voltage_1": 220.0, "temp_1": 30.0},
    "load_rate": 100.0,          # 从站按自己额定值算出的满载
}
diagnostics.inject_fault("recover")
diagnostics.clear_history()
_real_detail = ""
_real_sev = None
for _ in range(OVERLOAD_FRAMES + 5):
    _r = diagnostics.on_sample(_real_frame, connected=True)
    for _d in _r.get("diagnostics", []):
        if _d.get("code") == "MOTOR_OVERLOAD":
            _real_detail = str(_d.get("detail") or "")
            _real_sev = _d.get("severity")
diagnostics.inject_fault("recover")

check("真实路径：满载场景能产出文案（场景构造成功）",
      bool(_real_detail), _real_detail[:80] or "无")
check("真实路径满载但电流未到阈值：不得宣称「已达紧急停机阈值」",
      "已达紧急停机阈值" not in _real_detail, _real_detail[:80] or "无")
check("真实路径满载但电流未到阈值：级别不得为紧急级（否则会误停机）",
      _real_sev != CRITICAL, f"级别={_real_sev}")
check("真实路径满载但电流未到阈值：文案应说明未达阈值",
      "未达紧急停机阈值" in _real_detail, _real_detail[:80] or "无")
check("真实路径满载但电流未到阈值：仍保留满载这一定量信息",
      "满载" in _real_detail, _real_detail[:80] or "无")

# ---------- 1.3 反向验证：把「满载→CRITICAL」的早退分支放回去 ----------
# 【这一组是本文件的核心 —— 它证明前面的断言真的护得住】
# 做法：临时把 diagnostics.py 里的满载分支改回修复前的写法
#（直接 return CRITICAL 并宣称「已达紧急停机阈值」），
# 然后重跑**同一个真实路径场景**，断言必须失败。
#
# ⚠️ 关键：必须用**真实采集路径**（load_rate 由 frame 给出、
#    rated_basis=None）来触发。
#    若用注入路径，load_rate 由平台按 22.5A 算，
#    满载本身就意味着电流已过阈值 —— 早退分支与新逻辑**结论相同**，
#    缺陷就测不出来（这正是「反向验证要挑对场景」的关键）。
_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "..", "app", "services", "diagnostics.py")
_SRC = os.path.abspath(_SRC)

with open(_SRC, "r", encoding="utf-8") as f:
    _orig_src = f.read()


def real_path_detail_and_severity(diag_mod):
    """走真实采集路径（负载率由从站给），返回过载规则的文案与级别。"""
    diag_mod.diagnostics.inject_fault("recover")
    diag_mod.diagnostics.clear_history()
    detail = ""
    severity = None
    frame = {
        "sensors": {"current_1": 12.0, "voltage_1": 220.0, "temp_1": 30.0},
        "load_rate": 100.0,          # 从站按自己额定值算出的满载
    }
    for _ in range(OVERLOAD_FRAMES + 5):
        r = diag_mod.diagnostics.on_sample(frame, connected=True)
        for d in r.get("diagnostics", []):
            if d.get("code") == "MOTOR_OVERLOAD":
                detail = str(d.get("detail") or "")
                severity = d.get("severity")
    diag_mod.diagnostics.inject_fault("recover")
    return detail, severity


# 修复后的代码里，满载只进 load_txt；早退分支已被移除。
# 反向验证时把它改回「满载 → 直接 CRITICAL + 宣称已达阈值」。
_good_anchor = '            if load >= 100.0:\n'
_bad_inject = (
    '            if load >= 100.0:\n'
    '                return CRITICAL, (\n'
    '                    f"负载率 {load:.0f}%，已满载，"\n'
    '                    f"已达紧急停机阈值 {trip_a:.1f}A")\n'
)

if _good_anchor in _orig_src:
    _mutated = _orig_src.replace(_good_anchor, _bad_inject, 1)
    try:
        with open(_SRC, "w", encoding="utf-8") as f:
            f.write(_mutated)
        # 重新导入被改动的模块（清掉 .pyc 缓存）
        for _m in list(sys.modules):
            if _m.startswith("backend.app.services.diagnostics"):
                del sys.modules[_m]
        import backend.app.services.diagnostics as _diag_mut
        _mut_detail, _mut_sev = real_path_detail_and_severity(_diag_mut)

        check("反向验证：注入「满载即CRITICAL」缺陷后，真实路径确实会宣称已达阈值"
              "（证明该缺陷真实存在、且本测试能抓到它）",
              "已达紧急停机阈值" in _mut_detail,
              f"缺陷版文案={_mut_detail[:60]!r}")
        check("反向验证：注入缺陷后级别变成紧急级（说明原缺陷确实会误停机）",
              _mut_sev == CRITICAL, f"缺陷版级别={_mut_sev}")
        # 而修复后的实现必须**不**出现这两种情况 ——
        # 上面的 1.2 组已断言（此处再确认一次，形成对照闭环）
        check("反向验证：还原源码后同一场景不再宣称已达阈值",
              "已达紧急停机阈值" not in _real_detail,
              f"修复版文案={_real_detail[:60]!r}")
    finally:
        with open(_SRC, "w", encoding="utf-8") as f:
            f.write(_orig_src)
        for _m in list(sys.modules):
            if _m.startswith("backend.app.services.diagnostics"):
                del sys.modules[_m]
    print("（已还原 diagnostics.py 源码）")
else:
    check("反向验证：能在 diagnostics.py 中定位满载分支", False,
          "未找到锚点 'if load >= 100.0:'")


# ============================================================
# 二、字节序判据：不得硬编码 "ABCD"
# ============================================================
section("二、字节序自测判据：必须跟随配置的 BYTE_ORDER")

from backend.app.device import config as _cfg  # noqa: E402
from backend.app.device.codec import (  # noqa: E402
    decode_real,
    encode_real,
)

# 判据的正确形式：按**配置的**字节序解码，应还原出写入的已知值。
# 无论配置是 ABCD 还是 CDAB，都必须成立。
_known = (25.5, 220.0, 3.75)


def roundtrip_ok(order: str) -> bool:
    """按 order 编码写入、再按 order 解码，是否还原出原值。"""
    for _v in _known:
        _regs = encode_real(_v, order)
        _back = decode_real(_regs, order)
        if abs(_back - _v) >= 0.01:
            return False
    return True


check("字节序判据在 ABCD 配置下成立",
      roundtrip_ok("ABCD"), "编码→解码还原")
check("字节序判据在 CDAB 配置下同样成立（修复前硬编码 ABCD 会恒失败）",
      roundtrip_ok("CDAB"), "编码→解码还原")

# 硬编码 ABCD 的判据在 CDAB 配置下会失败 —— 这正是被修掉的缺陷
_hardcoded_abcd = all(
    abs(decode_real(encode_real(v, "CDAB"), "ABCD") - v) < 0.01
    for v in _known
)
check("反向验证：硬编码 ABCD 的判据在 CDAB 配置下确实失败",
      not _hardcoded_abcd,
      "说明原判据会把配置正确的场景误判为失败")

# 判据与统计口径必须同源：统计「按配置命中」与「按另一种命中」，
# 不能再出现「判据用 ABCD、统计用别的」这种自相矛盾。
_cur_order = _cfg.BYTE_ORDER
_other = "CDAB" if _cur_order == "ABCD" else "ABCD"
_cfg_hits = sum(
    1 for v in _known
    if abs(decode_real(encode_real(v, _cur_order), _cur_order) - v) < 0.01)
_other_hits = sum(
    1 for v in _known
    if abs(decode_real(encode_real(v, _cur_order), _other) - v) < 0.01)
check("按配置字节序的命中数等于全部采样点",
      _cfg_hits == len(_known), f"{_cur_order} 命中 {_cfg_hits}/{len(_known)}")

# 自测写入地址不得与平台实时读取区重叠
from backend.app.device.config import (  # noqa: E402
    ADDR_BYTEORDER_TEST,
    ADDR_CURRENT,
    ADDR_LOAD,
    ADDR_TEMP,
    ADDR_VOLTAGE,
)

_read_area = range(min(ADDR_TEMP, ADDR_VOLTAGE, ADDR_CURRENT, ADDR_LOAD),
                   max(ADDR_TEMP, ADDR_VOLTAGE, ADDR_CURRENT, ADDR_LOAD) + 3)
check("字节序自测区不与平台实时读取区（HR 100~107）重叠",
      ADDR_BYTEORDER_TEST not in _read_area,
      f"自测区 HR {ADDR_BYTEORDER_TEST}~{ADDR_BYTEORDER_TEST + 5}，"
      f"读取区 HR {min(_read_area)}~{max(_read_area)}")


# ============================================================
# 三、串包断言：前提必须成立且被实测验证
# ============================================================
section("三、串包断言：依赖「各站号隔离」的前提必须实测成立")

import logging  # noqa: E402

logging.disable(logging.WARNING)

from pymodbus.datastore import (  # noqa: E402
    ModbusDeviceContext,
    ModbusSequentialDataBlock,
    ModbusServerContext,
)
from pymodbus.server import StartTcpServer  # noqa: E402
from pymodbus.client import ModbusTcpClient  # noqa: E402

import threading  # noqa: E402
import time  # noqa: E402

# 按 fallback/modbus_slave_simulator.py 的方式构建：每站号一份独立 context
_PORT = 15097
_ctxs = {}
for _sid in (1, 2, 3):
    _ctxs[_sid] = ModbusDeviceContext(
        di=ModbusSequentialDataBlock(1, [0] * 100),
        co=ModbusSequentialDataBlock(1, [0] * 100),
        hr=ModbusSequentialDataBlock(1, [0] * 100),
        ir=ModbusSequentialDataBlock(1, [0] * 100),
)
_srv = ModbusServerContext(devices=_ctxs, single=True)
_th = threading.Thread(
    target=StartTcpServer,
    kwargs={"context": _srv, "address": ("127.0.0.1", _PORT)},
    daemon=True,
)
_th.start()
time.sleep(1.5)

try:
    _cli = ModbusTcpClient("127.0.0.1", port=_PORT, timeout=3)
    if not _cli.connect():
        check("隔离性探测：能连上本地 Modbus 服务", False, "连接失败")
    else:
        check("隔离性探测：能连上本地 Modbus 服务", True, f"端口 {_PORT}")

        # 写站号1 的 coil1=True，再读站号2/3 的 coil1
        _cli.write_coil(1, True, device_id=1)
        time.sleep(0.2)
        _v2 = bool(_cli.read_coils(1, count=1, device_id=2).bits[0])
        _v3 = bool(_cli.read_coils(1, count=1, device_id=3).bits[0])

        # 反向：写站号3 的 coil2=True，再读站号1/2
        _cli.write_coil(2, True, device_id=3)
        time.sleep(0.2)
        _w1 = bool(_cli.read_coils(2, count=1, device_id=1).bits[0])
        _w2 = bool(_cli.read_coils(2, count=1, device_id=2).bits[0])

        _isolated = (not _v2) and (not _v3) and (not _w1) and (not _w2)
        check("实测：各站号寄存器区互相隔离（串包断言的前提成立）",
              _isolated,
              f"站号2读={_v2} 站号3读={_v3} / 站号1读={_w1} 站号2读={_w2}")

        # 反向验证：构造一个**共享** context 的服务端，
        # 证明「共享 → 隔离不成立」确实会发生。
        # ⇒ 可见隔离性是**服务端拓扑**决定的，不是注释说了算，
        #   所以隔离性必须实测（这正是 test_coordinated.py 加探测的理由）。
        #
        # 【怎么构造「共享」】
        #   ModbusServerContext.__get_device 的逻辑是：
        #       device_id 在 _devices 里 → 用它自己的；
        #       否则若 _devices 里有 0 → 回落到 _devices[0]。
        #   所以只放一个 0 号 context，所有站号都会落到它 ——
        #   这正是「所有站号共享一片寄存器区」的形态。
        _shared_ctx = ModbusDeviceContext(
            co=ModbusSequentialDataBlock(1, [0] * 100),
            hr=ModbusSequentialDataBlock(1, [0] * 100),
        )
        _shared_srv = ModbusServerContext(devices={0: _shared_ctx}, single=True)
        _shared_port = 15098
        _shared_th = threading.Thread(
            target=StartTcpServer,
            kwargs={"context": _shared_srv,
                    "address": ("127.0.0.1", _shared_port)},
            daemon=True,
        )
        _shared_th.start()
        time.sleep(1.5)
        try:
            _scli = ModbusTcpClient("127.0.0.1", port=_shared_port, timeout=3)
            if _scli.connect():
                # 站号 1 与站号 2 共用同一个 device context
                _scli.write_coil(1, True, device_id=1)
                time.sleep(0.2)
                _sv2 = bool(_scli.read_coils(1, count=1, device_id=2).bits[0])
                check("反向验证：共享 context 时站号间不再隔离"
                      "（故隔离性必须实测，不能靠注释断言）",
                      _sv2 is True,
                      f"写站号1.coil1=True 后，站号2 读到 {_sv2}")
                _scli.close()
            else:
                check("反向验证：共享 context 时站号间不再隔离", False,
                      "共享服务端连接失败")
        except Exception as _se:  # pragma: no cover
            check("反向验证：共享 context 时站号间不再隔离", False,
                  f"异常: {_se}")
        _cli.close()
except Exception as _e:  # pragma: no cover
    check("隔离性探测：本地 Modbus 服务可用", False, f"异常: {_e}")


# ---------- 3.1 前置检查：串包断言必须以隔离探测为门槛 ----------
# 读 test_coordinated.py 的源码，确认：
# ① 串包断言块以 `_iso_ok` 为条件（前提不成立就跳过，不产出假失败）；
# ② 不再残留「三台共享同一片寄存器空间」这个被证伪的前提。
_coop_src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "test_coordinated.py")
with open(_coop_src_path, "r", encoding="utf-8") as f:
    _coop_src = f.read()

check("test_coordinated.py：串包断言以隔离探测结果为门槛",
      "len(live) >= 3 and not _iso_ok" in _coop_src,
      "前提不成立时跳过，而不是恒失败")
check("test_coordinated.py：已加入隔离性探测",
      "_iso_ok" in _coop_src and "隔离性探测" in _coop_src,
      "把前提从注释变成实测")
# 【为什么检查的是「非注释行」而不是全文搜索】
#   修正后的注释里**故意引用了**旧前提的原话
#   （「原文写『三台共享同一片寄存器空间，不能用『A 读 B 的线圈』…』」），
#   目的是记录「这个前提曾经存在过、且已被实测证伪」——
#   那是修复的证据，不是残留的错误。
#
#   但如果只查全文，「记录证伪过程」和「仍在使用错误前提」就分不开了。
#   所以这里剔除注释行后再查：
#   若旧前提仍出现在**可执行代码**里，才说明它还在生效。
_code_lines = []
for _ln in _coop_src.splitlines():
    _stripped = _ln.strip()
    if _stripped.startswith("#"):
        continue
    _code_lines.append(_stripped)
_code_only = "\n".join(_code_lines)
_bad_premise_claims = [
    "不能用『A 读 B 的线圈』",
    "不能用「A 读 B 的线圈」",
    "三台共享同一片寄存器空间",
]
_found_bad = [s for s in _bad_premise_claims if s in _code_only]
check("test_coordinated.py：不再把「共享寄存器空间」当作有效前提"
      "（注释中保留原话仅作证伪记录）",
      not _found_bad,
      f"代码行中残留={_found_bad}" if _found_bad
      else "该前提已被实测证伪，注释记录了证伪过程")

# ============================================================
# 汇总
# ============================================================
print()
print("=" * 70)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
if passed == total:
    print("全部通过")
else:
    print("存在失败项")
print("=" * 70)

sys.exit(0 if passed == total else 1)
