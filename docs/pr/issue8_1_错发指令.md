fix(设备): 修多设备协同下发错发指令（issue #8 · P0）

## 问题
`coordinated_send()` 有个变量捕获 bug，导致**所有设备都收到最后一个 action 的指令**：

    # 第 1 步
    for a in actions:
        ...
        targets.append((p, cli))
    # ← 循环结束后 a 指向【最后一个】action

    # 第 2 步
    for p, cli in targets:
        addr = cli._map("coils", a["coil"])     # ← 用的还是那个 a
        ... value=bool(a["value"])              # ← 用的还是那个 a

实测复现（修复前）：
    actions = [A: robot_running, B: gripper_close]
    → 设备 A 收到 gripper_close（期望 robot_running）
    → 错发率 1/2

三台设备时错发率 2/3，**且返回 ok=True** ——
表面完全正常，实际下发的线圈是错的，现场根本看不出来。

多设备协同是决赛要求（官方 2.2.3「确保 PLC 与工业机器人的动作时序精准匹配」），
错发指令会让这个演示直接失效。

## 修复
第 1 步构造 targets 时**把 action 一起存进去**，
第 2 步用 `act` 而不是残留的 `a`：

    targets.append((p, cli, a))        # 第1步
    for p, cli, act in targets:         # 第2步
        addr = cli._map("coils", act["coil"])

## 测试
新增 `backend/tests/test_coordinated.py`（12 项）：
- 两台设备各拿不同指令（核心回归）
- 三台设备顺序打乱，各自收到自己的指令
- 返回的 marks 里每台设备的 coil 与实际下发一致
- 单设备不报错、时序误差为 0

**已验证测试能抓到这个 bug**：临时回退修复 → 5 项失败
（输出清楚显示「所有设备都收到 gripper_close」）；还原 → 12/12 通过。

回归：后端 16 套件零失败；前端验证 35 项全通过。

---

## 为什么单独成一个 PR

这是 issue #8 之外**新发现**的缺陷，也是五组里唯一一个
**功能性错误**（其余四组是稳定性/测量方法/加固问题）。

多设备协同是决赛要求（官方 2.2.3「确保 PLC 与工业机器人的动作时序精准匹配」），
错发指令会让这个演示**表面正常、实际失效** ——
返回值是 `ok=True`，页面显示「已下发 N 台设备，已达标」，
但线圈是错的。

**建议优先 review 这一组。**

---

## 复现方式

不依赖真实设备，用假客户端即可复现：

```python
actions = [
    {"profile_id": "A", "coil": "robot_running",  "value": True},
    {"profile_id": "B", "coil": "gripper_close", "value": True},
]
# 修复前：设备 A 收到 gripper_close
```

跑 `backend/tests/test_coordinated.py` 即可看到（修复后 12/12 通过）。
