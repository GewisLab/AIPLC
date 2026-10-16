"""
机械臂六关节角实时查看 —— 验证孪生位置采集通道是否打通

【用途】
Sim IPT 六个信号改成 write 模式后，用它确认我们能读到真实关节角。

【判定标准】
- 六个角度都非 0，且拖动机械臂时跟着变 → **通道已打通**
- 六个全是 0 → Sim IPT 还没改成 write 模式，或信号没绑地址

【只读不改】
只发 FC03 读请求，不写任何寄存器，不改任何配置。
现场演示时用它查数据不违反「比赛后不得更换配置」。
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app.device.device_profile import profile_store
from backend.app.device.modbus_client import ModbusDeviceClient


def find_twin_profile():
    """找到数字孪生档案。找不到就用当前档案。"""
    for p in profile_store.list_all():
        if "孪生" in p.name:
            return p
    return profile_store.current()


def main():
    profile = find_twin_profile()
    if profile is None:
        print("[ERROR] 没有任何设备档案，无法读取")
        return

    target = profile.to_dict()["target"]
    print("=" * 56)
    print("机械臂六关节角实时查看")
    print("=" * 56)
    print(f"档案：{profile.name}   {target}")
    print()

    cli = ModbusDeviceClient(profile)
    if not cli.connect():
        print(f"[ERROR] 连不上 {target}")
        print("请确认：")
        print("  1. Sim IPT 已点「开始」")
        print(f"  2. 端口填的是 {target.split(':')[1].split('#')[0]}")
        print("  3. 六个信号都是 write 模式")
        return

    print("持续读取 20 秒，请在 Sim IPT 里拖动机械臂关节")
    print("-" * 56)
    nonzero_seen = False
    changed = False
    first = None

    for i in range(5):
        try:
            j = cli.read_joints()
        except Exception as e:                # noqa: BLE001
            print(f"  第{i + 1} 次读取失败：{e}")
            continue

        angles = j["joints"]
        if any(abs(a) > 0.01 for a in angles):
            nonzero_seen = True
        if first is None:
            first = angles
        elif any(abs(a - b) > 0.01 for a, b in zip(angles, first)):
            changed = True

        line = "  ".join(f"A{n}={v:8.2f}" for n, v in enumerate(angles, 1))
        print(f"  t{i * 4:2d}s{line}")
        time.sleep(4)

    print("-" * 56)
    if nonzero_seen and changed:
        print("✅ 位置采集通道已打通：关节角有值且随拖动变化")
    elif nonzero_seen:
        print("⚠️ 关节角有值但未变化。")
        print("   请在 Sim IPT 里拖动机械臂的关节，确认运动指令生效。")
    else:
        print("❌ 六个关节角全为 0，位置数据还没进来。")
        print("   请检查：")
        print("   1. 六个信号是否都改成 write 模式（A1~A4 原本是 read）")
        print("   2. 六个地址是否为 00000/00002/00004/00006/00008/00010")
        print("   3. 是否已点「开始」")


if __name__ == "__main__":
    main()
