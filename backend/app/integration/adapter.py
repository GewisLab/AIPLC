"""
孪生档案适配 —— 由接口契约推导设备档案

【为什么不再手写孪生档案】
早期版本在 device_profile.py 里手写了一份孪生档案
（build_twin_profiles / enable_twin_profile），地址映射是抄过来的副本。

问题：契约一改，副本不改，两边就静默不一致 —— 这种故障不报错、
不影响启动，直到现场连不上才被发现。

现在孪生档案完全由 contract.py 推导：地址表来自 address_map()，
端口与字节序来自契约常量。契约是唯一数据源。
"""

from __future__ import annotations

from typing import Any, Dict, List

from backend.app.device.device_profile import DeviceProfile
from backend.app.integration import contract

#: 孪生设备在档案中的固定标识
TWIN_PROFILE_ID = "twin-sim-ipt"

#: 孪生设备的角色标识。
#: 复用既有 robot 角色而非新增 "twin" —— DeviceProfile 的角色集合是
#: plc/robot/sensor，孪生软件对外呈现的就是一台六轴机器人从站，
#: 新增角色会牵连校验逻辑与前端渲染，收益不足以抵掉风险。
TWIN_ROLE = "robot"

#: 孪生设备在档案中的型号标识（仅作展示用途，不参与指令生成）
TWIN_MODEL = "sim_ipt_twin"


def twin_profile(
    host: str = "127.0.0.1",
    port: int = contract.DEFAULT_PORT,
    slave_id: int = contract.DEFAULT_SLAVE_ID,
) -> DeviceProfile:
    """
    构造一个 Sim IPT 孪生设备档案。

    地址映射、字节序直接取自契约，调用方只需指定链路参数
    （host / port / slave_id），通常用默认值即可。
    """
    return DeviceProfile(
        name="Sim IPT 数字孪生",
        host=host,
        port=port,
        slave_id=slave_id,
        role=TWIN_ROLE,
        model=TWIN_MODEL,
        byte_order=contract.DEFAULT_BYTE_ORDER,
        address_map=contract.address_map(),
        note="由接口契约推导，请勿手改地址映射",
        pid=TWIN_PROFILE_ID,
    )


def twin_profiles(
    host: str = "127.0.0.1",
    port: int = contract.DEFAULT_PORT,
    slave_id: int = contract.DEFAULT_SLAVE_ID,
) -> List[DeviceProfile]:
    """孪生档案列表（与现场设备档案并存的统一形态）。"""
    return [twin_profile(host=host, port=port, slave_id=slave_id)]


def twin_link_description() -> Dict[str, Any]:
    """孪生链路的结构化描述，供前端展示与答辩取证。"""
    return {
        "profile_id": TWIN_PROFILE_ID,
        "role": TWIN_ROLE,
        "protocol": contract.PROTOCOL,
        "default_host": "127.0.0.1",
        "default_port": contract.DEFAULT_PORT,
        "default_slave_id": contract.DEFAULT_SLAVE_ID,
        "byte_order": contract.DEFAULT_BYTE_ORDER,
        "joint_signals": contract.JOINT_SIGNALS,
        "sensor_signals": contract.SENSOR_SIGNALS,
        "signal_count": len(contract.SIGNALS),
        "notes": [
            "Sim IPT 作为从站监听，平台作为主站连接",
            f"面板设置：IP 127.0.0.1 / 端口 {contract.DEFAULT_PORT} / "
            f"从站号 {contract.DEFAULT_SLAVE_ID:05d} / FC 03",
            "六关节角由孪生写入 HR 0~11，平台只读",
        ],
    }
