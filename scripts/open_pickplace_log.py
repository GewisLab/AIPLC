# -*- coding: utf-8 -*-
r"""
孪生搬运脚本日志查看器 —— 支持实时监视。

【为什么需要】
日志路径 `D:\机器人大赛\pickplace_log.txt` 是**脚本运行时才生成**的。
操作员找不到它时会以为「脚本没跑」或「路径不对」，白白排查半天。
而且脚本是单次执行（跑完就退出），想看结果必须**盯着等**。

【两种用法】
1) 双击 .bat（或 `python open_pickplace_log.py`）→ 打印一次日志后退出
2) `python open_pickplace_log.py --watch` → **持续刷新**，
   脚本跑的时候能实时看到它写到哪一步了
   （脚本里有「即将调用 XXX」这类落盘，能精确定位卡在哪一步）

【编码】
脚本写的是 UTF-8。本工具自动探测（utf-8 → gbk），
所以**不会乱码** —— 与「记事本按 ANSI 打开」不同。

【用法】
    双击 scripts\open_pickplace_log.bat            打印一次
    .venv\Scripts\python.exe scripts\open_pickplace_log.py --watch   实时刷新
"""
from __future__ import annotations

import os
import sys
import time

LOG = r"D:\机器人大赛\pickplace_log.txt"

# 现场操作步骤（文件不存在时提示）
HOWTO = [
    "请在 Sim IPT 里：",
    "  1) 打开场景  CAMData\\Layout\\产线搭建2.hemz",
    "  2) Modbus 面板  127.0.0.1 / 1502 / Slave 00001 / FC 03",
    "  3) 点左下角【开始】",
    "  4) 脚本编辑器里 Ctrl+A -> Delete -> Ctrl+V -> 启动",
    "",
    "跑完再双击本文件就能看到内容。",
]


def read_log():
    """按正确编码读日志，返回 (文本, 编码名)。文件不存在返回 (None, None)。"""
    if not os.path.exists(LOG):
        return None, None
    try:
        raw = open(LOG, "rb").read()
    except Exception:
        return None, None
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


def ensure_file():
    """文件不存在就创建一个 —— 让操作员能直接在记事本里盯着它长出来。"""
    if os.path.exists(LOG):
        return True
    try:
        d = os.path.dirname(LOG)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        open(LOG, "wb").close()
        return True
    except Exception:
        return False


def show_once():
    txt, enc = read_log()
    print("=" * 66)
    print("孪生搬运脚本日志")
    print("=" * 66)
    print("路径: %s" % LOG)
    if txt is None:
        print("状态: 文件不存在（脚本还没跑过）")
        print()
        for ln in HOWTO:
            print(ln)
        print("=" * 66)
        return 1

    print("编码: %s   大小: %d 字节   行数: %d"
          % (enc, os.path.getsize(LOG), len(txt.splitlines())))
    print("-" * 66)
    if txt.strip():
        print(txt)
    else:
        print("(文件是空的 —— 脚本可能刚创建但还没写内容，或写盘失败)")
    print("=" * 66)
    return 0


def watch(interval=1.0):
    """持续刷新日志。"""
    # ⚠️ 必须行缓冲 —— 否则 stdout 走管道时被块缓冲，
    #    实时监视就变成了「跑完才一次性刷出来」，失去意义。
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    print("=" * 66)
    print("孪生搬运脚本日志 · 实时监视（Ctrl+C 退出）")
    print("=" * 66)
    print("路径: %s" % LOG)
    print()
    print("现在去 Sim IPT 里操作，这里会实时显示脚本写到哪一步。")
    print()

    ensure_file()
    last_len = -1
    try:
        while True:
            txt, enc = read_log()
            if txt is None:
                print("[等待日志文件出现...]")
                time.sleep(interval)
                continue

            lines = txt.splitlines()
            cur = len(lines)
            if cur != last_len:
                # 只打新增的行，避免刷屏
                if last_len > 0 and cur > last_len:
                    for ln in lines[last_len:]:
                        print("  " + ln)
                elif last_len <= 0:
                    print("---- 日志内容 ----")
                    for ln in lines:
                        print("  " + ln)
                else:
                    print("---- 日志变化（%d → %d 行）----" % (last_len, cur))
                    for ln in lines:
                        print("  " + ln)
                last_len = cur
            else:
                print("  ... 无变化（%d 行）" % cur)
            time.sleep(interval)
    except KeyboardInterrupt:
        print()
        print("已退出监视。")
    return 0


def main() -> int:
    if "--watch" in sys.argv or "-w" in sys.argv:
        return watch()
    ensure_file()
    rc = show_once()
    # 顺带用记事本打开（操作员可能想在编辑器里看）
    try:
        os.startfile(LOG)
    except Exception:
        pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
