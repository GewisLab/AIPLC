"""
切换到数字孪生设备档案（1502 端口）

【为什么需要这个脚本 —— Step46 实测踩出来的坑】
现场现象：页面「机械臂关节位置」与「运行速度」永远显示 0.00。

实测根因：
    端口 502（自研模拟器）HR 0~11 = [0,0,0,...]→ 关节角全 0
    端口 1502（Sim IPT 孪生）  = [36.0,-6.0,-28.0,126.0,24.0,-35.0]
    但后端激活的是 502 的 PLC 档案

**不是同步机制坏了，是连错了从站。**
模拟器的 HR 0~11 按设计就是空的（注释写明「Sim IPT 写入，本模拟器不碰」）。

这个脚本做两件事：
    1. 把孪生档案设为 enabled=True（原来 False，页面上点不到）
    2. 切换当前激活档案到 1502

用法：
    .venv\\Scripts\\python.exe tools\\switch_to_twin.py

切换后刷新页面即可看到关节位置与速度实时更新。
要切回模拟器：页面上点502 那个档案的「连接」即可（不用脚本）。
"""

import sys
import os
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from backend.app.device.device_profile import (   # noqa: E402
    build_twin_profiles,
    profile_store,
)

OK = "\033[92m✓\033[0m"
BAD = "\033[91m✗\033[0m"
TWIN_PORT = 1502
TWIN_SLAVE = 1


def try_http_switch() -> Optional[dict]:
    """
    优先走后端 HTTP 接口切换。

    为什么优先走 HTTP：
    后端进程启动时把档案读进内存了。直接改磁盘上的 profiles.json
    对已运行的后端**无效** —— 实测确认：改完后端仍显示
    current_target = 127.0.0.1:502#1。
    走 HTTP 才能改到运行中的那个进程。

    后端没起或接口不存在时返回 None，由调用方回退到本地模式。
    """
    import json
    import urllib.error
    import urllib.request

    url = "http://127.0.0.1:8000/api/connection/twin"
    try:
        req = urllib.request.Request(url, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def main() -> int:
    print("=" * 70)
    print("  切换到数字孪生设备档案")
    print("=" * 70)
    print()

    # ---- 优先走 HTTP（对运行中的后端有效）----
    http_res = try_http_switch()
    if http_res is not None:
        if http_res.get("ok"):
            print(f"{OK} 后端已切换：{http_res.get('message', '')}")
            print(f"     当前目标 {http_res.get('current_target')}")
        else:
            print(f"{BAD} 后端切换失败：{http_res.get('error')}")
            print("     确认 1502 从站已启动，然后重试")
            return 1
        print()
        print("  现在刷新浏览器页面即可看到数据更新。")
        print()
        print("=" * 70)
        return 0

    print("  后端未运行或接口不可用 → 改用本地模式")
    print("  （本地模式只改磁盘，需重启后端才生效）")
    print()

    # ---- 步骤1：启用孪生档案 ----
    twins = build_twin_profiles(port=TWIN_PORT, slave_id=TWIN_SLAVE)
    if not twins:
        print(f"{BAD} 构造孪生档案失败")
        return 1
    twin = twins[0]

    existing = profile_store.get(twin.id)
    if existing is None:
        print(f"  孪生档案不存在，新建：{twin.id}")
    else:
        print(f"  孪生档案已存在，更新：{twin.id}")

    # 关键：enabled 原来可能是 False，页面上「设备联调」列表不显示它，
    # 导致用户根本点不到，必须先启用
    twin.enabled = True
    profile_store.add(twin)
    print(f"{OK} 已启用孪生档案：{twin.name}")
    print(f"     {twin.host}:{twin.port} #{twin.slave_id}")
    print()

    # ---- 步骤2：切为当前激活档案 ----
    activated = profile_store.switch(twin.id)
    if activated is None:
        print(f"{BAD} 切换失败：档案 {twin.id} 不存在")
        return 1
    print(f"{OK} 已切换当前设备 → {activated.name}")
    print(f"     {activated.host}:{activated.port} #{activated.slave_id}")
    print()

    # ---- 步骤3：列出全部档案，确认状态 ----
    print("  当前全部设备档案：")
    cur = profile_store.current()
    for p in profile_store.list_all():
        mark = "  <<< 当前激活" if (cur and p.id == cur.id) else ""
        flag = "启用" if p.enabled else "未启用"
        print(f"    [{flag:>3}] {p.name:<12} {p.host}:{p.port} #{p.slave_id}{mark}")
    print()

    # ---- 步骤4：验证 1502 确实能读到数据 ----
    print("  正在验证 1502 数据通道…")
    try:
        from pymodbus.client import ModbusTcpClient
        from backend.app.device.codec import decode_real
        from backend.app.device import config

        cli = ModbusTcpClient("127.0.0.1", port=TWIN_PORT, timeout=3)
        if not cli.connect():
            print(f"{BAD} 连不上 127.0.0.1:{TWIN_PORT}")
            print()
            print("     请确认：")
            print("       1) 3_start_twin_slave.bat 的黑窗口还开着")
            print("       2) Sim IPT 里点了「开始」")
            return 1

        rr = cli.read_holding_registers(
            address=config.ADDR_JOINT_BASE,
            count=config.JOINT_COUNT * 2,
            device_id=TWIN_SLAVE)
        angles = [round(decode_real(rr.registers[i * 2:i * 2 + 2],
                                    config.BYTE_ORDER), 2)
                  for i in range(config.JOINT_COUNT)]
        cli.close()

        print(f"{OK} 读到六关节角：{angles}")
        if all(a == 0.0 for a in angles):
            print(f"{BAD} 六个角度全是 0 —— 读到了真值 0，不是数据通道问题")
            print()
            print("     可能原因：Sim IPT 里还没点「开始」，")
            print("     或者六个信号没绑上write 模式。")
            return 1
        print()
        print("  数据通道正常。")
    except Exception as e:                       # noqa: BLE001
        print(f"{BAD} 验证失败：{e}")
        return 1

    print("=" * 70)
    print("完成（本地模式）。")
    print()
    print("⚠️ 必须重启后端才生效：")
    print("   1) 关掉 scripts\\2_start_backend.bat 的黑窗口")
    print("   2) 重新双击 scripts\\2_start_backend.bat")
    print("   3) 刷新浏览器页面")
    print()
    print("原因：后端启动时把档案读进内存了，")
    print("     改磁盘文件对已运行的进程无效（实测确认）。")
    print()
    print("提示：关节角与速度是 2Hz 采集，")
    print("      拖动 Sim IPT 里的关节滑块即可看到变化。")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())