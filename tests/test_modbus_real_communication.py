"""
设备通讯能力回归 —— 证明「能跟真实 PLC 通讯」不是空话。

【为什么需要这个文件】
「支持 Modbus TCP」这句话本身没有信息量，几乎所有工控软件都会写。
真正要证明的是三件事：
  ① 会真的发 TCP 连接（连不上要老实失败，不能假成功）
  ② 8 个功能码真的能收发（不是只封装了 5 个却写文档说 8 个）
  ③ 连上之后业务读写真的走那台设备（不是「显示连上了、实际读旧设备」）

第 ③ 条 2026-10-29 实测发现确有缺陷：临时直连分支只 connect 了一个
影子客户端，`device_client` 没跟过去，于是页面显示已连接、
/api/command 却还在跟原设备通讯。本文件把它锁死。
"""

from __future__ import annotations

import socket
import threading
import time

import pytest
from fastapi.testclient import TestClient

from backend.app.api.server import app, device_client


# ---------------------------------------------------------------- 工具

def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _start_slave(port: int):
    """起一个真实的 Modbus TCP 从站（不是 mock）。"""
    from pymodbus.datastore import (ModbusDeviceContext, ModbusServerContext,
                                    ModbusSequentialDataBlock)
    from pymodbus.server import StartTcpServer

    store = ModbusDeviceContext(
        co=ModbusSequentialDataBlock(1, [1] * 200),
        di=ModbusSequentialDataBlock(1, [1] * 200),
        hr=ModbusSequentialDataBlock(1, [7] * 300),
        ir=ModbusSequentialDataBlock(1, [9] * 200),
    )
    ctx = ModbusServerContext(devices=store, single=True)
    t = threading.Thread(
        target=StartTcpServer,
        kwargs={"context": ctx, "address": ("127.0.0.1", port)},
        daemon=True)
    t.start()
    time.sleep(2.5)
    return t


@pytest.fixture(scope="module")
def slave_port():
    port = _free_port()
    _start_slave(port)
    return port


@pytest.fixture(scope="module")
def connected(slave_port):
    from backend.app.device.device_profile import DeviceProfile
    from backend.app.device.modbus_client import ModbusDeviceClient

    cli = ModbusDeviceClient(
        DeviceProfile(name="测试从站", host="127.0.0.1",
                      port=slave_port, slave_id=1))
    assert cli.connect(), "连不上自己起的从站"
    yield cli
    cli.disconnect()


# ------------------------------------------------ ① 真的会发 TCP 连接

def test_connect_fails_on_dead_host():
    """
    连不上的地址必须返回 False，且不能秒返回。

    如果 connect() 对任何地址都秒回 True，那这层通讯就是假的。
    这里用 203.0.113.1（TEST-NET-3，RFC5737 保留给文档示例，
    保证不会被路由到真实主机），等它超时。
    """
    from backend.app.device.device_profile import DeviceProfile
    from backend.app.device.modbus_client import ModbusDeviceClient

    cli = ModbusDeviceClient(
        DeviceProfile(name="不可达", host="203.0.113.1", port=502, slave_id=1))
    t0 = time.perf_counter()
    ok = cli.connect()
    elapsed = time.perf_counter() - t0
    assert ok is False, "连不上的地址居然返回成功 —— 通讯层是假的"
    assert elapsed > 0.5, (
        f"只用了 {elapsed:.2f}s 就失败，说明没真的发起 TCP 连接")


def test_connect_succeeds_on_real_slave(slave_port):
    from backend.app.device.device_profile import DeviceProfile
    from backend.app.device.modbus_client import ModbusDeviceClient

    cli = ModbusDeviceClient(
        DeviceProfile(name="真从站", host="127.0.0.1",
                      port=slave_port, slave_id=1))
    assert cli.connect() is True
    assert cli.connected is True
    cli.disconnect()
    assert cli.connected is False, "断开后仍显示已连接"


# ------------------------------------------- ② 8 个功能码真的能收发

def test_fc01_read_coil(connected):
    assert connected.read_coil(1) is True


def test_fc02_read_discrete_inputs(connected):
    # 2026-10-29 新增：原先未封装，文档却写「8 个全通过」
    assert connected.read_discrete_inputs(1, 3) == [True, True, True]


def test_fc03_read_holding_register(connected):
    assert connected.read_register(1) == 7


def test_fc04_read_input_registers(connected):
    # 2026-10-29 新增
    assert connected.read_input_registers(1, 3) == [9, 9, 9]


def test_fc05_write_single_coil(connected):
    connected.write_coil(10, True)
    assert connected.read_coil(10) is True
    connected.write_coil(10, False)
    assert connected.read_coil(10) is False


def test_fc06_write_single_register(connected):
    connected.write_register(40, 4321)
    assert connected.read_register(40) == 4321


def test_fc15_write_multiple_coils(connected):
    # 2026-10-29 新增
    connected.write_coils(11, [True, False, True])
    got = [connected.read_coil(11 + i) for i in range(3)]
    assert got == [True, False, True]


def test_fc16_write_multiple_registers(connected):
    connected.write_registers(50, [11, 22, 33])
    got = [connected.read_register(50 + i) for i in range(3)]
    assert got == [11, 22, 33]


def test_register_boundary_65535(connected):
    """16 位寄存器上界往返（Modbus 单寄存器上限，超了会被截断）。"""
    connected.write_register(41, 65535)
    assert connected.read_register(41) == 65535


def test_all_eight_fc_wrapped():
    """通讯层必须真的把 8 个功能码都封装成方法。"""
    from backend.app.device.modbus_client import ModbusDeviceClient as C
    need = ["read_coil", "read_discrete_inputs", "read_register",
            "read_input_registers", "write_coil", "write_register",
            "write_coils", "write_registers"]
    missing = [m for m in need if not hasattr(C, m)]
    assert not missing, f"以下功能码未封装：{missing}"


# ------------------------------ ③ 连上之后业务读写真的走那台设备

def test_temp_connect_takes_over_business_client(slave_port):
    """
    临时输 IP 连接后，业务客户端必须跟过去。

    【这条拦的是什么】
    原先只 connect 了影子客户端，device_client 没跟过去：
    页面显示「已连接 127.0.0.1:<port>」，但 /api/command 与
    /api/data/latest 仍在跟原设备通讯。现场接真实 PLC 时，
    表现是「显示连上了、下发却有去无回」，极难察觉。
    """
    c = TestClient(app, raise_server_exceptions=False)
    r = c.post("/api/connection/connect",
               json={"host": "127.0.0.1", "port": slave_port, "slave_id": 1})
    d = r.json()
    assert d.get("ok") is True, d
    assert device_client.target == d.get("target"), (
        f"业务客户端没跟随：device_client.target={device_client.target} "
        f"但返回 target={d.get('target')}")
    # 业务要真的能用
    r2 = c.post("/api/command", json={"action": "gripper_close"})
    assert r2.json().get("ok") is True
    c.post("/api/connection/disconnect")


def test_profile_connect_takes_over_business_client(slave_port):
    """新建档案 → 连接档案，业务也必须跟过去（前端实际走这条路）。"""
    c = TestClient(app, raise_server_exceptions=False)
    r = c.post("/api/connection/profiles", json={
        "name": "测试现场PLC", "host": "127.0.0.1", "port": slave_port,
        "slave_id": 1, "role": "plc", "model": "mitsubishi_fx5u"})
    d = r.json()
    pid = (d.get("profile") or {}).get("id") or d.get("id")
    r2 = c.post("/api/connection/connect", json={"profile_id": pid})
    d2 = r2.json()
    assert d2.get("ok") is True, d2
    assert device_client.target == d2.get("target")
    # 清理
    c.post("/api/connection/disconnect")
    try:
        c.delete(f"/api/connection/profiles/{pid}")
    except Exception:
        pass