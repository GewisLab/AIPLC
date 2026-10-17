"""
Sim IPT 集成层 —— 平台与孪生软件之间的适配入口

本包把「平台如何构建在 Sim IPT 之上」这件事收拢到一处：

  contract.py         接口契约：端口、从站号、字节序、每个信号的地址与方向
                      （含符号名寻址层与命令握手协议，来自 Sim IPT 脚本库的
                       实际调用，非推测值）
  installation.py     安装位置发现：环境变量 → 注册表 → 常见路径 → 浅层扫描
                      四级定位，**不写死任何路径**
  discovery.py        链路发现：探测孪生从站是否在线、读回一致性自检
  adapter.py          档案适配：由契约推导设备档案，供连接管理直接使用
  command_channel.py  命令下发：复刻孪生侧的命令握手协议（下发→触发→反馈→复位）

【设计原则】
  1. 契约是唯一数据源：设备档案、前端地址表、健康检查全部从契约推导，
     任何模块不得在其他位置硬编码孪生软件的地址与端口。
  2. 安装位置一律现场发现：每台机器的安装目录不同，写死路径等于
     「换机器即失败」，且报错看不出是路径问题。
  3. 发现阶段不抛异常：找不到时返回带 reason 的结果，由调用方决定
     降级还是提示。
"""

from backend.app.integration.adapter import (
    twin_link_description,
    twin_profile,
    twin_profiles,
)
from backend.app.integration.command_channel import (
    CommandResult,
    describe_protocol,
    send_command,
)
from backend.app.integration.contract import (
    CMD_SIGNALS,
    COMMAND_CODES,
    DEFAULT_BYTE_ORDER,
    DEFAULT_PORT,
    DEFAULT_SLAVE_ID,
    INTERFERENCE_SIGNALS,
    JOINT_SIGNALS,
    SENSOR_SIGNALS,
    SIGNALS,
    address_map,
    coils,
    command_protocol,
    describe,
    holdings,
    signal,
)
from backend.app.integration.discovery import (
    discovery,
    link_description,
    verify,
)
from backend.app.integration.installation import (
    InstallInfo,
    describe_discovery,
    find_install_root,
)

__all__ = [
    # 契约
    "CMD_SIGNALS",
    "COMMAND_CODES",
    "DEFAULT_BYTE_ORDER",
    "DEFAULT_PORT",
    "DEFAULT_SLAVE_ID",
    "INTERFERENCE_SIGNALS",
    "JOINT_SIGNALS",
    "SENSOR_SIGNALS",
    "SIGNALS",
    "address_map",
    "coils",
    "command_protocol",
    "describe",
    "holdings",
    "signal",
    # 安装位置发现
    "InstallInfo",
    "describe_discovery",
    "find_install_root",
    # 链路发现
    "discovery",
    "link_description",
    "verify",
    # 档案适配
    "twin_link_description",
    "twin_profile",
    "twin_profiles",
    # 命令下发
    "CommandResult",
    "describe_protocol",
    "send_command",
]
