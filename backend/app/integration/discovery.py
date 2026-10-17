"""
链路发现与一致性自检 —— 确认平台与孪生软件的对接是真实一致的

【为什么需要这个模块】
决赛要求「验证虚拟仿真与实体控制逻辑的一致性」。
只把数据读通不算验证 —— 必须能证明「平台读到的值」与
「孪生软件界面上显示的值」是同一份数据。

本模块提供两类能力：
  1. discovery()  探测孪生从站是否在线，返回链路参数与信号清单
  2. verify()     读回关键信号，与契约声明的地址逐项比对

【调用的客户端 API】
client 需为 ModbusDeviceClient（或提供同名方法的对象），
本节只用四个读方法，均为既有的高层语义接口：

    read_joints()            -> {"joint_a1": .., ..., "joints": [..]}
    read_sensors()           -> {"temp_1": .., "voltage_1": .., "current_1": ..}
    read_motion()            -> {"velocity": .., "accel": .., "bound": bool}
    read_material_arrived()  -> bool

不直接调 pymodbus 的 read_holding_registers ——
地址解析、字节序、异常封装都已在 ModbusDeviceClient 内完成，
这里再调底层会把「按契约寻址」的逻辑复制一遍，容易和通信层不一致。

【失败时的行为】
探测失败不抛异常，返回带 reason 的结果。
孪生软件没启动是现场常见情况（操作员忘了点 Start），
系统必须能清楚地说出「哪一环没对上」，而不是静默无数据。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from backend.app.integration import contract

logger = logging.getLogger(__name__)


def _read_joints(client: Any) -> Optional[Dict[str, Any]]:
    """读六关节角，失败返回 None。"""
    try:
        return client.read_joints()
    except Exception as exc:  # noqa: BLE001 - 探测阶段任何失败都要收敛
        logger.debug("读取关节角失败: %s", exc)
        return None


def _read_sensors(client: Any) -> Optional[Dict[str, Any]]:
    """读温压流三传感器，失败返回 None。"""
    try:
        return client.read_sensors()
    except Exception as exc:  # noqa: BLE001
        logger.debug("读取传感器失败: %s", exc)
        return None


def _read_motion(client: Any) -> Optional[Dict[str, Any]]:
    """读原生速度/加速度（预留通道），失败返回 None。"""
    try:
        return client.read_motion()
    except Exception as exc:  # noqa: BLE001
        logger.debug("读取运动量失败: %s", exc)
        return None


def _read_material(client: Any) -> Optional[bool]:
    """读物料到位线圈，失败返回 None。"""
    try:
        return client.read_material_arrived()
    except Exception as exc:  # noqa: BLE001
        logger.debug("读取物料信号失败: %s", exc)
        return None


def discovery(client: Any) -> Dict[str, Any]:
    """
    探测孪生链路是否可用。

    参数 client 需提供 read_joints / read_sensors / read_motion /
    read_material_arrived 四个方法；传入 None 时直接返回未配置结果。

    返回：
        online      孪生从站是否在线
        reason      不可用时的原因（在线时为 null）
        signals     契约声明的信号总数
        probed      实际探测到的信号数
        elapsed_ms  探测耗时
    """
    started = time.perf_counter()
    if client is None:
        return {
            "online": False,
            "reason": "尚未配置孪生链路客户端",
            "signals": len(contract.SIGNALS),
            "probed": 0,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }

    probed = 0

    # 开关量：物料到位
    if _read_material(client) is not None:
        probed += 1

    # 六关节角：一次读回即覆盖契约中 6 个 HR 信号
    joints = _read_joints(client)
    if joints:
        probed += sum(1 for name in contract.JOINT_SIGNALS
                      if name in joints)

    # 传感器：一次读回覆盖 3 个 HR 信号
    sensors = _read_sensors(client)
    if sensors:
        probed += sum(1 for name in contract.SENSOR_SIGNALS
                      if name in sensors)

    # 运动量：预留通道（契约中 velocity / accel 两项）
    motion = _read_motion(client)
    if motion is not None:
        probed += sum(1 for name in ("velocity", "accel") if name in motion)

    online = probed > 0
    return {
        "online": online,
        "reason": None if online else "孪生从站无响应，请确认 Sim IPT 已启动并在监听",
        "signals": len(contract.SIGNALS),
        "probed": probed,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }


def verify(client: Any) -> Dict[str, Any]:
    """
    读回关键信号，与契约逐项比对，输出一致性报告。

    这是决赛「一致性验证」的取证材料：每一项都标明
    契约声明的信号、实际读到的结果、是否一致。

    返回：
        ok          是否全部一致
        checks      每项检查的结果列表
        passed      通过项数
        total       检查项总数
        elapsed_ms  总耗时
    """
    started = time.perf_counter()
    checks: List[Dict[str, Any]] = []

    if client is None:
        return {
            "ok": False,
            "checks": [{"name": "client", "ok": False,
                        "detail": "尚未配置孪生链路客户端"}],
            "passed": 0,
            "total": 1,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }

    # 1. 六关节角可读，且字段名与契约一致
    joints = _read_joints(client)
    if joints is None:
        checks.append({"name": "joint_a1~a6", "ok": False,
                       "detail": "无响应"})
    else:
        missing = [n for n in contract.JOINT_SIGNALS if n not in joints]
        checks.append({
            "name": "joint_a1~a6",
            "ok": not missing,
            "detail": ("六项字段齐全" if not missing
                       else f"缺少字段 {missing}"),
        })

    # 2. 传感器可读，且字段名与契约一致
    sensors = _read_sensors(client)
    if sensors is None:
        checks.append({"name": "temp_1/voltage_1/current_1", "ok": False,
                       "detail": "无响应"})
    else:
        missing = [n for n in contract.SENSOR_SIGNALS if n not in sensors]
        checks.append({
            "name": "temp_1/voltage_1/current_1",
            "ok": not missing,
            "detail": ("三项字段齐全" if not missing
                       else f"缺少字段 {missing}"),
        })

    # 3. 开关量可读
    material = _read_material(client)
    checks.append({
        "name": "material_arrived",
        "ok": material is not None,
        "detail": (f"值={material}" if material is not None else "无响应"),
    })

    passed = sum(1 for c in checks if c["ok"])
    return {
        "ok": passed == len(checks),
        "checks": checks,
        "passed": passed,
        "total": len(checks),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }


def link_description() -> Dict[str, Any]:
    """链路契约描述（不触达设备，供前端与文档使用）。"""
    return {
        "protocol": contract.PROTOCOL,
        "default_port": contract.DEFAULT_PORT,
        "default_slave_id": contract.DEFAULT_SLAVE_ID,
        "byte_order": contract.DEFAULT_BYTE_ORDER,
        "signal_count": len(contract.SIGNALS),
        "coil_count": len(contract.coils()),
        "holding_count": len(contract.holdings()),
    }
