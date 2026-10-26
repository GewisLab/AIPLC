# -*- coding: utf-8 -*-
"""
校验场景文件是否完好（保存脚本进场景前后各跑一次，做对照）。

【为什么需要这个】
「把搬运脚本存进产线场景」这条路**本来是通的** ——
场景里的 ScriptAction 节点现在就存着完整的 probe9 源码
（当初就是这么存进去的）。

但**保存场景会改写整个 .hemz 文件**（Sim IPT 重新序列化）。
改写后必须确认：
1. 文件还是合法的 ZIP
2. 内层 msgpack 里的**六关节信号绑定**没丢
   （`remote_siemens_plc_robot_joint` / `control_mode` / `address`）
3. 传送带 / 传感器 / 机器人部件都还在
4. scriptCode 里确实是我们的搬运脚本（而不是旧的 probe9）

【⚠️ 前车之鉴】
2026-10-26 我用**字节级替换**的方式改 scriptCode，
结果产出的场景 **Sim IPT 打不开**。
根因：`scriptCode` 藏在 msgpack 的 **ext 类型**里，
按 key 找值这条路走不通，字节替换破坏了 .NET 反序列化依赖的类型标记。
⇒ 本工具只做**只读校验**，不做任何修改。

【怎么跑】
    .venv/Scripts/python.exe tools/verify_scene.py <场景文件路径>
"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

# 场景里必须保留的关键内容（期望的最小出现次数）
EXPECT = {
    "六轴信号绑定 remote_siemens_plc_robot_joint": (b"remote_siemens_plc_robot_joint", 7),
    "控制模式 control_mode": (b"control_mode", 6),
    "寄存器地址 address": (b"address", 6),
    "机器人 RobotManager": (b"RobotManager", 5),
    "传送带 Conveyor": (b"Conveyor", 20),
    "接触传感器 ContactSensor": (b"ContactSensor", 10),
    "工件 Cuboid": (b"Cuboid", 3),
    "工作台": ("工作台".encode("utf-8"), 1),
    "脚本类型 scriptType": (b"scriptType", 1),
    "脚本内容 scriptCode": (b"scriptCode", 1),
}

# 脚本里应该出现的特征（判断存进去的是不是搬运脚本）
SCRIPT_MARKERS = [
    "AIPLC 搬运脚本启动",
    "ModbusClient",
    "DragTcpFromDragFrame",
    "SetParent",
    "选定工具坐标系",
]


def check(path: Path) -> int:
    print("=" * 70)
    print("场景文件校验: %s" % path)
    print("=" * 70)
    print()

    if not path.exists():
        print("[FAIL] 文件不存在")
        return 1

    size = path.stat().st_size
    print("大小: %d 字节" % size)

    # ---- 1. ZIP 完整性 ----
    try:
        z = zipfile.ZipFile(path)
        bad = z.testzip()
        names = z.namelist()
    except Exception as e:
        print("[FAIL] 不是合法的 ZIP: %s: %s" % (type(e).__name__, e))
        return 1

    if bad:
        print("[FAIL] ZIP 内有损坏条目: %s" % bad)
        return 1
    print("[PASS] ZIP 结构完好，条目 %d 个: %s"
          % (len(names), [n.encode("cp437", "replace").decode("gbk", "replace")
                          for n in names]))

    inner_name = None
    for n in names:
        if n.lower().endswith(".hemz"):
            inner_name = n
            break
    if not inner_name:
        print("[FAIL] 里面找不到内层 .hemz")
        return 1

    data = z.read(inner_name)
    print("[PASS] 内层 %d 字节" % len(data))
    print()

    # ---- 2. 关键内容是否保留 ----
    print("── 关键内容保留检查")
    failed = 0
    for label, (needle, min_count) in EXPECT.items():
        n = data.count(needle)
        ok = n >= min_count
        if not ok:
            failed += 1
        print("   [%s] %-38s %d 次（期望 ≥%d）"
              % ("PASS" if ok else "FAIL", label, n, min_count))
    print()

    # ---- 3. scriptCode 里是哪个脚本 ----
    print("── 脚本内容检查")
    i = data.find(b"scriptCode")
    if i < 0:
        print("   [FAIL] 找不到 scriptCode")
        failed += 1
    else:
        seg = data[i:i + 20000]
        # 取可打印片段拼起来看
        printable = b" ".join(re.findall(rb"[ -~]{6,}", seg)).decode(
            "ascii", "replace")
        if "probe9" in printable:
            print("   [WARN] scriptCode 里仍是 **probe9**（旧的探针脚本）")
            print("          ⇒ 场景还没存进搬运脚本")
        else:
            hit = [m for m in SCRIPT_MARKERS if m in printable]
            if hit:
                print("   [PASS] scriptCode 里含搬运脚本特征 %d 项：%s"
                      % (len(hit), ", ".join(hit[:4])))
            else:
                print("   [WARN] scriptCode 里没识别出搬运脚本特征")
                print("          前 200 字符: %s" % printable[:200])
    print()

    # ---- 4. 是否还有旧 probe9 残留 ----
    print("── 旧脚本残留检查")
    if b"probe9" in data:
        print("   [WARN] 文件里还有 'probe9' 字样")
    else:
        print("   [PASS] 无 probe9 残留")
    print()

    print("=" * 70)
    print("结论：%s" % ("全部通过" if failed == 0 else f"{failed} 项不通过"))
    print("=" * 70)
    return 0 if failed == 0 else 1


def main() -> int:
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
    else:
        path = Path(r"D:\机器人大赛\Sim IPT\Sim IPT\CAMData\Layout\产线搭建2.hemz")
    return check(path)


if __name__ == "__main__":
    sys.exit(main())
