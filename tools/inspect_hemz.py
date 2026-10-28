# -*- coding: utf-8 -*-
"""
离线解析 Sim IPT 的场景文件（`.hemz`），**不需要启动 Sim IPT**。

【为什么需要】
探针要在 Sim IPT 里跑，而很多结构问题（"工具头到底挂在哪"）
可以**离线**从场景文件里查出来 ⇒ 省一轮「发布→跑→读日志」。

【格式】
`.hemz` = zip 套 zip：
  外层 zip 里有一个同名 `.hemz` + 一张 `picture.bmp`（缩略图）
  内层是 **.NET BinaryFormatter 序列化**的二进制流
  ⇒ 但**不需要完整反序列化**：
    所有 part 的 `partName` / `nameList` / `childList` / `parent`
    都是**明文字符串**（UTF-8）⇒ 直接 grep 就能拿到结构。

【用法】
    .venv/Scripts/python.exe tools/inspect_hemz.py                     # 列出所有 .hemz
    .venv/Scripts/python.exe tools/inspect_hemz.py --file "D:\\机器人大赛\\产线搭建2.hemz"
    .venv/Scripts/python.exe tools/inspect_hemz.py --tree              # 打印层级
    .venv/Scripts/python.exe tools/inspect_hemz.py --find 平口夹爪      # 搜名字
"""
from __future__ import annotations

import argparse
import io
import re
import sys
import zipfile
from pathlib import Path

#: 场景里常见的顶层 part 名（World 的 nameList）
#: 用于识别「某个 part 的 nameList 段」
_FIELD_MARKERS = (
    b'partName', b'nameList', b'nameSet', b'childList', b'childDict',
    b'parent', b'model', b'position', b'partType', b'objectType',
    b'FullPartName', b'PartId', b'Parent', b'Model',
)

#: 中文字符串的判定：UTF-8 3 字节序列，且码点在 CJK 区
_CJK = re.compile(r'[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]')


def find_scenes(root: str | Path) -> list[Path]:
    """列出所有 .hemz。"""
    p = Path(root)
    if p.is_file():
        return [p]
    return sorted(p.rglob('*.hemz'))


def inner_bytes(hemz: Path) -> bytes:
    """取 .hemz 内层的二进制流。"""
    with zipfile.ZipFile(hemz) as z:
        for name in z.namelist():
            if name.lower().endswith('.hemz'):
                return z.read(name)
        # 兜底：取最大的那个条目
        items = [(i.file_size, z.read(i)) for i in z.infolist()]
        if items:
            items.sort(key=lambda x: -x[0])
            return items[0][1]
    return b''


def extract_strings(seg: bytes, min_len: int = 2) -> list[str]:
    """从二进制段里抽出所有「可读字符串」（ASCII + UTF-8 中文）。

    ★ 过滤：单字符 ASCII 是二进制噪声（几何数据、长度前缀）⇒ 丢弃。
      保留：≥2 字符的 ASCII，或含 CJK 字符的串。
    """
    out: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(seg)
    while i < n:
        b = seg[i]
        if 0x20 <= b < 0x7F:
            cur.append(chr(b))
            i += 1
            continue
        ch = None
        if b >= 0x80:
            for ln in (3, 2):
                try:
                    cand = seg[i:i + ln].decode('utf-8')
                except Exception:
                    continue
                if len(cand) == ln and _CJK.search(cand):
                    ch = cand
                    break
        if ch is not None:
            cur.append(ch)
            i += len(ch.encode('utf-8'))
            continue
        # 断点
        if cur:
            s = ''.join(cur)
            if _keep(s, min_len):
                out.append(s)
            cur = []
        i += 1
    if cur:
        s = ''.join(cur)
        if _keep(s, min_len):
            out.append(s)
    return out


def _keep(s: str, min_len: int) -> bool:
    """判断一个串是否是真名字（而非二进制噪声）。"""
    if len(s) < min_len:
        return False
    # 含中文 ⇒ 一定是真名字
    if _CJK.search(s):
        return True
    # 纯 ASCII：要求有字母，且不是 GUID 片段
    if not re.search(r'[A-Za-z]', s):
        return False
    if re.fullmatch(r'[0-9a-f]{32}', s):
        return False
    if s.startswith('System.') or 'Generic' in s:
        return False
    return True


def find_name_positions(data: bytes, name: str) -> list[int]:
    """返回名字在二进制里出现的所有偏移。"""
    b = name.encode('utf-8')
    pos = []
    s = 0
    while True:
        i = data.find(b, s)
        if i < 0:
            break
        pos.append(i)
        s = i + 1
    return pos


def context_strings(data: bytes, at: int, before: int = 500,
                    after: int = 500) -> list[str]:
    seg = data[max(0, at - before):at + after]
    return extract_strings(seg)


def report_scene(path: Path, find: str | None, show_tree: bool) -> int:
    print("=" * 78)
    print("场景文件: %s  (%.1f MB)" % (path, path.stat().st_size / 1048576.0))
    print("=" * 78)
    try:
        data = inner_bytes(path)
    except Exception as e:
        print("!! 读取失败: %s" % e)
        return 1
    print("内层二进制: %.1f MB" % (len(data) / 1048576.0))
    print()

    if find:
        print("--- 搜索 '%s' ---" % find)
        pos = find_name_positions(data, find)
        print("出现 %d 次，位置: %s" % (len(pos), pos[:12]))
        for i in pos[:4]:
            ctx = context_strings(data, i)
            # 打印前后各若干条有信息量的
            print()
            print("  @%d 上下文（部分）:" % i)
            for s in ctx:
                if (len(s) > 2 and not s.startswith('System.')
                        and not s.startswith('Lab3dCore')
                        and 'HashSet' not in s and 'Generic' not in s):
                    print("     %r" % s)
        print()
        return 0

    # ---- 概览：World 的 nameList（场景顶层）----
    print("--- 场景顶层（World.nameList）---")
    # World 的 nameList 在文件头附近：找 'nameList' 后的字符串列表
    tops: list[str] = []
    i = data.find(b'nameList')
    if i >= 0:
        chunk = data[i:i + 1200]
        for s in extract_strings(chunk, 1):
            if s.startswith('System.') or 'Generic' in s:
                continue
            if s.startswith('List`') or s.startswith('HashSet'):
                continue
            if s in ('nameList', 'nameSet'):
                continue
            if s in tops:
                continue
            tops.append(s)
    print("  " + ', '.join(tops[:40]))
    print()

    if show_tree:
        print("--- 各 part 的 nameList（层级线索）---")
        # 找所有 nameList 段，把紧随其后的字符串当作该 part 的子节点名单
        idx = 0
        segs = 0
        while True:
            i = data.find(b'nameList', idx)
            if i < 0:
                break
            idx = i + 8
            chunk = data[i:i + 900]
            strs = [s for s in extract_strings(chunk, 1)
                    if not s.startswith('System.')
                    and 'Generic' not in s
                    and not s.startswith('List`')
                    and not s.startswith('HashSet')]
            if len(strs) >= 3:
                segs += 1
                if segs > 14:
                    break
                print("  @%-10d %s" % (i, ', '.join(strs[:24])))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--file', default=None, help='指定 .hemz 路径')
    ap.add_argument('--root', default=r'D:\机器人大赛', help='搜索目录')
    ap.add_argument('--find', default=None, help='搜索某个名字')
    ap.add_argument('--tree', action='store_true', help='打印层级线索')
    args = ap.parse_args()

    if args.file:
        files = [Path(args.file)]
    else:
        files = find_scenes(args.root)
        if not files:
            print("[X] 在 %s 下没找到 .hemz" % args.root)
            return 1
        print("找到 %d 个场景文件:" % len(files))
        for f in files:
            print("   %s  (%.1f MB)" % (f, f.stat().st_size / 1048576.0))
        print()

    if args.find:
        # 只对包含该名字的文件报告
        for f in files:
            try:
                data = inner_bytes(f)
            except Exception:
                continue
            if args.find.encode('utf-8') in data:
                report_scene(f, args.find, args.tree)
        return 0

    for f in files:
        report_scene(f, args.find, args.tree)
    return 0


if __name__ == '__main__':
    sys.exit(main())
