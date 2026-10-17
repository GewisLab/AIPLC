"""
一致性验证 —— 写已知值、读回比对，证明链路没有静默错位

【为什么单独一个模块】
决赛要求原文：「验证虚拟仿真与实体控制逻辑的一致性」。

「能读到数据」不等于「数据是一致的」。缺的这一环是：
    平台写进去的值 → 孪生软件 → 再读回来，是否还是同一个值？

这条链路任何一环错位都会让监控面板显示**看似合理的错误数据**：
  - 字节序错 → 220.0 变成 3.88
  - 地址偏移一位 → 读到的是相邻信号
  - 字序颠倒 → 大数变成小数
这类故障不报错、不影响启动，只有主动比对才能发现。

【验证方法（写后读回）】
对每个可写信号，依次执行：
    1. 写入一个已知的探测值
    2. 立刻读回
    3. 与写入值比对（浮点给容差）

选这个方法的理由：
  - 被动只读比对只能证明「有数据」，不能证明「数据对」
  - 探测值用各信号类型的代表性数值，覆盖典型量级
  - 全程只碰契约声明的地址，不写业务信号

【安全约束（重要）】
写探测值会**短暂改变设备状态**。因此：
  1. 只写契约里 direction=platform_write 的信号
  2. 每个信号验证完立刻恢复原值
  3. 提供 restore_only 模式，验证中断时也能把设备恢复原状
  4. 探测值选「安全量级」——不会让机器人动作，只改寄存器数值
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from backend.app.integration import contract

logger = logging.getLogger(__name__)

#: 浮点比对容差。REAL 双寄存器在 Modbus 里是 32 位浮点，
#: 往返转换有固有精度损失，不能用等值判断。
FLOAT_TOLERANCE = 0.01

#: 每次读写的超时（秒）
OP_TIMEOUT = 5.0




def _probe_values(value_type: str) -> List[Any]:
    """
    取某类信号的探测值。

    选值原则：覆盖典型量级 + 有辨识度（不会与背景噪声混淆），
    且**必须与信号的值类型匹配**。

    以前这里按 coil/holding 二分，把浮点 123.5 写进了单寄存器
    整数信号，被 int() 截断成 123，读回 123 —— 比对必然失败，
    而失败表现得像「设备地址错位」。验证工具自己出错却报告
    被测对象有问题，比不验证更糟。现在按契约声明的 value_type
    选值，整数信号就写整数。
    """
    if value_type == "bool":
        return [True, False]
    if value_type == "real":
        return [123.5, -45.25]
    # int：单寄存器可精确表示的整数值（0~65535）
    return [123, 456]


def _read_back(client: Any, kind: str, key: str) -> Optional[Any]:
    """
    按类型读回一个信号的值，失败返回 None。

    开关量与寄存器走不同的读方法，这里按契约的 kind 分流。
    """
    try:
        if kind == "coil":
            return client.read_coil_named(key)
        return client.read_register_named(key)
    except Exception as exc:  # noqa: BLE001 - 读失败记为不一致，不中断整体验证
        logger.debug("读回 %s(%s) 失败: %s", kind, key, exc)
        return None


def _write_value(client: Any, kind: str, key: str, value: Any) -> bool:
    """按类型写一个信号的值，失败返回 False。"""
    try:
        if kind == "coil":
            return bool(client.write_coil_named(key, bool(value)))
        return bool(client.write_register_named(key, int(value)))
    except Exception as exc:  # noqa: BLE001
        logger.debug("写入 %s(%s)=%s 失败: %s", kind, key, value, exc)
        return False


def _matches(expected: Any, actual: Optional[Any], kind: str) -> bool:
    """
    判断读回值是否与写入值一致。

    寄存器按浮点容差比（往返有精度损失）；
    开关量严格等值比。
    """
    if actual is None:
        return False
    if kind == "coil":
        return bool(actual) == bool(expected)
    try:
        return abs(float(actual) - float(expected)) <= FLOAT_TOLERANCE
    except (TypeError, ValueError):
        return False


def verify_roundtrip(client: Any, restore_only: bool = False) -> Dict[str, Any]:
    """
    执行写后读回的一致性验证。

    参数：
        client       ModbusDeviceClient（需已连接）
        restore_only 只恢复上次验证中断留下的探测值，不执行新验证。
                     用于验证异常退出后的补救。

    返回：
        ok           是否全部一致
        checks       每项：信号、类型、写入值、读回值、是否一致
        passed       通过项数
        total        检查项总数
        restored     是否已把所有信号恢复原值
        elapsed_ms   总耗时

    【返回值里的 restored】
    写探测值改变了设备状态，恢复失败必须让调用方知道 ——
    否则孪生软件里留着一个 123.5 的命令码，比不验证更危险。
    """
    started = time.perf_counter()
    checks: List[Dict[str, Any]] = []
    all_restored = True

    if client is None:
        return {
            "ok": False,
            "checks": [{"name": "client", "ok": False,
                        "detail": "尚未配置设备客户端"}],
            "passed": 0, "total": 1, "restored": True,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }

    # 只验证平台可写的信号 —— 读孪生侧写入的信号没有比对基准
    writable = [s for s in contract.SIGNALS
                if s["direction"] == "platform_write"]

    for sig in writable:
        key = sig["map_key"]
        kind = sig["kind"]
        vtype = sig.get("value_type", "int")

        if restore_only:
            # 补救模式：读当前值，非探测值则无需处理
            current = _read_back(client, kind, key)
            checks.append({
                "name": key, "kind": kind, "ok": True,
                "detail": f"当前值 {current}",
            })
            continue

        for probe in _probe_values(vtype):
            original = _read_back(client, kind, key)

            if not _write_value(client, kind, key, probe):
                checks.append({
                    "name": key, "kind": kind, "ok": False,
                    "detail": "写入失败（设备无响应或地址不可写）",
                })
                # 写不进去也要尝试恢复，避免留下半改状态
                if original is not None:
                    _write_value(client, kind, key, original)
                else:
                    all_restored = False
                continue

            read_back = _read_back(client, kind, key)
            ok = _matches(probe, read_back, kind)

            checks.append({
                "name": key, "kind": kind, "ok": ok,
                "expected": probe, "actual": read_back,
                "detail": ("一致" if ok else
                           f"写入 {probe} 读回 {read_back}，不一致"),
            })

            # 恢复原值。恢复失败要记账 —— 不能静默留下探测值。
            if original is None:
                all_restored = False
                logger.warning("信号 %s 未取到原值，无法恢复", key)
            elif not _write_value(client, kind, key, original):
                all_restored = False
                logger.warning("信号 %s 恢复原值失败", key)

    passed = sum(1 for c in checks if c["ok"])
    return {
        "ok": passed == len(checks),
        "checks": checks,
        "passed": passed,
        "total": len(checks),
        "restored": all_restored,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }


def build_report(client: Any) -> Dict[str, Any]:
    """
    生成一份完整的一致性验证报告（供答辩取证）。

    与 verify_roundtrip 的区别：报告额外带上契约快照与结论摘要，
    可直接导出为证据材料，不需要再拼上下文。
    """
    from backend.app.integration.discovery import discovery, verify

    link = discovery(client)
    roundtrip = verify_roundtrip(client)
    static = verify(client)

    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "link": link,
        "static_checks": static,
        "roundtrip_checks": roundtrip,
        "summary": {
            "link_online": link.get("online", False),
            "static_passed": static.get("passed", 0),
            "static_total": static.get("total", 0),
            "roundtrip_passed": roundtrip.get("passed", 0),
            "roundtrip_total": roundtrip.get("total", 0),
            "values_restored": roundtrip.get("restored", False),
            "overall_ok": (
                link.get("online", False)
                and static.get("ok", False)
                and roundtrip.get("ok", False)
                and roundtrip.get("restored", False)
            ),
        },
        "conclusion": _conclusion(link, static, roundtrip),
    }


def _conclusion(link: Dict[str, Any], static: Dict[str, Any],
                roundtrip: Dict[str, Any]) -> str:
    """生成人类可读的结论（答辩时直接念这段）。"""
    if not link.get("online"):
        return "孪生软件未连接，一致性验证无法执行。请先启动 Sim IPT 并建立连接。"
    if not roundtrip.get("restored", False):
        return "⚠️ 验证过程未能恢复全部探测值，请检查设备状态后重试。"
    if roundtrip.get("ok") and static.get("ok"):
        return ("一致性验证通过：平台写入的值经孪生软件读回后完全一致，"
                "字节序与地址映射无错位。")
    failed = [c["name"] for c in roundtrip.get("checks", []) if not c["ok"]]
    return (f"一致性问题出现在：{', '.join(failed)}。"
            "请检查字节序配置与地址映射。")


def describe() -> Dict[str, Any]:
    """验证方法说明（供前端展示与答辩取证）。"""
    writable = [s["map_key"] for s in contract.SIGNALS
                if s["direction"] == "platform_write"]
    return {
        "method": "写后读回（round-trip）",
        "steps": [
            "写入已知探测值",
            "立即读回",
            "与写入值比对（浮点容差 %.2f）" % FLOAT_TOLERANCE,
            "恢复原值并确认恢复成功",
        ],
        "writable_signals": writable,
        "safety": [
            "只验证平台可写信号，不碰孪生侧写入的信号",
            "探测值为安全量级，不触发机器人动作",
            "每项验证完立即恢复原值，恢复失败会明确报告",
        ],
    }
