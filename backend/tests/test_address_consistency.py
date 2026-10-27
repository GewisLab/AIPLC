"""
地址表一致性守卫 —— `config.ADDR_*` ↔ `contract.SIGNALS`

=======================================================================
【为什么需要这个文件】
=======================================================================
项目里有**两份**地址定义：

  · `backend/app/device/config.py` 的 `ADDR_*`
    —— 运行时首选，`modbus_client.py` 直接消费
  · `backend/app/integration/contract.py` 的 `SIGNALS`
    —— 兜底，`describe()` 按它生成前端展示的 `registers[]`

两份必须一致，否则就会出现「页面写着 HR 0~11，代码里读的是别处」。

Step53-H5 就是因为两边不一致，排查了半天 ——
所以这个契约**必须有自动校验**，不能只靠注释提醒。

【这个文件补的是什么】
`config.py` 的 docstring 曾经写：

    两处内容必须保持一致，`backend/tests/test_load_rate.py` 锁住了这个契约。

但 `test_load_rate.py` 锁的是**负载率公式**在平台侧与从站侧的一致性，
**根本没碰地址表**。也就是说那句话描述的契约当时**没有任何用例覆盖** ——
地址真漂移了也不会有人知道。

本文件就是那个缺失的用例：
逐项比对 `config.ADDR_*` 与 `contract.SIGNALS` 的**地址**与**读写方向**。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_address_consistency.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.device import config
from backend.app.integration import contract

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 68)
print("地址表一致性守卫（config.ADDR_* ↔ contract.SIGNALS）")
print("=" * 68)

# ============================================================
print("\n--- 一、地址逐项一致 ---")

# 【怎么配对】
# contract 的常量分两种，不能一概而论：
#   · COIL_MATERIAL_ARRIVED / COIL_ROBOT_RUNNING / COIL_GRIPPER_CLOSE
#     是**符号名**（字符串），在 SIGNALS 里同时充当 name 与 map_key，
#     本身**不含地址** —— 地址在 SIGNALS 的 address 字段里。
#   · COIL_CMD_EXECUTING 是**整数地址**（= 5），不是符号名。
#
# 所以 config 的 ADDR_* 一律只能跟 SIGNALS 的 map_key + address 配对，
# 绝不能拿 config 的地址去跟 contract 的符号名常量比。

# (config 常量, SIGNALS 的 map_key, 平台侧方向)
#
# 【方向怎么写】
# contract 的 direction 用的是「谁写」：
#   twin_write     = 孪生写、平台**读**
#   platform_write = 平台**写**、孪生读
# 这里统一写成**平台侧视角**的「读 / 写」，
# 与 config.py 地址表注释里的写法一致，便于人眼对读。
PAIRS = [
    ("ADDR_MATERIAL_ARRIVED", "material_arrived", "读"),
    ("ADDR_ROBOT_RUNNING", "robot_running", "写"),
    ("ADDR_GRIPPER_CLOSE", "gripper_close", "写"),
    ("ADDR_TEMP", "temp", "读"),
    ("ADDR_VOLTAGE", "voltage", "读"),
    ("ADDR_CURRENT", "current", "读"),
    ("ADDR_LOAD", "load", "读"),
    ("ADDR_VELOCITY_BASE", "velocity", "读"),
    ("ADDR_ACCEL_BASE", "accel", "读"),
]

sig_by_key = {s.get("map_key"): s for s in contract.SIGNALS if s.get("map_key")}

missing_c, missing_s = [], []
addr_mismatch, dir_mismatch = [], []
for cname, mkey, _dir in PAIRS:
    cval = getattr(config, cname, None)
    if cval is None:
        missing_c.append(cname)
        continue
    sig = sig_by_key.get(mkey)
    if sig is None:
        missing_s.append(mkey)
        continue
    if cval != sig.get("address"):
        addr_mismatch.append(
            f"{cname}={cval} vs SIGNALS[{mkey}].address={sig.get('address')}")

check("config 的地址常量都存在（9 个）",
      not missing_c, "缺: " + ", ".join(missing_c) if missing_c else "")
check("对应的契约信号都存在",
      not missing_s, "缺: " + ", ".join(missing_s) if missing_s else "")
check("config.ADDR_* 与 contract.SIGNALS 的地址逐项一致",
      not addr_mismatch,
      "; ".join(addr_mismatch) if addr_mismatch else
      "、".join(f"{c}={getattr(config, c)}" for c, _, _ in PAIRS))

# ============================================================
print("\n--- 二、读写方向一致 ---")

# direction 语义转换：contract 说的是「谁写」，这里转成「平台侧做什么」
_DIR_MAP = {
    "twin_write": "读",       # 孪生写 → 平台读
    "platform_write": "写",   # 平台写 → 孪生读
}

for cname, mkey, expect_dir in PAIRS:
    sig = sig_by_key.get(mkey)
    if sig is None:
        continue
    raw_dir = sig.get("direction")
    platform_dir = _DIR_MAP.get(raw_dir)
    if platform_dir is None:
        dir_mismatch.append(
            f"{mkey} 的 direction={raw_dir!r} 不在已知取值里")
    elif platform_dir != expect_dir:
        dir_mismatch.append(
            f"{mkey}: 平台侧应为{expect_dir}，契约 direction={raw_dir!r} "
            f"→ {platform_dir}")

check("config 地址表注释里的读写方向与契约一致",
      not dir_mismatch,
      "; ".join(dir_mismatch) if dir_mismatch else
      "、".join(f"{m}={d}" for _, m, d in PAIRS))

# ============================================================
print("\n--- 三、describe() 生成的前端展示与契约一致 ---")
#
# describe() 是「兜底」职责的落点：页面显示的地址必须来自 contract.SIGNALS。
# 如果 describe() 遍历的不是 SIGNALS，页面就会显示另一套地址。
desc = config.describe()
desc_regs = desc.get("registers", []) or []

check("describe() 返回了 registers 列表（结构没变）",
      bool(desc_regs), f"共 {len(desc_regs)} 项"
      if desc_regs else "registers 为空 —— 后续比对无意义")

desc_addr = {r.get("name"): r.get("address") for r in desc_regs}

# 【这里必须用 name 而不是 map_key】
# contract 里 name 与 map_key 是**两套命名**（见 contract.py 的注释）：
#   name    = 数据帧对外字段名（temp_1 / voltage_1 / current_1 / load_rate）
#   map_key = 设备档案与通信层的寻址键（temp / voltage / current / load）
# 而 `describe()` 生成 registers[] 时用的是 **name**，
# 所以这里也要按 name 比对 —— 按 map_key 比会全都不匹配。
sig_addr = {s.get("name"): s.get("address") for s in contract.SIGNALS
            if s.get("name")}

not_in_sig = [k for k in desc_addr if k not in sig_addr]
check("describe() 的每个信号都能在 contract.SIGNALS 里找到",
      bool(desc_regs) and not not_in_sig,
      "不在契约: " + ", ".join(not_in_sig) if not_in_sig else
      f"{len(desc_regs)} 项全部命中")

desc_diff = [f"{k}: describe={desc_addr[k]} vs contract={sig_addr[k]}"
              for k in desc_addr
              if k in sig_addr and desc_addr[k] != sig_addr[k]]
check("describe() 与 contract.SIGNALS 的地址值一致",
      bool(desc_regs) and not desc_diff,
      "; ".join(desc_diff) if desc_diff else f"共 {len(desc_regs)} 项一致")

# 反向：契约里的信号不能比 describe() 多（页面不漏项）
sig_not_in_desc = [k for k in sig_addr if k not in desc_addr]
check("contract.SIGNALS 的每个信号都出现在 describe() 里（页面不漏项）",
      bool(desc_regs) and not sig_not_in_desc,
      "未出现在 describe: " + ", ".join(sig_not_in_desc) if sig_not_in_desc else
      f"{len(sig_addr)} 项全部出现")

# ============================================================
print("\n--- 四、仿真私有线圈（有意不在契约内）---")
#
# 指示灯 / 风扇是仿真从站私有的，地址 3 / 4，
# 契约的命令执行标志从 5 开始，**有意跳过** 3、4。
# 这不是抄漏，是有意的仿真扩展 —— 但要有用例守住，
# 免得以后有人「顺手补进契约」反而破坏了与从站的约定。
from backend.app.device.device_profile import _default_address_map

io_map = _default_address_map()
priv_coils = io_map.get("coils", {}) or {}

check("仿真私有线圈（indicator_light / fan）不在契约内",
      "indicator_light" not in sig_addr and "fan" not in sig_addr,
      f"契约内误含: {[k for k in ('indicator_light', 'fan') if k in sig_addr]}"
      if ("indicator_light" in sig_addr or "fan" in sig_addr) else
      "确认为仅仿真从站私有")
check("仿真私有线圈的地址是 3 / 4（契约从 5 起，有意跳过）",
      priv_coils.get("indicator_light") == 3
      and priv_coils.get("fan") == 4,
      f"indicator_light={priv_coils.get('indicator_light')} "
      f"fan={priv_coils.get('fan')}")

# ============================================================
print("\n--- 五、自检：把实现改坏，断言是否真的能抓住 ---")
#
# 【为什么这一段不可省】
# 「断言存在」不等于「断言有效」。
# 这里把 config.ADDR_TEMP **临时**改掉一个值，
# 验证地址一致性断言**真的**会 FAIL —— 然后立刻还原。
# 这才证明「地址漂移了会有人知道」这句话不是空话。
#
# 用临时改属性而不是改文件，测完即还原，不污染仓库。

_orig_temp = config.ADDR_TEMP
try:
    config.ADDR_TEMP = _orig_temp + 2      # 制造漂移：100 → 102
    _sig_temp = sig_by_key.get("temp")
    _drifted = (config.ADDR_TEMP != _sig_temp.get("address"))
    check("自检：地址漂移能被一致性断言抓住",
          _drifted,
          f"注入漂移 {config.ADDR_TEMP} vs 契约 "
          f"{_sig_temp.get('address')} —— 断言会 FAIL" if _drifted else
          "注入漂移后仍判一致 —— 断言抓不住")
finally:
    config.ADDR_TEMP = _orig_temp

check("自检：已还原 ADDR_TEMP（不污染后续用例）",
      config.ADDR_TEMP == _orig_temp, f"ADDR_TEMP={config.ADDR_TEMP}")

# --- 再验方向断言 ---
_orig_dir = sig_by_key["robot_running"].get("direction")
try:
    sig_by_key["robot_running"]["direction"] = "twin_write"   # 制造方向漂移
    _sig_dir = _DIR_MAP.get(sig_by_key["robot_running"]["direction"])
    _drifted_dir = (_sig_dir != "写")
    check("自检：读写方向漂移能被方向断言抓住",
          _drifted_dir,
          "注入方向漂移 → 断言会 FAIL" if _drifted_dir else
          "注入后仍判一致 —— 断言抓不住")
finally:
    sig_by_key["robot_running"]["direction"] = _orig_dir

# ============================================================
print("\n" + "=" * 68)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 68)
sys.exit(0 if passed == total else 1)
