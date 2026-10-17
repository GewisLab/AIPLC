"""
地址表一致性校验（Step53-H5 配套）

【为什么需要这个脚本】
地址表在项目里有**两份副本**：
  1. AGENTS.md「一、项目关键事实」下的表格
  2. backend/app/device/config.py 顶部的 docstring

H5 就是因为两边不一致造成的：文档写温压流在 HR 0~5，
代码实际在 HR 100~105（2026-10-16 孪生对接时改的）。
任何人照文档配 Sim IPT 都会读到全 0——
Step46 排查「页面恒为 0.00」时被这个文档诱因坑过。

**光靠纪律不够，必须有机器校验。**
本脚本直接解析两份副本里的数字，与 config 的实际常量三方比对，
不一致就报错退出。放进回归测试里，改错地址立刻被抓住。

运行：
    .venv\\Scripts\\python.exe tools\\check_addr_sync.py
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from backend.app.device import config   # noqa: E402

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def parse_addr_rows(text: str) -> dict:
    """
    从 Markdown 表格里解析出「变量名 -> HR/Coil 地址」。

    只认 HR 与 Coil 两类（项目里只有这两种），
    格式形如 `| temp_1 | **HR 100~101** | 读 | ... |`
    """
    out = {}
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        name = cells[0].replace("*", "").strip()
        addr_cell = cells[1].replace("*", "")
        m = re.search(r"(HR|Coil)\s*(\d+)\s*(?:~\s*(\d+))?", addr_cell)
        if not m:
            continue
        kind, start, end = m.group(1), int(m.group(2)), m.group(3)
        end = int(end) if end else start
        out[name] = (kind, start, end)
    return out


def main() -> int:
    print("=" * 70)
    print("  地址表一致性校验（AGENTS.md ↔ config.py）")
    print("=" * 70)
    print()

    # ---------- 1. config.py 的真实值 ----------
    truth = {
        "material_arrived": ("Coil", config.ADDR_MATERIAL_ARRIVED,
                             config.ADDR_MATERIAL_ARRIVED),
        "robot_running": ("Coil", config.ADDR_ROBOT_RUNNING,
                          config.ADDR_ROBOT_RUNNING),
        "gripper_close": ("Coil", config.ADDR_GRIPPER_CLOSE,
                          config.ADDR_GRIPPER_CLOSE),
        "temp_1": ("HR", config.ADDR_TEMP, config.ADDR_TEMP + 1),
        "voltage_1": ("HR", config.ADDR_VOLTAGE, config.ADDR_VOLTAGE + 1),
        "current_1": ("HR", config.ADDR_CURRENT, config.ADDR_CURRENT + 1),
        "六关节角": ("HR", config.ADDR_JOINT_BASE,
                     config.ADDR_JOINT_BASE + config.JOINT_COUNT * 2 - 1),
    }

    print("【一】config.py 真实值")
    print("-" * 70)
    for name, (kind, s, e) in truth.items():
        print(f"  {name:<18} {kind} {s}~{e}")
    print()

    # ---------- 2. AGENTS.md 的表格 ----------
    agents_path = os.path.join(ROOT, "AGENTS.md")
    with open(agents_path, encoding="utf-8") as f:
        agents_text = f.read()
    agents_addr = parse_addr_rows(agents_text)

    print("【二】AGENTS.md 解析结果")
    print("-" * 70)
    for name, v in agents_addr.items():
        print(f"  {name:<18} {v[0]} {v[1]}~{v[2]}")
    print()

    check("AGENTS.md 解析到地址表", len(agents_addr) >= 7,
          f"解析到 {len(agents_addr)} 条")

    # ---------- 3. 三方比对 ----------
    print("【三】AGENTS.md 与 config.py 比对")
    print("-" * 70)
    for name, expect in truth.items():
        got = agents_addr.get(name)
        if got is None:
            check(f"{name} 在 AGENTS.md 中存在", False, "未找到")
            continue
        ok = got == expect
        check(f"{name} 一致", ok,
              "" if ok else f"文档 {got[0]} {got[1]}~{got[2]}"
                            f" ≠ 代码 {expect[0]} {expect[1]}~{expect[2]}")

    # ---------- 4. config.py docstring ----------
    print()
    print("【四】config.py 顶部 docstring 与常量比对")
    print("-" * 70)
    with open(os.path.abspath(
            config.__file__), encoding="utf-8") as f:
        cfg_text = f.read()
    cfg_doc = parse_addr_rows(cfg_text)

    for name, expect in truth.items():
        got = cfg_doc.get(name)
        if got is None:
            check(f"{name} 在 docstring 中存在", False, "未找到")
            continue
        ok = got == expect
        check(f"{name} docstring 一致", ok,
              "" if ok else f"文档 {got[1]}~{got[2]} "
                            f"≠ 代码 {expect[1]}~{expect[2]}")

    # ---------- 5. 端口与字节序 ----------
    print()
    print("【五】端口与字节序")
    print("-" * 70)
    check("AGENTS.md 含端口 502", "502" in agents_text)
    check("AGENTS.md 提到孪生端口 1502", "1502" in agents_text,
          "（否则会照错端口配孪生）")
    check("AGENTS.md 字节序为 ABCD", "ABCD" in agents_text)
    check("config.BYTE_ORDER 为 ABCD", config.BYTE_ORDER == "ABCD",
          f"实际 {config.BYTE_ORDER}")

    # ---------- 汇总 ----------
    print()
    print("=" * 70)
    passed = sum(1 for _, c in results if c)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    if passed < total:
        print()
        print("⚠️ 地址表两边不一致 —— 任何人照文档配都会读错。")
        print("   请同步 AGENTS.md 表格 与 config.py docstring。")
        return 1
    print("两份副本与代码完全一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())