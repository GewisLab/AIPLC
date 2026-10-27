# -*- coding: utf-8 -*-
"""
用**自动化**在 Sim IPT 里打开一个脚本并点【启动】（不用人点）。

【为什么需要】
Sim IPT 的脚本编辑器：【文件】→【打开】→ 选文件 →【启动】。
手工做要 4 次操作，联调时每次都要人守着。
现在已实测能直接操作界面（见 sim_automation.py），于是这一步可以自动化。

【怎么用】
    .venv/Scripts/python.exe scripts/run_in_sim.py probe_drive2
    .venv/Scripts/python.exe scripts/run_in_sim.py aiplc_pickplace_v5
    .venv/Scripts/python.exe scripts/run_in_sim.py --list

【流程】
1. 找 Sim IPT 主窗口
2. 点它的【文件】菜单 → 【打开】
3. 在「打开」对话框里填入脚本路径 → 回车
4. 找到新出现的脚本编辑器窗口
5. 点它的【启动】
6. 等脚本的输出文件出现并稳定

【踩过的坑】
· Sim IPT 的菜单是 WinForms ToolStrip，win32 枚举不到菜单项
  ⇒ 用**几何 + 已知偏移**定位（实测有效）
· 编辑器窗口被别的程序盖住时，截图分析会错乱
  ⇒ 一律用**控件几何**，不截图
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import win32con
import win32gui
import win32api
import ctypes

import sim_automation as sa

ROOT = Path(__file__).resolve().parents[1]
PYCMD = Path(r"D:\机器人大赛\Sim IPT\Sim IPT\PyCommand")

user32 = ctypes.windll.user32


def _find_sim():
    for h, t in sa.find_windows("Sim IPT"):
        return h
    return None


def open_script(sim: int, path: Path) -> int:
    """点【文件】→【打开】，填路径，回车。返回编辑器窗口句柄。"""
    sa.bring_to_front(sim)
    time.sleep(0.5)

    # 【文件】菜单在 menuStrip1 的第一个位置
    # 实测：Sim IPT 的 menuStrip1 rect = (56,27,1707,55)
    #       「文件」在其左端附近
    strips = []
    def cb(h, _):
        t = win32gui.GetWindowText(h)
        if 'menuStrip' in t:
            strips.append((h, t, win32gui.GetWindowRect(h)))
    win32gui.EnumChildWindows(sim, cb, None)
    if not strips:
        print("  [X] 找不到 menuStrip1")
        return 0
    strips.sort(key=lambda x: x[2][1])
    h, title, (sx0, sy0, sx1, sy1) = strips[0]
    # 菜单栏第一项「文件」≈ 左端 + 30
    fx = sx0 + 30
    fy = (sy0 + sy1) // 2
    print("  点【文件】菜单 (%d, %d)" % (fx, fy))
    sa.click_at(fx, fy)
    time.sleep(0.8)

    # 弹出菜单里找「打开」—— 用键盘更稳：按「O」或下箭头+回车
    # WinForms 菜单支持首字母快捷键；中文菜单不确定 ⇒ 用方向键
    # 保守做法：直接用【文件】菜单后按「↓」到第一项（通常是「打开」或「新建」）
    # ⇒ 改为：发送 Alt+O 无效… 用剪贴板+文件对话框不可靠
    # ⇒ 最稳：菜单弹出后，用截图找「打开」文字 → 点击
    # 但截图可能抓到遮挡窗口 ⇒ 改用键盘导航 + 回车
    print("  菜单已弹出，用键盘导航…")
    win32api.keybd_event(win32con.VK_DOWN, 0, 0, 0)
    win32api.keybd_event(win32con.VK_DOWN, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.3)
    win32api.keybd_event(win32con.VK_RETURN, 0, 0, 0)
    win32api.keybd_event(win32con.VK_RETURN, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(1.5)

    # 「打开」对话框
    dlg = None
    for _ in range(20):
        for hh, tt in sa.find_windows("打开"):
            dlg = hh
            break
        if dlg:
            break
        time.sleep(0.4)
    if not dlg:
        # 退回到所有可见窗口找
        for hh in []:
            pass
        wins = []

        def cb2(h, _):
            if win32gui.IsWindowVisible(h):
                wins.append((h, win32gui.GetWindowText(h)))
        win32gui.EnumWindows(cb2, None)
        print("  当前可见窗口：")
        for h, t in wins:
            print("    %-9s %r" % (h, t))
        print("  [X] 没找到「打开」对话框")
        return 0

    print("  找到「打开」对话框 hwnd=%d" % dlg)
    sa.bring_to_front(dlg)
    time.sleep(0.4)

    # 在文件名框里填路径
    path_str = str(path)
    # 焦点应该在文件名框，直接输入
    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(ord('A'), 0, 0, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.2)

    # 逐字符输入中文路径不行（IME）⇒ 用剪贴板粘贴
    user32.SetClipboardData = user32.SetClipboardData  # noqa
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, path_str)
        win32clipboard.CloseClipboard()
    except Exception as e:
        print("  剪贴板失败: %s" % e)
        return 0

    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(ord('V'), 0, 0, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.5)
    win32api.keybd_event(win32con.VK_RETURN, 0, 0, 0)
    win32api.keybd_event(win32con.VK_RETURN, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(2.0)

    # 找新的编辑器窗口
    ed = sa.find_editor(path.stem)
    return ed or 0


def main() -> int:
    if "--list" in sys.argv:
        print("PyCommand 目录内容：")
        for p in sorted(PYCMD.glob("*.py")):
            print("  %s" % p.name)
        return 0

    if len(sys.argv) < 2:
        print("用法：run_in_sim.py <脚本名>")
        return 1

    name = sys.argv[1]
    path = PYCMD / (name if name.endswith(".py") else name + ".py")
    if not path.exists():
        print("[X] 文件不存在：%s" % path)
        print("    现有：")
        for p in sorted(PYCMD.glob("*.py")):
            print("      %s" % p.name)
        return 1

    print("=" * 62)
    print("在 Sim IPT 里打开并运行：%s" % path.name)
    print("=" * 62)

    sim = _find_sim()
    if not sim:
        print("[X] Sim IPT 没运行")
        return 1
    print("Sim IPT hwnd =", sim)

    ed = open_script(sim, path)
    if not ed:
        print("[X] 打开失败")
        return 1
    print("编辑器：%s" % win32gui.GetWindowText(ed))

    # 点【启动】
    sa.bring_to_front(ed)
    btns = sa.find_buttons(ed)
    if len(btns) < 3:
        print("[X] 找不到【启动】按钮")
        return 1
    print("点【启动】(%d, %d)" % (btns[2][2], btns[2][3]))
    sa.click_at(btns[2][2], btns[2][3])
    print("已点击 ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
