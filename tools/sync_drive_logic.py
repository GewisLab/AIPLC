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


def _with_header(text: str) -> str:
    """加双文件版的说明头。"""
    _m2 = '# -*- coding: utf-8 -*-'
    return (_m2 + '\n# ★★ 双文件版（自包含）—— 与 lite 版逻辑完全一致\n'
            '#   ★ 由 tools/sync_drive_logic.py 从 lite 版生成，**不要手改**\n'
            '#   （历史上手改过，导致 move_tcp_dragframe 有 10 份重复定义）'
            + text[len(_m2):])


def build_dual(lite_text: str, dual_text: str) -> str:
    """
    ★★ 2026-10-27 18:05：**完全从 lite 版重新生成**，不再打补丁。

    【为什么改成重新生成】
    历史上手改双文件版，导致：
      · `move_tcp_dragframe` 有 **10 份重复定义**
      · `_move_home` 有 6 份、`move_tcp_target` 有 10 份
    ⇒ 后面的定义覆盖前面的 ⇒ 实际执行的是**旧逻辑**
    ⇒ 症状：双文件版跑出来的结果与 lite 版不一致
       （工件 calls 为空、关节角停在放置位）
    ⇒ 补丁式同步无法保证干净 ⇒ 直接由 lite 版生成。
    """
    # ---- 内联 Modbus 客户端（从 mbmini.py 摘出）----
    # ⚠️【2026-10-27 18:25】**先看 lite 版是不是已经内联了**。
    #   lite 版曾被我用「生成 v11lite」的脚本污染 ⇒ 自己也内联了一份。
    #   ⇒ 若 lite 已内联，双文件版**直接用 lite**（不要再拼），
    #     否则 ModbusClient 会变成两份。
    mb_path = TWIN / "mbmini.py"
    if 'class ModbusClient' in lite_text:
        return _with_header(lite_text)
    if mb_path.exists():
        mb = mb_path.read_text(encoding="utf-8")
        if "# ---- 功能码 ----" in mb:
            mb_block = mb.split("# ---- 功能码 ----", 1)[1].rstrip()
            s = lite_text
            s = re.sub(r"\n# 让同目录的 mbmini\.py[^\n]*\n[^\n]*\n\s*import mbmini\n",
                       "\n", s)
            s = s.replace("import mbmini\n", "")
            s = re.sub(r"\n# 让同目录的 mbmini\.py[^\n]*\n[^\n]*\n", "\n", s)
            _mk = ('# ==============================================================================\n'
                   '#  场景访问')
            # ⚠️【2026-10-27 18:22】**先删掉已有的内联块**，再插新的。
            #   否则 lite 版已内联 + 这里再拼一份 ⇒ ModbusClient **两份**
            #   ⇒ 后者覆盖前者（行为不确定）。
            _INL = ('# ==============================================================================\n'
                    '#  内联 Modbus 客户端（从 mbmini.py 摘出，单文件自包含）\n'
                    '# ==============================================================================\n')
            while _INL in s:
                _a = s.index(_INL)
                _b = s.index(_mk, _a)
                s = s[:_a] + s[_b:]
            if _mk in s:
                s = s.replace(_mk, _INL + mb_block + '\n\n\n' + _mk, 1)
            _m2 = '# -*- coding: utf-8 -*-'
            s = (_m2 + '\n# ★★ 双文件版（自包含）—— 与 lite 版逻辑完全一致\n'
                 '#   ★ 由 tools/sync_drive_logic.py 从 lite 版生成，**不要手改**\n'
                 '#   （历史上手改过，导致 move_tcp_dragframe 有 10 份重复定义）'
                 + s[len(_m2):])
            return s

    s = dual_text

    # ---- 1) 驱动块：_joints_delta / _call_with_timeout / J0_SNAPSHOT / move_tcp_target ----
    block = extract_block(lite_text, 'def _joints_delta(mgr, j0):', 'def grab(wp, mount):')
    i = s.index('def move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):')
    j = s.index('def move_tcp_dragframe(mgr, Common, xyz_mm, label):')
    s = s[:i] + block.rstrip() + '\n\n\n' + s[j:]

    # ---- 1b) reach_joints_interp（插值函数）----
    # ⚠️【2026-10-27 17:52】同样要**先删所有旧的再插**，
    #    否则每跑一次同步就多一份（双文件版曾出现 2 个定义，
    #    后者覆盖前者 ⇒ 回原点没走到插值 ⇒ 关节角停在放置位）。
    if 'def reach_joints_interp(mgr, RobotUtil, j_target, label):' in s:
        _ip = extract_block(lite_text,
                            'def reach_joints_interp(mgr, RobotUtil, j_target, label):',
                            'def move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):')
        while True:
            try:
                _i = s.index('def reach_joints_interp(mgr, RobotUtil, j_target, label):')
            except ValueError:
                break
            _m = re.search(r'\n(?=\ndef |\n# ={10,})', s[_i + 10:])
            if not _m:
                s = s[:_i]
                break
            _j = _i + 10 + _m.start()
            s = s[:_i] + s[_j:]
        _anchor = 'def move_tcp_target(mgr, RobotUtil, cal, xyz_mm, label):'
        _ai = s.index(_anchor)
        s = s[:_ai] + _ip.rstrip() + '\n\n\n' + s[_ai:]

    # ---- 1c) 插值相关常量（INTERP_* / SKIP_INTERP_SLEEP）----
    # ⚠️【2026-10-27 18:00】双文件版曾报
    #    `NameError: name 'INTERP_MIN_DEG' is not defined`
    #    —— 因为同步脚本只同步了**函数**，没同步**常量**。
    consts = []
    for cname in ('SKIP_INTERP_SLEEP', 'INTERP_STEPS',
                  'INTERP_STEP_SLEEP', 'INTERP_MIN_DEG'):
        m = re.search(r'^(%s\s*=.*)$' % cname, lite_text, re.M)
        if m:
            consts.append(m.group(1))
    if consts:
        block_c = '\n'.join(consts) + '\n'
        # 删掉双文件版里已有的同名常量
        for cname in ('SKIP_INTERP_SLEEP', 'INTERP_STEPS',
                      'INTERP_STEP_SLEEP', 'INTERP_MIN_DEG'):
            s = re.sub(r'^%s\s*=.*\n' % cname, '', s, flags=re.M)
        # 插到 MOVE_SETTLE 之前
        _mi = s.index('MOVE_SETTLE =')
        _ml = s.rfind('\n', 0, _mi)
        s = s[:_ml + 1] + block_c + '\n' + s[_ml + 1:]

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
    # ★ 2026-10-27 17:50：候选首项改成「自建插值」了
    #   （ReachJoints 瞬时到位 ⇒ 六步 1 秒 ⇒ 肉眼看不见）
    # ★ 2026-10-27 21:45：候选首项改成「混合轨迹(LIN/PTP)」
    ("混合轨迹(LIN/PTP)", r"ReachJoints\(LIN 直线\)"),
    ("有笛卡尔直线实现", r"def move_tcp_lin"),
    ("有 LIN 轨迹规划", r"def _traj_frames_lin"),
    ("有 PTP 轨迹规划", r"def _traj_frames_ptp"),
    ("有插值函数", r"def reach_joints_interp"),
    # ★ 2026-10-27 21:30：插值常量改名 TRAJ_*（轨迹优化后）
    ("有插值常量", r"TRAJ_MIN_MOVE_DEG\s*="),
    ("有插值步数", r"TRAJ_MAX_DEG_PER_FRAME\s*="),
    ("有轨迹规划器", r"def _traj_frames"),
    ("回原点用 ReachJoints", r"ReachJoints\(回原点\)"),
    ("反馈码提前回写", r"反馈码 <- %d（搬运本体结果）"),
    ("fb_written 标志", r"fb_written = False"),
    ("有超时保护", r"_call_with_timeout"),
]


def check(text: str) -> list:
    return [name for name, pat in MUST_MATCH
            if not re.search(pat, text)]


#: 必须**唯一**的顶层函数（历史上手改导致过 10 份重复定义）
UNIQUE_FUNCS = ('move_tcp_target', 'move_tcp_dragframe', '_move_home',
                'reach_joints_interp', 'main', 'release', 'grab',
                'build_tcp_target', 'read_joints', 'calibrate_tcp',
                'ModbusClient', 'ModbusError')


def dup_defs(text: str) -> list:
    """返回重复定义的函数名列表。"""
    bad = []
    for fn in UNIQUE_FUNCS:
        n = len(re.findall(r'^def %s\(' % fn, text, re.M))
        if n > 1:
            bad.append('%s(%d 个)' % (fn, n))
    return bad


def main() -> int:
    check_only = "--check" in sys.argv
    lite = LITE.read_text(encoding="utf-8")
    dual = DUAL.read_text(encoding="utf-8")

    print("=" * 66)
    print("双文件版 ↔ lite 版 驱动逻辑一致性")
    print("=" * 66)

    dup_l = dup_defs(lite)
    dup_d = dup_defs(dual)
    for nm, dl, dd in (('lite', dup_l, dup_d),):
        pass
    print("  重复定义检查：lite=%s  dual=%s"
          % (dup_l if dup_l else '无', dup_d if dup_d else '无'))
    if dup_l or dup_d:
        print("  [X] 有重复定义 ⇒ 后者覆盖前者 ⇒ 行为不确定")
        if not check_only:
            print("  ⇒ 将从 lite 版重新生成 dual")
        dup_ok = False
    else:
        dup_ok = True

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
