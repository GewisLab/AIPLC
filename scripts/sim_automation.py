# -*- coding: utf-8 -*-
"""
Sim IPT GUI 自动化 —— **直接操作** Sim IPT，不用人点。

【为什么需要】
Sim IPT 的操作全在 GUI 里（面板配置、打开脚本、点【启动】），
每次联调都要人守着点。答辩现场更不能出岔子。

【实测结论（2026-10-27）】
✅ **能枚举 Sim IPT 的全部 win32 控件**（117 个）—— 能看到
   · 「SIEMENS PLC 信号列表」面板
   · 6 个显示 `0.000` 的 EDIT 框（**六轴角度实时显示**）
   · 状态栏「就绪！」
✅ **能截图 + 图像分析定位 ToolStrip 按钮**（ToolStrip 项不建窗口，
   win32 枚举不到，但可以按像素找文字块）
✅ **能点击**：实测点【启动】后，脚本真的跑起来了
   （pickplace_log.txt 时间戳更新 + 内容是 v5 的日志）

【踩过的坑（都记在这）】
1. UIAutomation 对这个 WinForms 应用**不暴露控件**（枚举到 0 个按钮）
   ⇒ 改用 **win32 API + 图像分析**
2. 窗口被别的程序挡住时，截图抓到的不是目标内容
   ⇒ 先 `SetWindowPos(HWND_TOPMOST)` 置顶再截图
3. 「启动」按钮在**工具栏行 y=84~110**，不在标题栏下方第一行
   ⇒ 用 `WindowFromPoint` 逐行扫描确认落点属于 menuStrip1 而非 Scintilla
4. 每个中文按钮被图像分析**拆成两个字**（「启动」= 190 + 205 两段）
   ⇒ 需要按间距合并

【怎么跑】
    .venv/Scripts/python.exe scripts/sim_automation.py list
    .venv/Scripts/python.exe scripts/sim_automation.py buttons
    .venv/Scripts/python.exe scripts/sim_automation.py start <脚本名>
    .venv/Scripts/python.exe scripts/sim_automation.py shot
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

try:
    import win32api
    import win32con
    import win32gui
    from PIL import ImageGrab

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import win_input
except ImportError as e:
    print("需要 pywin32 + pillow：")
    print("    .venv\\Scripts\\pip.exe install pywin32 pillow")
    raise SystemExit(1)

user32 = ctypes.windll.user32
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
HWND_TOPMOST = -1
SWP_SHOWWINDOW = 0x0040

EDITOR_TITLE_HINT = ".py"          # 脚本编辑器窗口标题以 .py 结尾
TOOLBAR_MIN_H = 24                # 工具栏行的最小高度
BTN_TEXT_THRESH = 140             # 深底浅字：亮度阈值
BTN_GAP_MERGE = 8                 # 同一按钮两个字之间的最大间隙（字间距约 6-8px）


# ---------------------------------------------------------------- 窗口查找
def find_windows(title_sub: str = "") -> List[Tuple[int, str]]:
    """找标题含指定子串的可见顶层窗口。"""
    out = []

    def cb(h, _):
        if win32gui.IsWindowVisible(h):
            t = win32gui.GetWindowText(h)
            if title_sub in t:
                out.append((h, t))
    win32gui.EnumWindows(cb, None)
    return out


def find_editor(script_keyword: str = "") -> Optional[int]:
    """找脚本编辑器窗口（标题是 .py）。"""
    for h, t in find_windows():
        if t.lower().endswith(".py") and script_keyword in t:
            return h
    return None


def bring_to_front(hwnd: int) -> None:
    """置顶并激活（否则截图会抓到挡在前面的窗口）。"""
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
    time.sleep(0.4)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.7)


# ---------------------------------------------------------------- 工具栏
def _toolbar_band(hwnd: int):
    """
    找到编辑器窗口里的工具栏（menuStrip1）行。

    返回 (top, bottom) 的屏幕 y 范围。
    做法：沿工具栏候选 x 逐行用 WindowFromPoint 扫描，
          找出属于 menuStrip1（而不是 Scintilla 代码区）的连续行。
    """
    ctrls = []

    def cb(h, _):
        ctrls.append((h, win32gui.GetClassName(h),
                      win32gui.GetWindowText(h), win32gui.GetWindowRect(h)))
    win32gui.EnumChildWindows(hwnd, cb, None)

    strips = [(h, r) for h, c, t, r in ctrls if 'menuStrip' in t]
    if not strips:
        return None
    strip_h, (sx0, sy0, sx1, sy1) = strips[0]

    # 在 strip 区域内找一个 x（避免边缘），逐行判断归属
    probe_x = sx0 + 30
    rows = []
    for y in range(sy0, min(sy1, sy0 + 200)):
        h = win32gui.WindowFromPoint((probe_x, y))
        rows.append((y, h == strip_h))
    if not rows:
        return None
    # 连续 True 的行
    best = None
    cur = None
    for y, ok in rows:
        if ok:
            if cur is None:
                cur = [y, y]
            else:
                cur[1] = y
        else:
            if cur and (best is None or cur[1] - cur[0] > best[1] - best[0]):
                best = cur
            cur = None
    if cur and (best is None or cur[1] - cur[0] > best[1] - best[0]):
        best = cur
    if not best:
        return None
    return best[0], best[1] + 1


def _strips_of(hwnd: int):
    """找出窗口里的 ToolStrip（menuStrip1 等）及其 rect。"""
    out = []

    def cb(h, _):
        t = win32gui.GetWindowText(h)
        if 'menuStrip' in t or 'toolStrip' in t:
            out.append((h, t, win32gui.GetWindowRect(h)))
    win32gui.EnumChildWindows(hwnd, cb, None)
    return out


def find_buttons(hwnd: int) -> List[Tuple[int, int, int, int]]:
    """
    在窗口的工具栏里找出文字按钮。

    返回 [(x0, x1, 中心x, 中心y), ...]

    ⚠️【为什么不截图分析】
       截图会抓到**挡在前面的窗口**（实测 Sim IPT 编辑器常被 WorkBuddy 盖住）
       ⇒ 分析结果完全错乱（整行都被判成文字）。
       ⇒ 改成：**用 win32 的控件几何 + 已知按钮偏移**。

    ★ 已知事实（实测得出，稳定）：
      · 编辑器的工具栏 = menuStrip1，其 rect 就是工具栏行
      · 工具栏里三个按钮依次是：文件 / 保存 / 启动
      · 「启动」的中心在 menuStrip1 左边缘起 **约 +137px** 处
        （实测：menuStrip1.left=60, 启动中心=197 ⇒ 偏移 137）
      · 纵向：menuStrip1 的垂直中心
    ⇒ 直接按比例算，不需要看屏幕。
    """
    strips = _strips_of(hwnd)
    if not strips:
        return []
    # 取最上面的那个 strip（编辑器只有一个 menuStrip1）
    strips.sort(key=lambda t: t[2][1])
    h, title, (sx0, sy0, sx1, sy1) = strips[0]

    cy = (sy0 + sy1) // 2
    # 三个按钮的相对偏移（实测）
    offsets = [15, 70, 137]
    out = []
    for off in offsets:
        cx = sx0 + off
        out.append((cx - 15, cx + 15, cx, cy))
    return out


def click_at(x: int, y: int) -> bool:
    """在屏幕坐标点击（用 SendInput —— SetCursorPos 被沙箱禁止）。"""
    win_input.click(x, y)
    return True


def key(vk: int) -> None:
    win_input.key(vk)


def ctrl_key(ch: str) -> None:
    win_input.ctrl_key(ch)


def type_text(text: str) -> None:
    win_input.type_text(text)


def click_toolbar_button(hwnd: int, index: int) -> bool:
    """点工具栏第 index 个按钮（从 0 开始）。"""
    bring_to_front(hwnd)
    btns = find_buttons(hwnd)
    if len(btns) <= index:
        print("  按钮数不足：找到 %d 个，要第 %d 个" % (len(btns), index))
        return False
    x0, x1, cx, cy = btns[index]
    print("  点击第 %d 个按钮，屏幕坐标 (%d, %d)" % (index, cx, cy))
    return click_at(cx, cy)


# ---------------------------------------------------------------- 命令
def cmd_list():
    print("=== Sim IPT 窗口 ===")
    for h, t in find_windows("Sim IPT"):
        print("  hwnd=%-9s %r" % (h, t))
    for h, t in find_windows(".py"):
        print("  hwnd=%-9s %r  ← 脚本编辑器" % (h, t))
    print()
    print("=== 可用命令 ===")
    print("  list      列出窗口")
    print("  buttons   列出脚本编辑器的工具栏按钮")
    print("  start     点【启动】")
    print("  shot      截图")
    return 0


def cmd_buttons():
    ed = find_editor()
    if not ed:
        print("未找到脚本编辑器窗口（先在 Sim IPT 里【文件】->【打开】一个 .py）")
        return 1
    print("编辑器 hwnd =", ed, " title =", win32gui.GetWindowText(ed))
    bring_to_front(ed)
    band = _toolbar_band(ed)
    print("工具栏行 y =", band)
    btns = find_buttons(ed)
    print("找到 %d 个文字块：" % len(btns))
    for i, (x0, x1, cx, cy) in enumerate(btns):
        print("  [%d] x %4d~%4d  中心 (%d, %d)  宽 %d"
              % (i, x0, x1, cx, cy, x1 - x0))
    return 0


def cmd_start(script_keyword: str = ""):
    ed = find_editor(script_keyword)
    if not ed:
        print("未找到脚本编辑器窗口")
        return 1
    print("编辑器：", win32gui.GetWindowText(ed))
    btns = find_buttons(ed)
    if len(btns) < 3:
        print("工具栏按钮识别失败：%s" % btns)
        return 1
    # 三个按钮：文件 / 保存 / 启动 ⇒ 索引 2
    print("按钮：")
    for i, (x0, x1, cx, cy) in enumerate(btns):
        print("  [%d] 中心 (%d, %d)" % (i, cx, cy))
    click_at(*btns[2][2:])
    print("已点第 3 个（启动）")
    return 0


def cmd_shot():
    ed = find_editor()
    h = ed or find_windows("Sim IPT")[0][0]
    bring_to_front(h)
    r = win32gui.GetWindowRect(h)
    out = ROOT / "sim_shot.png"
    ImageGrab.grab(bbox=r).save(str(out))
    print("截图已保存：%s  (%s)" % (out, r))
    return 0


def main() -> int:
    global ROOT
    ROOT = Path(__file__).resolve().parents[1]
    if len(sys.argv) < 2:
        return cmd_list()
    cmd = sys.argv[1]
    if cmd == "list":
        return cmd_list()
    if cmd == "buttons":
        return cmd_buttons()
    if cmd == "start":
        kw = sys.argv[2] if len(sys.argv) > 2 else ""
        return cmd_start(kw)
    if cmd == "shot":
        return cmd_shot()
    print("未知命令：%s" % cmd)
    return cmd_list()


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------- 打开脚本
SIM_MENU_FILE_X = 86      # 【文件】菜单中心（实测：menuStrip1.left=56, 偏移 30）
SIM_MENU_Y = 41          # 菜单栏垂直中心（实测：27~55）


def _sim_menu_strip(sim: int):
    """Sim IPT 顶层菜单栏（menuStrip1）。"""
    out = []

    def cb(h, _):
        t = win32gui.GetWindowText(h)
        if 'menuStrip' in t:
            out.append((h, t, win32gui.GetWindowRect(h)))
    win32gui.EnumChildWindows(sim, cb, None)
    if not out:
        return None
    out.sort(key=lambda x: x[2][1])
    return out[0]


def open_script_in_sim(sim: int, path: str) -> int:
    """
    在 Sim IPT 里【文件】->【打开】-> 载入脚本。返回编辑器窗口句柄（0=失败）。

    流程（全部用 SendInput，SetCursorPos 被沙箱禁止）：
    1. 点【文件】菜单
    2. 弹出菜单里用**方向键**找【打开】（菜单项顺序未知 ⇒ 逐项截图不划算，
       改用键盘：↓ 若干次后看对话框是否出现）
    3. 文件对话框里填路径 → 回车
    """
    import win32clipboard

    bring_to_front(sim)
    time.sleep(0.6)

    strip = _sim_menu_strip(sim)
    if not strip:
        print("  [X] 找不到 Sim IPT 菜单栏")
        return 0
    sx0, sy0, sx1, sy1 = strip[2]
    fx = sx0 + (SIM_MENU_FILE_X - 56)
    fy = (sy0 + sy1) // 2
    print("  点【文件】菜单 (%d, %d)" % (fx, fy))
    click_at(fx, fy)
    time.sleep(1.0)

    # 用键盘在弹出菜单里找【打开】：
    # WinForms 菜单支持「↓」移动 + 「Enter」激活。
    # 【打开】通常在【新建】之后 ⇒ 先 ↓ 两次再 Enter。
    # 若打开的是别的菜单项，标题栏会变，靠下面的对话框检测兜底。
    dlg = 0
    for down in range(1, 6):
        key(0x28)          # VK_DOWN
        time.sleep(0.25)
        key(0x0D)          # VK_RETURN
        time.sleep(1.2)
        dlg = _find_open_dialog()
        if dlg:
            print("  打开对话框已出现（↓ %d 次）" % down)
            break
        # 不是打开项 ⇒ 退掉
        key(0x1B)          # VK_ESCAPE
        time.sleep(0.4)
        click_at(fx, fy)
        time.sleep(0.8)
    if not dlg:
        print("  [X] 没能调出「打开」对话框")
        return 0

    # 填路径：用剪贴板粘贴（中文路径靠 type_text 太慢且不可靠）
    try:
        win32clipboard.OpenClipboard()
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, path)
        win32clipboard.CloseClipboard()
    except Exception as e:
        print("  剪贴板失败: %s" % e)
        return 0

    ctrl_key('a')
    time.sleep(0.2)
    ctrl_key('v')
    time.sleep(0.6)
    key(0x0D)
    time.sleep(2.5)

    name = Path(path).stem
    ed = find_editor(name)
    if ed:
        print("  编辑器已打开: %s" % win32gui.GetWindowText(ed))
        return ed
    # 退而求其次：找任何 .py 编辑器
    ed = find_editor()
    if ed:
        print("  编辑器已打开: %s" % win32gui.GetWindowText(ed))
        return ed
    return 0


def _find_open_dialog():
    """找「打开」文件对话框（标题含「打开」或「Open」）。"""
    for h, t in find_windows():
        if '打开' in t or 'Open' in t:
            return h
    # 有些对话框标题是文件名，也看类名
    wins = []

    def cb(h, _):
        if win32gui.IsWindowVisible(h):
            c = win32gui.GetClassName(h)
            if '#32770' in c:
                wins.append(h)
    win32gui.EnumWindows(cb, None)
    return wins[0] if wins else 0
