# -*- coding: utf-8 -*-
"""
把 lite 版的**驱动与反馈逻辑**同步到双文件版（aiplc_pickplace.py）。

【为什么需要这个脚本】
2026-10-27 踩坑两次：
  · 16:05 我只改了 lite 版，忘了双文件版 ⇒ 单文件版（从双文件版生成）也是旧的
  · 16:19 回原点用 MoveJoints 阻塞 + 反馈码写在回原点之后 ⇒ 反馈码发不出去
⇒ 两版的**驱动逻辑必须永远一致**，手工同步不可靠。

【同步内容】
1. `_joints_delta` / `_call_with_timeout` / `J0_SNAPSHOT` / `move_tcp_target`
2. `_move_home`（改用 ReachJoints）
3. 反馈码提前回写 + `fb_written` 标志

【怎么跑】
    .venv/Scripts/python.exe tools/sync_drive_logic.py
    .venv/Scripts/python.exe tools/sync_drive_logic.py --check
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TWIN = ROOT / "docs" / "twin_scripts"
LITE = TWIN / "aiplc_pickplace_lite.py"
DUAL = TWIN / "aiplc_pickplace.py"


def extract_block(src: str, start: str, end: str) -> str:
    i = src.index(start)
    j = src.index(end, i)
    return src[i:j]


def build_dual(lite_text: str, dual_text: str) -> str:
    s = dual_text

    # ---- 1) 驱动块：_joints_delta / _call_with_timeout / J0_SNAPSHOT / move_tcp_target ----
    block = extract_block(lite_text, 'def _joints_delta(mgr, j0):', 'def grab(wp, mount):')
    i = s.index('def move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):')
    j = s.index('def move_tcp_dragframe(mgr, Common, xyz_mm, label):')
    s = s[:i] + block.rstrip() + '\n\n\n' + s[j:]

    # ---- 2) _move_home ----
    # ⚠️【2026-10-27 16:35】必须**先删掉所有旧的 _move_home 顶层定义**，
    #    再插入新的。
    #    原因：`s.index()` 只找**第一个**匹配，而文件里可能有多个
    #    （RobotManager 类里也有同名方法）⇒ 旧逻辑会漏删 ⇒
    #    **每跑一次同步脚本就多插一份** ⇒ 文件从 1415 行涨到 2812 行，
    #    且定义互相覆盖 ⇒ 运行行为错乱。
    mh = extract_block(lite_text, 'def _move_home(mgr, RobotUtil):',
                       '# ==============================================================================\n#  抓取 / 放下')
    MARK = '# ==============================================================================\n#  抓取 / 放下'
    # 反复删：每次删掉一个「def _move_home(mgr, RobotUtil):」到 MARK 之间的块
    while True:
        try:
            i = s.index('def _move_home(mgr, RobotUtil):')
        except ValueError:
            break
        try:
            j = s.index(MARK, i)
        except ValueError:
            # 没有 MARK ⇒ 说明这是文件里最后一个定义，直接删到下一个顶层 def
            m2 = re.search(r'\n(?=\ndef |\n# ={10,})', s[i + 10:])
            if not m2:
                s = s[:i]
                break
            j = i + 10 + m2.start()
        s = s[:i] + s[j:]
    # 再插入新的一份
    i = s.index('def move_tcp_dragframe(mgr, Common, xyz_mm, label):')
    s = s[:i] + mh.rstrip() + '\n\n\n' + s[i:]

    # ---- 3) 反馈码提前回写 ----
    old_fb = """            ok7 = release(wp, drop_target)
            ok8 = _move_home(mgr, RobotUtil)
            ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6 and ok7 and ok8"""
    new_fb = """            ok7 = release(wp, drop_target)
            # ★★ 反馈码必须在「回原点」之前回写（2026-10-27 16:19 实测修正）
            #   之前顺序：release -> 回原点 -> 写反馈码。
            #   回原点用 MoveJoints 会阻塞 ⇒ 一卡住反馈码永远发不出去。
            try:
                fb_val = code if (ok1 and ok2 and ok3 and ok4 and ok5
                                  and ok6 and ok7) else 0
                mb.write_hr(HR_CMD_FEEDBACK, fb_val)
                fb_written = True
                log('  反馈码 <- %d（搬运本体结果）' % fb_val)
                flush_log()
            except Exception as e:
                log('  反馈码写入失败: %s' % str(e).split('\\n')[0][:100])
                flush_log()

            ok8 = _move_home(mgr, RobotUtil)
            if not ok8:
                log('  [!] 回原点未生效（不影响搬运成功判定）')
            ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6 and ok7"""
    # ⚠️ 用**正则**而非固定字符串 —— 两版这处的注释不同
    #    （双文件版有额外说明「⑧ 回原点 —— 官方 PickPlaceForm.py…」），
    #    固定字符串匹配会漏掉（2026-10-27 16:20 踩过）。
    pat = re.compile(
        r"            ok7 = release\(wp, drop_target\)\n"
        r"(?:            #[^\n]*\n)*"
        r"            ok8 = _move_home\(([^)]*)\)\n"
        r"            ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6 "
        r"and ok7 and ok8")
    m = pat.search(s)
    if m:
        home_args = m.group(1)
        rep = new_fb.replace("_move_home(mgr, RobotUtil)",
                             "_move_home(%s)" % home_args)
        s = s[:m.start()] + rep + s[m.end():]
    else:
        print("  [!] 没找到 ok7/ok8 模式 ⇒ 反馈码顺序未改")

    # ---- 4) fb_written 初始化 ----
    old_init = """    after = read_joints(mgr)
    log('  执行后关节角 = %s' % fmt(after))"""
    new_init = """    # 反馈码是否已写过（搬运本体完成后立刻写）
    fb_written = False

    after = read_joints(mgr)
    log('  执行后关节角 = %s' % fmt(after))"""
    if old_init in s:
        s = s.replace(old_init, new_init, 1)

    # ---- 5) 去掉重复写反馈码 ----
    old_dup = """    try:
        mb.write_hr(HR_CMD_FEEDBACK, code if ok else 0)
        log('  反馈码 <- %d' % (code if ok else 0))
    except Exception as e:
        log('  反馈码写入失败: %s' % e)"""
    new_dup = """    # 反馈码已在「回原点之前」写过；这里不重复写（避免覆盖正确值）
    if not fb_written:
        try:
            mb.write_hr(HR_CMD_FEEDBACK, code if ok else 0)
            log('  反馈码 <- %d（兜底写入）' % (code if ok else 0))
        except Exception as e:
            log('  反馈码写入失败: %s' % e)"""
    if old_dup in s:
        s = s.replace(old_dup, new_dup, 1)

    return s


#: 两版必须一致的关键特征
MUST_MATCH = [
    ("ReachJoints 排第一", r"1\) ReachJoints"),
    ("回原点用 ReachJoints", r"ReachJoints\(回原点\)"),
    ("反馈码提前回写", r"反馈码 <- %d（搬运本体结果）"),
    ("fb_written 标志", r"fb_written = False"),
    ("有超时保护", r"_call_with_timeout"),
]


def check(text: str) -> list:
    return [name for name, pat in MUST_MATCH
            if not re.search(pat, text)]


def main() -> int:
    check_only = "--check" in sys.argv
    lite = LITE.read_text(encoding="utf-8")
    dual = DUAL.read_text(encoding="utf-8")

    print("=" * 66)
    print("双文件版 ↔ lite 版 驱动逻辑一致性")
    print("=" * 66)

    miss_l = check(lite)
    miss_d = check(dual)
    for name, pat in MUST_MATCH:
        ok_l = not re.search(pat, lite) is None
        ok_d = not re.search(pat, dual) is None
        print("  %-22s lite=%s dual=%s"
              % (name, "OK" if ok_l else "缺", "OK" if ok_d else "缺"))

    if check_only:
        bad = len(miss_l) + len(miss_d)
        print()
        print("✅ 一致" if not bad else "[X] %d 项不一致" % bad)
        return 0 if not bad else 1

    print()
    print("同步 lite -> dual ...")
    new_dual = build_dual(lite, dual)
    DUAL.write_text(new_dual, encoding="utf-8", newline="\n")

    # 同步后再校验
    miss_after = check(DUAL.read_text(encoding="utf-8"))
    if miss_after:
        print("[X] 同步后仍不一致：%s" % miss_after)
        return 1
    print("[OK] 双文件版已同步，且校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
