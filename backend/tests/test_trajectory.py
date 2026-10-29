"""
运动学参数库与轨迹优化测试

覆盖赛题 2.2.1「程序自动校验与优化」第②条：
    运动轨迹优化，自动规避奇异点与碰撞风险，缩短无效运动路径。

测试原则：
  1. **构造已知问题，验证真的修对了** —— 不是「跑了没报错」就算过
  2. **不该动的不能动** —— 合法轨迹经优化后必须数值不变
  3. **边界要拒绝** —— 范围个数不符、未登记型号必须报错，不能静默

运行：.venv/Scripts/python.exe backend/tests/test_trajectory.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.services import kinematics as K          # noqa: E402
from backend.app.services import trajectory as T          # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


# ============================================================
print("【一】运动学参数库")
print("-" * 66)

models = K.available_models()
# 官方规则 2.2.1 点名的四款必须**一个都不能少**（这是评分项）。
# 允许存在额外型号 —— 2026-10-21 补了 abb_irb2600_12_185，
# 因为虚拟产线里实际运行的就是 IRB 2600-12/1.85，轨迹优化要对准真机。
OFFICIAL_MODELS = {"abb_irb120", "kuka_kr_agilus",
                   "fanuc_lr_mate_200id", "efort_estar"}
check("官方点名四款全部登记",
      OFFICIAL_MODELS.issubset(set(models)),
      str(models))
check("产线实际机型 IRB 2600-12/1.85 已登记",
      "abb_irb2600_12_185" in models,
      str(models))

for key in models:
    kin = K.get(key)
    ok = (kin is not None and len(kin.joints) == kin.axes
          and all(j.max_deg > j.min_deg for j in kin.joints)
          and kin.max_reach_mm > 0 and kin.payload_kg > 0)
    check(f"{kin.name if kin else key} 参数完整且合法", ok)

check("未登记型号返回 None 而非空对象", K.get("no_such_model") is None)

# 构型分类必须覆盖两种六轴构型 —— 奇异点判据依赖它
configs = {K.get(k).config for k in models}
check("构型分类覆盖 cross456 与 parall234",
      {"cross456", "parall234"} <= configs, str(configs))

abb = K.get("abb_irb120")
check("IRB120 关节范围为六项", len(abb.ranges()) == 6)
check("IRB120 A5 范围覆盖 ±90° 以上（腕部构型需要）",
      abs(abb.joint(5).min_deg) >= 90 and abs(abb.joint(5).max_deg) >= 90)

# 工作空间检查
near = abb.workspace_check(300, 0, 0)
far = abb.workspace_check(2000, 0, 0)
check("臂展内目标判为可达", near["ok"] and near["margin_mm"] > 0)
check("远超臂展目标判为不可达", not far["ok"] and far["margin_mm"] < 0)

# 场景级注入
before = K.get("kuka_kr_agilus").ranges()
K.set_scene_ranges("kuka_kr_agilus", [(-180, 180)] * 6)
after = K.get("kuka_kr_agilus").ranges()
check("场景级注入覆盖默认范围", before != after and after[0] == (-180, 180))
check("注入后标记为场景覆盖", K.get("kuka_kr_agilus")._scene_ranges is not None)

try:
    K.set_scene_ranges("kuka_kr_agilus", [(-180, 180)] * 3)
    check("范围个数与轴数不符必须拒绝", False, "未抛异常")
except ValueError:
    check("范围个数与轴数不符必须拒绝", True)

try:
    K.set_scene_ranges("kuka_kr_agilus", [(100, 50)] * 6)
    check("min>=max 的非法范围必须拒绝", False, "未抛异常")
except ValueError:
    check("min>=max 的非法范围必须拒绝", True)

K.set_scene_ranges("kuka_kr_agilus", [])
check("传空列表清除覆盖、回到默认",
      K.get("kuka_kr_agilus").ranges() == before)


# ============================================================
print()
print("【二】奇异点规避")
print("-" * 66)

# Cross456 型：A5=0 是退化点
pts = [[0, 0, 0, 0, 0, 0], [10, 20, 30, 40, 0, 60]]
r = T.optimize_trajectory(pts, "abb_irb120")
sing = [i for i in r.issues if i.kind == "singularity"]
check("A5=0 被识别为奇异点", len(sing) >= 1)
check("奇异点已被推离退化区",
      all(abs(((i.after + 180) % 360) - 180) > T.SINGULARITY_THRESHOLD_DEG
          for i in sing))

# 远离退化区不应误报
safe = [[0, 0, 0, 0, 45, 0], [10, 20, 30, 40, 50, 60]]
r2 = T.optimize_trajectory(safe, "abb_irb120")
check("A5=45° 不误报奇异点",
      not any(i.kind == "singularity" for i in r2.issues))

# Parall234 型：A3=0 是退化点，且 Cross456 的判据不应生效
par = [[0, 0, 0, 0, 45, 0], [10, 20, 0, 40, 50, 60]]
r3 = T.optimize_trajectory(par, "efort_estar")
check("Parall234 型识别 A3=0 为奇异点",
      any(i.kind == "singularity" and i.joint_index == 3 for i in r3.issues))
check("Parall234 型不按 A5 判据误报",
      not any(i.kind == "singularity" and i.joint_index == 5
              and i.point_index == 0 for i in r3.issues))


# ============================================================
print()
print("【三】关节限位预检")
print("-" * 66)

over = [[0, 0, 0, 0, 0, 0], [0, 999, 0, 0, 0, 0], [0, 0, 0, 0, 0, 999]]
r4 = T.optimize_trajectory(over, "abb_irb120")
clamped = [i for i in r4.issues if i.kind == "limit"]
check("超限关节被识别", len(clamped) >= 2)
check("超限值被夹紧到合法区间",
      all(abb.joint(i.joint_index).in_range(i.after) for i in clamped))
check("优化后轨迹全部合法",
      all(all(abb.joint(j + 1).in_range(v)
              for j, v in enumerate(p)) for p in r4.optimized))

# 合法轨迹不应被改
legal = [[10, 20, 30, 40, 50, 60], [15, 25, 35, 45, 55, 65]]
r5 = T.optimize_trajectory(legal, "abb_irb120")
check("合法轨迹数值不被改动", r5.optimized == legal)
check("合法轨迹无 limit 类问题",
      not any(i.kind == "limit" for i in r5.issues))


# ============================================================
print()
print("【四】速度预检与跳变检测")
print("-" * 66)

# 用「合法但过快」的轨迹测超速：
# A1 取 170（IRB120 上限内，不会触发夹紧），0.5 秒内转完 → 340°/s > 180。
# ⚠️ 不能用 300 测超速：300 会先被关节限位夹紧到 170，
# 夹紧后的段间速度只有 170°/s，反而测不出超速 —— 那是测试数据设计错误，
# 不是功能缺陷。测超速必须让值本身合法。
fast = [[0, 0, 0, 0, 45, 0], [170, 0, 0, 0, 45, 0]]
r6 = T.optimize_trajectory(fast, "abb_irb120", interval_s=0.5)
check("超速段间被识别", any(i.kind == "velocity" for i in r6.issues))
check("超速只告警不改轨迹", r6.optimized == fast)

# 放慢到不超速（同样的 170°，2 秒转完 → 85°/s）
slow = [[0, 0, 0, 0, 45, 0], [170, 0, 0, 0, 45, 0]]
r7 = T.optimize_trajectory(slow, "abb_irb120", interval_s=2.0)
check("放慢后不再报超速", not any(i.kind == "velocity" for i in r7.issues))

# 单步跳变：用 A6（±400 范围内）造一个 400° 的跳变。
# ⚠️ 不能用 A1 测：A1 范围 ±170，跳变上限正好 170，
# 边界值不满足「>170」，测不出来 —— 同样是测试数据设计问题。
jump = [[0, 0, 0, 0, 45, 0], [0, 0, 0, 0, 45, 400]]
r8 = T.optimize_trajectory(jump, "abb_irb120", interval_s=10.0)
check("异常跳变被识别", any(i.kind == "jump" for i in r8.issues))


# ============================================================
print()
print("【五】无效路径缩短")
print("-" * 66)

# 共线点：四个点在一条直线上，中间两个应被移除。
# ⚠️ A5 全程保持 45° 而不取 0 —— 取 0 会先被奇异点修正改写，
# 修正后的点不再共线，测出来的就不是路径优化而是奇异点修正。
line = [[0, 0, 0, 0, 45, 0], [10, 10, 10, 10, 45, 10],
        [20, 20, 20, 20, 45, 20], [30, 30, 30, 30, 45, 30]]
r9 = T.optimize_trajectory(line, "abb_irb120")
check("共线中间点被移除", r9.stats["points_removed"] == 2,
      str(r9.stats["points_removed"]))
check("首末点保留", r9.optimized[0] == line[0] and r9.optimized[-1] == line[-1])

# 真正拐弯的路径：中间点方向不同，不应被删
turn = [[0, 0, 0, 0, 45, 0], [10, 10, 10, 10, 45, 10],
        [10, 10, 10, 10, 45, 40]]
r9b = T.optimize_trajectory(turn, "abb_irb120")
check("拐弯点不被误删", r9b.stats["points_removed"] == 0,
      str(r9b.stats["points_removed"]))

# 往复段：去了又回，必须被标记
recip = [[0, 0, 0, 0, 0, 0], [60, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0]]
r10 = T.optimize_trajectory(recip, "abb_irb120")
check("往复段被识别", r10.stats["reciprocating_segments"] >= 1)
check("往复点不被自动删除（工艺可能要求往复）",
      len(r10.optimized) == 3,
      "程序无权替现场决定这段不用走")


# ============================================================
print()
print("【六】边界与鲁棒性")
print("-" * 66)

r11 = T.optimize_trajectory(pts, "no_such_model")
check("未登记型号返回失败而非崩溃", not r11.ok)
check("未登记型号给出原因", "未登记" in r11.stats.get("error", ""))

r12 = T.optimize_trajectory([], "abb_irb120")
# 【2026-10-29 复核】空轨迹原先返回 ok=True + note="空轨迹，无需优化"，
# 前端于是把它当成功静默放过，界面显示「点数 0 / 行程节省 0°」。
# 空轨迹不是「无需优化」，是「没数据可优化」，必须显式报错。
check("空轨迹不崩溃", r12 is not None)
check("空轨迹明确报错而非伪装成功", not r12.ok and "为空" in r12.stats.get("error", ""))

# 【2026-10-29 复核】[[1,2]] 只有 2 个关节值，不是一条合法的六轴轨迹。
# 原先它返回 ok=True + issues 空，界面显示「未发现问题，轨迹合法」——
# 那是假阳性。现在必须报维度错误。
r13 = T.optimize_trajectory([[1, 2]], "abb_irb120")
check("维度不足的点不崩溃", r13 is not None)
check("维度不足的点明确报错而非报合法",
      not r13.ok and "关节值" in r13.stats.get("error", ""))

# 场景级范围注入后，优化应按新范围判定
K.set_scene_ranges("abb_irb120", [(-10, 10)] * 6)
r14 = T.optimize_trajectory([[0, 0, 0, 0, 0, 0], [50, 0, 0, 0, 0, 0]],
                            "abb_irb120")
check("场景级范围生效（50° 被夹到 10°）", r14.optimized[1][0] == 10.0)
K.set_scene_ranges("abb_irb120", [])

d = T.describe()
check("优化方法可自描述（答辩取证）",
      len(d["checks"]) >= 5 and "thresholds" in d)
kd = K.describe()
check("参数库可自描述", len(kd["models"]) >= 4 and "sources_note" in kd)


# ============================================================
print()
print("=" * 66)
print(f"结果：{PASS}/{PASS + FAIL} 通过")
print("=" * 66)
if FAIL:
    print("未通过项：")
    for line in []:  # 具体项已在上方标出
        print(line)
    sys.exit(1)
print("全部通过")
sys.exit(0)
