# -*- coding: utf-8 -*-
"""
把 scripts/ 下的 .bat 文件统一转成 **GBK（ANSI 代码页）** 编码。

【为什么需要】
2026-10-27 用户双击 `copy_probe_drive.bat`，弹出一屏乱码：
    '鏄撳叿閫夌嫨' 不是内部或外部命令，也不是可运行的程序
    D:\new-ai-robot-competition\scripts>鍚戣鍙栦换鏌...
原因：**系统 ANSI 代码页是 gb2312**，而我写的 .bat 是 **UTF-8 无 BOM**。
      cmd.exe 按 GBK 读 UTF-8 字节 ⇒ 中文变成乱码 ⇒ 被当成命令行执行。

⚠️ 这不只是「显示乱码」—— 乱码里的字节会被 cmd 解析成**命令名**，
   于是执行了一堆 `xxx 不是内部或外部命令`，**真正要执行的命令全被跳过**。
   ⇒ 脚本看起来"跑了"，其实一步没做成。

【规则】
  .bat 文件含中文 ⇒ 必须存成 **GBK**（= 系统 ANSI 代码页）
  .bat 文件纯英文 ⇒ UTF-8 / ASCII 都行
  ⇒ 统一策略：**所有 .bat 都转成 GBK**（含纯英文的也无妨）

【幂等】已��是 GBK 的文件，转一遍不会变坏（GBK→GBK 是恒等的）。

【怎么跑】
    .venv/Scripts/python.exe tools/fix_bat_encoding.py
    .venv/Scripts/python.exe tools/fix_bat_encoding.py --check
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

# Windows 中文版代码页
GBK = "gbk"
UTF8 = "utf-8"


def looks_gbk(data: bytes) -> bool:
    """
    判断这份字节是不是 GBK。

    ★ 判据只能是「**能否被 GBK 解码**」——
      踩过：曾试图用「能否被 UTF-8 解码」做二次判别，
      结果 2_start_backend.bat（纯 GBK，但某个字节恰好让 UTF-8 也能解）
      被误判成 UTF-8 ⇒ 反复"修复"。
    ⇒ GBK 能解 ⇒ 就是 GBK（cmd 能正常读）；解不了 ⇒ 必须转。
    """
    try:
        data.decode(GBK)
    except UnicodeDecodeError:
        return False
    return True


def main(argv: list) -> int:
    check_only = "--check" in argv

    files = sorted(SCRIPTS.glob("*.bat"))
    # ★ 根目录下的 AIPLC.bat 也要管（2026-10-28）：
    #   它是全项目唯一的启动入口，却是 **UTF-8 + LF** ⇒
    #   cmd 按 GBK 读 ⇒ 中文乱码 ⇒ 一堆"不是内部或外部命令"，
    #   **真正要执行的命令全被跳过**（2026-10-28 实测复现）。
    #   以前工具只扫 scripts/ ⇒ 漏掉了它。
    for extra in sorted(ROOT.glob("*.bat")):
        if extra not in files:
            files.append(extra)

    print("=" * 70)
    print("bat 编码检查（目标：GBK / 系统 ANSI 代码页 = gb2312）")
    print("=" * 70)

    fixed = []
    bad = []
    for p in files:
        raw = p.read_bytes()
        has_cn = False
        for enc in (UTF8, GBK):
            try:
                t = raw.decode(enc)
            except UnicodeDecodeError:
                continue
            if any("\u4e00" <= c <= "\u9fff" for c in t):
                has_cn = True
                break

        # ★ 纯 ASCII 文件不用动（GBK 是 ASCII 的超集，行为一致）
        #   但**含非 ASCII 字节**的（哪怕看着像英文）都必须统一成 GBK
        #   —— 踩过：2_start_backend.bat 里有一个 0x94 字节，
        #      按"纯英文"跳过 ⇒ GBK 解码失败 ⇒ cmd 行为不可预期。
        if not has_cn and all(b < 0x80 for b in raw):
            print("  [OK]   %-38s 纯 ASCII，无需处理" % p.name)
            continue

        if looks_gbk(raw):
            print("  [OK]   %-38s 已是 GBK" % p.name)
            continue

        bad.append(p)
        if check_only:
            print("  [BAD]  %-38s 是 UTF-8，cmd 会读成乱码" % p.name)
            continue

        # 已是 GBK 但含个别非 GBK 字节时，按 GBK 解会失败
        # ⇒ 先试 GBK，失败再试 UTF-8
        try:
            text = raw.decode(GBK)
        except UnicodeDecodeError:
            text = raw.decode(UTF8)
        # 去掉 BOM（GBK 没有 BOM 的概念，带了会显示成乱码字符）
        if text.startswith("\ufeff"):
            text = text[1:]
        # 统一换行为 CRLF（cmd 友好）
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        # GBK 编不了的字符（如 ⇒ ★ 等）用 '?' 代替
        # ⇒ 否则修复脚本自己会崩
        p.write_bytes(text.encode(GBK, errors="replace"))
        fixed.append(p)
        print("  [FIX]  %-38s UTF-8 → GBK" % p.name)

    print("=" * 70)
    if check_only:
        if bad:
            print("❌ %d 个文件编码不对，cmd 执行会出错：" % len(bad))
            for p in bad:
                print("     -", p.name)
            print("   修复：.venv\\Scripts\\python.exe tools\\fix_bat_encoding.py")
            return 1
        print("✅ 全部 bat 编码正确")
        return 0

    if fixed:
        print("✅ 已修复 %d 个文件" % len(fixed))
    else:
        print("✅ 无需修复")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
