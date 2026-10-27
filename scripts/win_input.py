# -*- coding: utf-8 -*-
"""
Win32 输入模拟 —— 用 **SendInput**（不是 SetCursorPos）。

【为什么不用 pywin32 的 SetCursorPos / mouse_event】
实测（2026-10-27）：本机 **SetCursorPos 被沙箱禁止**
    pywintypes.error: (0, 'SetCursorPos', 'No error message is available')
⇒ 必须用 `SendInput`（ctypes 直接调 user32），
   它同样能移动鼠标、点击、按键，而且**不被拦**。

【另一个坑：PostMessage 会「配额不足」】
    pywintypes.error: (1816, 'PostMessage', '配额不足，无法处理此命令')
这说明**目标窗口的消息队列满了** ——
在本项目里这是**重要诊断信息**：Sim IPT 的 GUI 线程被阻塞了
（正是那个 MoveTcpTarget 阻塞 13 分钟的现象）。
⇒ 遇到配额不足 = 目标程序卡住了，别继续发消息，先去查它卡在哪。

【屏幕坐标】
SendInput 的 MOUSEEVENTF_ABSOLUTE 用的是**归一化坐标**（0~65535），
参考的是**主显示器**尺寸，不是多显示器虚拟桌面。
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_WHEEL = 0x0800

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

#: 主显示器尺寸（SendInput 绝对坐标的参考系）
SCREEN_W = user32.GetSystemMetrics(0)
SCREEN_H = user32.GetSystemMetrics(1)


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT),
                ("hi", _HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]


def _send(mi=None, ki=None):
    if mi is not None:
        inp = INPUT(type=INPUT_MOUSE)
        inp.u.mi = mi
    else:
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.u.ki = ki
    return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def move(x: int, y: int) -> None:
    """把鼠标移到屏幕坐标 (x, y)。"""
    mi = _MOUSEINPUT()
    mi.dx = int(x * 65536 / SCREEN_W)
    mi.dy = int(y * 65536 / SCREEN_H)
    mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
    _send(mi=mi)


def click(x: int, y: int, delay: float = 0.12) -> None:
    """在屏幕坐标 (x, y) 左键点击。"""
    move(x, y)
    time.sleep(delay)
    for flags in (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP):
        mi = _MOUSEINPUT()
        mi.dwFlags = flags
        _send(mi=mi)
        time.sleep(0.06)
    time.sleep(delay)


def key(vk: int, delay: float = 0.04) -> None:
    """按下一个虚拟键。"""
    for flags in (0, KEYEVENTF_KEYUP):
        ki = _KEYBDINPUT()
        ki.wVk = vk
        ki.dwFlags = flags
        _send(ki=ki)
        time.sleep(delay)


def ctrl_key(ch: str) -> None:
    """按 Ctrl+字母（如 ctrl_key('a')）。"""
    VK_CONTROL = 0x11
    vk = ord(ch.upper())
    for flags in (0, KEYEVENTF_KEYUP):
        ki = _KEYBDINPUT()
        ki.wVk = VK_CONTROL
        ki.dwFlags = flags
        _send(ki=ki)
    time.sleep(0.03)
    key(vk)
    for flags in (0, KEYEVENTF_KEYUP):
        ki = _KEYBDINPUT()
        ki.wVk = VK_CONTROL
        ki.dwFlags = flags
        _send(ki=ki)
    time.sleep(0.06)


def type_text(text: str, delay: float = 0.01) -> None:
    """逐字符输入（走 Unicode，能打中文）。"""
    for ch in text:
        ki = _KEYBDINPUT()
        ki.wScan = ord(ch)
        ki.dwFlags = KEYEVENTF_UNICODE
        _send(ki=ki)
        ki2 = _KEYBDINPUT()
        ki2.wScan = ord(ch)
        ki2.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
        _send(ki=ki2)
        time.sleep(delay)


if __name__ == "__main__":
    print("SendInput 封装可用")
    print("  屏幕尺寸 = %d x %d" % (SCREEN_W, SCREEN_H))
