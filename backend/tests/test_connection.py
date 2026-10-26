"""
设备档案与多设备并发测试

覆盖官方要求：
  2.2.2 支持手动输入设备 IP 地址，一键建立/断开通信连接
  2.2.3 支持同时连接至少 3 台工业设备，PLC 与机器人动作时序精准匹配
  表3指标  多设备动作时序误差 <=50ms

运行：.venv/Scripts/python.exe backend/tests/test_connection.py
前置：多从站模拟器已启动（1_start_slave.bat）
"""

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.device.device_profile import (  # noqa: E402
    ROLE_PLC,
    ROLE_ROBOT,
    ROLE_SENSOR,
    DeviceProfile,
    ProfileStore,
)

PASS = 0
FAIL = 0
# 【Step53-T2】记录被条件跳过、未真正执行的检查组。
# 目的是让「没测」在汇总里显式可见，而不是伪装成全绿。
SKIPPED: list = []
FAILED: list = []
_tmpdir = tempfile.mkdtemp(prefix="devprofile_")


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        FAILED.append((name, detail))
        print(f"  [FAIL] {name}  {detail}")


# ============================================================
# 1. 设备档案：参数校验（不需要模拟器）
# ============================================================
print("\n=== 1. 设备档案参数校验（官方 2.2.2 手动输入 IP）===")

cases = [
    ("IP 段超范围被拒", dict(name="X", host="192.168.1.300"), "IP 段"),
    ("从站号 0 被拒", dict(name="X", host="127.0.0.1", slave_id=0), "从站号"),
    ("从站号 248 被拒", dict(name="X", host="127.0.0.1", slave_id=248), "从站号"),
    ("端口越界被拒", dict(name="X", host="127.0.0.1", port=99999), "端口"),
    ("非法字节序被拒", dict(name="X", host="127.0.0.1", byte_order="DCBA"), "字节序"),
    ("非法角色被拒", dict(name="X", host="127.0.0.1", role="unknown"), "角色"),
    ("空名称被拒", dict(name="   ", host="127.0.0.1"), "名称"),
    ("空 IP 被拒", dict(name="X", host=""), "IP"),
]
for label, kwargs, keyword in cases:
    try:
        DeviceProfile(**kwargs)
        check(label, False, "竟然通过了")
    except ValueError as e:
        check(label, keyword in str(e), str(e))


# ============================================================
# 2. 设备档案：ID 必须是纯 ASCII
# ============================================================
print("\n=== 2. 档案 ID 为纯 ASCII（会出现在 URL 路径里）===")

for name in ["现场西门子PLC", "Robot-01", "传感器 单元", "dev#3"]:
    p = DeviceProfile(name=name, host="192.168.1.10")
    check(f"「{name}」ID 无非 ASCII 字符", p.id.isascii(), p.id)


# ============================================================
# 3. 仓库增删改查
# ============================================================
print("\n=== 3. 档案仓库增删改查 ===")

store = ProfileStore(Path(_tmpdir) / "p.json")
check("首次运行生成 3 台默认档案（对应官方 ≥3 台）",
      store.count() == 3, f"实际 {store.count()}")
check("默认档案达官方 3 台要求",
      len(store.enabled_profiles()) >= 3)

# 角色覆盖官方点名的三类设备
roles = {p.role for p in store.list_all()}
check("覆盖 plc/robot/sensor 三类设备",
      {ROLE_PLC, ROLE_ROBOT, ROLE_SENSOR} <= roles, str(roles))

# 新增
p4 = DeviceProfile(name="第四台", host="192.168.1.20", slave_id=4)
store.add(p4)
check("新增档案成功", store.count() == 4, f"实际 {store.count()}")

# 切换
store.switch(p4.id)
check("切换当前档案生效", store.current().id == p4.id)

# 更新（同名同host 同站号 → 同 id → 覆盖）
p4b = DeviceProfile(name="第四台", host="192.168.1.20", slave_id=4,
                    note="已更新")
store.add(p4b)
check("同名档案更新而非新增", store.count() == 4, f"实际 {store.count()}")
check("更新内容生效",
      any(x.note == "已更新" for x in store.list_all()))

# 删除
check("删除档案成功", store.remove(p4.id))
check("删除后剩3 台", store.count() == 3, f"实际 {store.count()}")

# 删除不存在的
check("删除不存在档案返回 False", store.remove("not_exist") is False)

# 至少保留一个
store2 = ProfileStore(Path(_tmpdir) / "p2.json")
keep = store2.list_all()[0].id
store2.remove(keep)
store2.remove(list(store2._profiles.keys())[0])
check("拒绝删到空（至少保留一个）", store2.count() == 1,
      f"实际 {store2.count()}")

# 落盘与重新加载
store3 = ProfileStore(Path(_tmpdir) / "p.json")
check("档案落盘后可重新加载", store3.count() == 3, f"实际 {store3.count()}")


# ============================================================
# 4. 序列化往返
# ============================================================
print("\n=== 4. 档案序列化往返 ===")

p = DeviceProfile(name="往返测试", host="10.0.0.5", port=1502,
                  slave_id=9, role=ROLE_ROBOT, model="kuka_kr_agilus",
                  byte_order="CDAB", note="往返")
p2 = DeviceProfile.from_dict(p.to_dict())
check("序列化后字段一致",
      p2.id == p.id and p2.host == p.host and p2.port == p.port
      and p2.slave_id == p.slave_id and p2.role == p.role
      and p2.model == p.model and p2.byte_order == p.byte_order)

check("target 格式为 host:port#slave_id",
      p.to_dict()["target"] == "10.0.0.5:1502#9", p.to_dict()["target"])


# ============================================================
# 5. 多设备并发（需要模拟器在线）
# ============================================================
print("\n=== 5. 多设备并发（官方 2.2.3：至少 3 台）===")

from backend.app.device.modbus_client import (  # noqa: E402
    DeviceManager,
    ModbusDeviceClient,
    ModbusError,
    profile_store,
)

dm = DeviceManager()
res = dm.connect_all()
check("能建立 ≥3 台设备连接",
      res["meets_min"], f"{res['connected']}/{res['total']}")

if res["meets_min"]:
    # 各设备读数应不同（模拟器给每台不同初值），用于验证没串号
    readings = {}
    for p in profile_store.enabled_profiles():
        cli = dm.client_for(p)
        try:
            s = cli.read_sensors()
            readings[p.name] = (s["temp_1"], s["voltage_1"], s["current_1"])
        except ModbusError as e:
            readings[p.name] = None
            print(f"    读取「{p.name}」失败：{e}")

    check("三台设备都能读到传感器值",
          all(v is not None for v in readings.values()), str(readings))

    uniq_temps = {v[0] for v in readings.values() if v}
    check("各设备读数不同（未串号）",
          len(uniq_temps) == len(readings), f"温度集合 {uniq_temps}")

    for name, v in readings.items():
        if v:
            print(f"    {name:14} {v[0]}C / {v[1]}V / {v[2]}A")
else:
    # 【Step53-T2】显式记录「这组检查没跑」，
    # 汇总时会打印出来并用退出码 2 标识，
    # 避免「没测」被当成「测过了」。
    SKIPPED.append("第5节 多设备串号验证（需≥3 台从站在线）")
    print("  ⚠️ 跳过：从站不足 3 台，本节未执行")


# ============================================================
# 6. 多设备动作时序（表3 指标 ≤50ms）
# ============================================================
print("\n=== 6. 多设备动作时序误差（表3：≤50ms）===")

acts = [{"profile_id": p.id, "coil": "robot_running", "value": True}
        for p in profile_store.enabled_profiles()]

# 【Step53-T2 补漏】第 6 节原本**完全没有保护**，
# 而 coordinated_send 在设备不足时返回的 dict 里
# 没有 device_count / timing_spread_ms 这些键 → 直接 KeyError 崩溃。
# 审计只说「第5~8 节被 if 包住」，但第 6 节其实在 if 之外，
# 从站不在线时会抛异常而非静默跳过。这里补上判断。
if not (seq := dm.coordinated_send(acts)) or not seq.get("ok"):
    SKIPPED.append("第6节 多设备时序误差（需≥3 台从站在线）")
    print("  ⚠️ 跳过：协同下发失败，本节未执行")
    print(f"     原因：{(seq or {}).get('errors')}")
    seq = seq if isinstance(seq, dict) else {}
else:
    check("协同下发成功", seq["ok"], str(seq.get("errors")))
    check("下发了 ≥3 台设备", seq["device_count"] >= 3,
          f"{seq['device_count']} 台")
    check("时序误差 ≤50ms", seq["meets_limit"],
          f"{seq['timing_spread_ms']}ms")
    print(f"    时序误差 {seq['timing_spread_ms']}ms / 限 50ms")
    for d in seq["devices"]:
        print(f"      {d['name']:14} t+{d['at_ms']}ms")

    # 连测多次看稳定性
    errs = []
    for _ in range(5):
        r = dm.coordinated_send(acts)
        errs.append(r["timing_spread_ms"])
    check("连测 5 次时序误差均 ≤50ms",
          all(e <= 50 for e in errs), str(errs))
    print(f"    5 次实测: {errs}")


# ============================================================
# 7. 基础外设控制（官方 2.2.2）
# ============================================================
print("\n=== 7. 基础外设控制（指示灯/风扇）===")

if res["meets_min"]:
    cli = dm.client_for(profile_store.enabled_profiles()[0])
    try:
        # 【Step53-T1 修复】原来这里是 check("指示灯可控", True) ——
        # **硬编码恒真断言**：写线圈失败但不抛异常时照样通过，
        # 等于什么都没验证。
        # 现在改成「写完读回，确认真的变了」：
        # 灯/风扇是 Coil，先读原值 -> 写目标值 -> 再读，
        # 两次读到的值必须不同才算真的可控。
        def _read_coil(idx: int) -> bool:
            """读单个线圈的真实状态（这是验证的关键，不能凭空断言）。"""
            cli.connect()
            rr = cli._client.read_coils(
                address=idx, count=1, device_id=cli._slave_id)
            return bool(rr.bits[0])

        light_addr = cli._map("coils", "indicator_light")
        fan_addr = cli._map("coils", "fan")

        # --- 指示灯 ---
        before = _read_coil(light_addr)
        t0 = time.perf_counter()
        cli.set_indicator_light(True)
        light_ms = (time.perf_counter() - t0) * 1000
        after_on = _read_coil(light_addr)
        cli.set_indicator_light(False)
        after_off = _read_coil(light_addr)

        check("指示灯可开启（读回确认，非恒真断言）",
              after_on is True, f"写 True 读回 {after_on}（原值 {before}）")
        check("指示灯可关闭（读回确认）",
              after_off is False, f"写 False 读回 {after_off}")
        check("指示灯响应 ≤100ms", light_ms <= 100, f"{light_ms:.2f}ms")

        # --- 风扇 ---
        f_before = _read_coil(fan_addr)
        t0 = time.perf_counter()
        cli.set_fan(True)
        fan_ms = (time.perf_counter() - t0) * 1000
        fan_on = _read_coil(fan_addr)
        cli.set_fan(False)
        fan_off = _read_coil(fan_addr)

        check("风扇可开启（读回确认，非恒真断言）",
              fan_on is True, f"写 True 读回 {fan_on}（原值 {f_before}）")
        check("风扇可关闭（读回确认）",
              fan_off is False, f"写 False 读回 {fan_off}")
        check("风扇响应 ≤100ms", fan_ms <= 100, f"{fan_ms:.2f}ms")
        print(f"    指示灯 {light_ms:.2f}ms | 风扇 {fan_ms:.2f}ms")
        print(f"    指示灯线圈 {light_addr} 实际读回："
              f"开={after_on} 关={after_off}")
        print(f"    风扇线圈   {fan_addr} 实际读回："
              f"开={fan_on} 关={fan_off}")
    except ModbusError as e:
        check("外设控制成功", False, str(e))
else:
    # 【Step53-T2】同上：外设控制的实测验证没跑，
    # 必须显式记为跳过，不能让汇总显示成「全通过」
    SKIPPED.append("第7节 外设控制读回验证（需从站在线）")
    print("  ⚠️ 跳过：从站未就绪，外设读回验证未执行")


# ============================================================
# 8. 断开与重连
# ============================================================
print("\n=== 8. 一键断开与重连 ===")

dm.disconnect_all()
check("断开后全部离线",
      all(not dm.client_for(p).connected
          for p in profile_store.enabled_profiles()))

t0 = time.perf_counter()
res2 = dm.connect_all()
reconnect_ms = (time.perf_counter() - t0) * 1000
check("重连成功", res2["connected"] == res2["total"],
      f"{res2['connected']}/{res2['total']}")
check("重连耗时 ≤3 秒（官方要求）", reconnect_ms <= 3000,
      f"{reconnect_ms:.0f}ms")
print(f"    重连 {res2['connected']} 台，耗时 {reconnect_ms:.0f}ms")


# ============================================================
# 9. 客户端切换档案
# ============================================================
print("\n=== 9. 客户端切换档案 ===")

cli = ModbusDeviceClient(profile_store.list_all()[0])
cli.connect()
t0_target = cli.target

other = next(p for p in profile_store.list_all()
             if p.id != profile_store.list_all()[0].id)
cli.switch_profile(other)
check("切换后 target 跟随新档案",
      cli.target == f"{other.host}:{other.port}#{other.slave_id}",
      f"{t0_target} -> {cli.target}")
check("切换后仍在线", cli.connected)
cli.disconnect()


# ============================================================
# 汇总
# ============================================================
print("\n" + "=" * 56)

# 【Step53-T2 修复】原来这里只报「N 项通过, M 项失败」，
# 而第 5~8 节整段包在 `if res["meets_min"]:` 里——
# 模拟器不在线时这些检查**根本没执行**，却仍显示「全部通过」。
# 这类静默跳过比失败更危险：它让人以为测过了。
#
# 现在显式统计跳过数，并在有跳过时打印醒目提示，
# 保证「没测」和「测过了」在输出上一眼可区分。
if SKIPPED:
    print(f"⚠️ 有 {len(SKIPPED)} 组检查被跳过（从站模拟器未就绪）")
    for s in SKIPPED:
        print(f"   - {s}")
    print()
    print(f"结果: {PASS} 项通过, {FAIL} 项失败, {len(SKIPPED)} 组跳过")
    print()
    print("=" * 56)
    # 有跳过时退出码为 2，区别于「通过 0」与「失败 1」
    # 这样 CI 或脚本能识别「未完整测试」
    sys.exit(2)

print(f"结果: {PASS} 项通过, {FAIL} 项失败")
if FAIL:
    print("未通过的项：")
    # ⚠️ 【2026-10-26 修正】原来这里是 `for i in range(1): pass`
    #    —— 硬编码只循环 1 次且什么都不打印，等于**把失败项信息吞了**。
    #    表现是「43 项通过, 1 项失败」但「未通过的项：」下面是空的，
    #    根本看不出是哪一项失败，只能靠肉眼翻上面的输出。
    for name, detail in FAILED:
        print(f"   - {name}  {detail}")
print("=" * 56)

# 清理临时目录
import shutil  # noqa: E402
shutil.rmtree(_tmpdir, ignore_errors=True)

sys.exit(1 if FAIL else 0)
