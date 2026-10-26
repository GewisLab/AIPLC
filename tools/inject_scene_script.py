"""
⚠️⚠️ 【已作废 · 2026-10-26】本工具产出的场景 **Sim IPT 打不开** ⚠️⚠️

【实测结论】
用户反馈 `产线搭建2_带搬运脚本_标记.hemz` 在 Sim IPT 里**打不开**。
排查发现两条独立的原因：

① **ZIP 元数据与 .NET 原生写法不一致**
   | 字段 | 原生（.NET 写的） | 本工具（Python 写的） |
   |---|---|---|
   | create_version | 51 | 20 |
   | extract_version | 45 | 20 |
   | extra 字段长度 | 20 字节 | 0 |
   | flag_bits | 0x0000 | 0x0800（UTF-8 文件名标志）|
   | external_attr | 0x00000000 | 0x01800000 |
   Sim IPT 用 .NET 的 ZipArchive 解包，这些差异可能导致它拒收。

② **更根本：`scriptCode` 在 msgpack 里不是顶层键**
   我用 `msgpack.Unpacker` 遍历整棵树，**在两个文件里都没找到 `scriptCode`**。
   而字节层扫描明确有 `scriptCode`（偏移 5344148）。
   ⇒ 说明它在 **ext / bin 类型**里（.NET 的自定义类型封装），
     默认的 msgpack 解码器不解这种类型 —— 所以「按 key 找值」这条路
     **从根上行不通**，我之前那次替换改到了错误的层级。
   ⇒ 字节级替换会破坏 .NET 反序列化所依赖的类型标记 ⇒ 文件打不开。

【为什么保留这个文件】
留着是为了记住**这条路的边界**：不是「改不动」，而是「改的方式不对」。
若将来要重做，正确方向是**用 .NET 自己的 API 反序列化 → 改 → 重新序列化**
（而不是在字节层拼 msgpack），这样类型标记由 .NET 自己保证。

【替代方案（已采用）】
**在 Sim IPT 内置脚本编辑器里粘贴脚本** ——
脚本已改成单文件自包含版（Modbus 客户端内联，不依赖任何外部模块），
用 `scripts/copy_pickplace.bat` 一键复制到剪贴板，Ctrl+V 即可。

【原文（工具说明，保留供追溯）】
把 Python 源码注入场景文件的 ScriptAction 节点（改源码，不改结构）

【为什么需要这个】
实测发现 `产线搭建2.hemz` 的 ScriptAction 节点里**存着完整的 Python 源码**
（`scriptType: "Python"` + `scriptCode: "<源码>"`）——
是当初跑 probe9 时写进去的。

⇒ **脚本可以提前存进场景**，Sim IPT 加载场景就自带脚本，
答辩时**不用手工粘贴代码**。

【原理】
场景内层是 MessagePack。`scriptCode` 的值是一个 str，
其内部按 MessagePack 的 str 格式编码（长度前缀 + UTF-8 字节）。
源码长度变了 ⇒ 长度前缀要跟着改。
但直接改二进制很脆（长度前缀可能用 1/2/4/5 字节变长编码）。

【做法】
不手工拼字节，而是**用 msgpack 重新编码这一段**：
1. 定位 `scriptCode` 键
2. 读出它的值（msgpack 解码）
3. 用新源码重新编码这个键值对
4. 拼回原字节流
这样长度前缀由 msgpack 自己算，天然正确。

【安全性】
- 只改一个键的值，其余字节**原样保留**（SLA 场景里的模型网格、信号绑定等）
- 写前先备份原文件
- 写后做三项校验：① 字节流能完整解包 ② 新源码确实在里面
  ③ 除 scriptCode 外的内容逐字节一致
"""
from __future__ import annotations

import sys

if "--force" not in sys.argv:
    print("[已作废] 本工具产出的场景在 Sim IPT 里打不开（2026-10-26 实测）。")
    print("        原因：scriptCode 在 msgpack 里是 ext 类型，")
    print("        按 key 找值这条路走不通，字节级替换破坏了类型标记。")
    print("        替代方案：内置脚本编辑器粘贴，")
    print("        用 scripts\\copy_pickplace.bat 一键复制。")
    print("        确需强行运行请加 --force。")
    sys.exit(1)


import re
import shutil
import sys
import zipfile
from pathlib import Path

import msgpack

#: 场景文件内部结构：外层 ZIP → 内层 .hemz（ZIP 套 MessagePack）
SCENE = Path(r"D:\机器人大赛\产线搭建2.hemz")


def _find_inner_name(z: zipfile.ZipFile) -> str:
    names = [n for n in z.namelist() if n.lower().endswith(".hemz")]
    if not names:
        raise RuntimeError("内层没有 .hemz")
    return names[0]


def read_scene_parts(scene: Path) -> tuple:
    """读出场景的三个部分：外层条目列表 / 内层名 / 内层原始字节。"""
    with zipfile.ZipFile(scene) as z:
        entries = [(i.filename, z.read(i.filename)) for i in z.infolist()]
        inner = _find_inner_name(z)
    inner_bytes = dict(entries)[inner]
    return entries, inner, inner_bytes


def replace_script_code(inner_bytes: bytes, new_code: str) -> tuple:
    """
    把内层里的 scriptCode 值换成新源码。

    返回 (新的内层字节, 是否成功, (旧值字节, 新值字节))
    """
    key = b"scriptCode"
    idx = inner_bytes.find(key)
    if idx < 0:
        return inner_bytes, False, (b"", b"")

    # scriptCode 之后紧跟值：System.String（标记 0xA9 + 长度 + 字节）
    val_start = idx + len(key)
    unpacker = msgpack.Unpacker(raw=False, strict_map_key=False,
                               max_buffer_size=0)
    unpacker.feed(inner_bytes[val_start:])
    try:
        old_value = next(iter(unpacker))
    except Exception:
        return inner_bytes, False, (b"", b"")

    if not isinstance(old_value, str):
        return inner_bytes, False, (b"", b"")

    # 用 msgpack 重新编码新值（含长度前缀），替换旧值那段字节
    # ⚠️ Packer(autoreset=False) 的 pack() 返回 None，
    #    必须用 getbuffer() 取字节（注意没下划线）—— 这一点踩过坑。
    #
    # ⚠️⚠️ 关键：不能靠 find(old_bytes) 定位旧值！
    #    msgpack 的 str 编码分「短格式」（长度<32，1 字节长度前缀）
    #    和「长格式」（0xA9 + 4 字节长度前缀）。
    #    场景里存的是几千字节的源码 ⇒ 用的是长格式。
    #    而 Packer.pack() 默认产出**短格式**（14 字节），
    #    find() 会找到完全无关的巧合位置 —— 导致替换错位。
    #
    # 正确做法：算出「键之后」到「值结束」的真实字节数。
    #   键在 idx，长度 len(key)
    #   值从 val_start 开始，长度 = 1(标记) + 4(长度) + len(源码)
    #   （0xA9 = str8 之外的 32 位长度 str 格式；这里按实测值反推）
    key_end = idx + len(key)
    # 值的起始标记字节
    tag = inner_bytes[val_start]
    if tag == 0xA9:            # str32：4 字节长度
        value_header_len = 5
    elif tag == 0xDA:          # str16：2 字节长度
        value_header_len = 3
    elif tag in (0xA0, 0xC0):  # fixstr / bin8：1 字节长度
        value_header_len = 2
    else:
        # 兜底：按「键后到值末」的总长反推头部长度
        value_header_len = 1
    old_value_len = value_header_len + len(old_value)
    old_region = inner_bytes[val_start:val_start + old_value_len]

    new_packed = msgpack.Packer(autoreset=False, use_bin_type=True)
    new_packed.pack(new_code)
    new_bytes_auto = new_packed.getbuffer()

    # ⚠️ 格式必须与原场景一致！
    # 场景里是 .NET 的 MessagePack 实现，用 str32（0xA9 + 4 字节长度）；
    # 而 Python 的 msgpack 对 20000 字符会选 str16（0xDA + 2 字节长度）。
    # 两种格式解出来都是同一个字符串，但**为了最大限度不动原字节**，
    # 这里按原格式手工拼：只改长度字段与内容，其余保持原样。
    if tag == 0xA9:
        # str32：0xA9 + 4 字节大端长度 + UTF-8 字节
        payload = new_code.encode("utf-8")
        new_bytes = b"\xa9" + len(payload).to_bytes(4, "big") + payload
    elif tag == 0xDA:
        payload = new_code.encode("utf-8")
        new_bytes = b"\xda" + len(payload).to_bytes(2, "big") + payload
    else:
        # 短格式：交给 msgpack 自己处理
        new_bytes = new_bytes_auto

    # 定位旧值区域（从 val_start 起，长度已知，不会错位）
    pos = val_start
    if inner_bytes[pos:pos + old_value_len] != old_region:
        # 兜底：在 val_start 附近搜索
        pos = inner_bytes.find(old_region, val_start)
        if pos < 0:
            return inner_bytes, False, (old_region, new_bytes)

    out = inner_bytes[:pos] + new_bytes + inner_bytes[pos + old_value_len:]
    return out, True, (old_region, new_bytes)


def write_scene(scene: Path, entries: list, inner_name: str,
                new_inner: bytes, out_path: Path) -> None:
    """写回场景：外层 ZIP 结构保持一致（内层替换内容）。"""
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            if name == inner_name:
                z.writestr(name, new_inner)
            else:
                z.writestr(name, data)


def main() -> int:
    if len(sys.argv) < 3:
        print("用法: python inject_scene_script.py <新的 .py 源码> <输出 .hemz>")
        print("示例: python inject_scene_script.py "
              r"docs\twin_scripts\aiplc_pickplace.py "
              r"D:\机器人大赛\产线搭建2_带搬运脚本.hemz")
        return 2

    src_py = Path(sys.argv[1])
    out = Path(sys.argv[2])

    if not src_py.exists():
        print(f"! 找不到源码文件: {src_py}")
        return 1
    if not SCENE.exists():
        print(f"! 找不到场景文件: {SCENE}")
        return 1

    code = src_py.read_text(encoding="utf-8")
    print(f"源码   : {src_py}  ({len(code)} 字符)")

    entries, inner_name, inner_bytes = read_scene_parts(SCENE)
    print(f"场景   : {SCENE}")
    print(f"内层   : {inner_name}  {len(inner_bytes)} 字节")

    new_inner, ok, (old_region, new_bytes) = replace_script_code(inner_bytes,
                                                                 code)
    if not ok:
        print("! 没找到可替换的 scriptCode —— "
              "这个场景可能没内嵌脚本，需要先在 GUI 里挂一次 ScriptAction")
        return 1

    delta = len(new_inner) - len(inner_bytes)
    print(f"替换后 : {len(new_inner)} 字节（{delta:+d}）")

    # ---- 校验 1：新源码确实在里面 ----
    if code[:200].encode("utf-8") not in new_inner:
        print("! 校验失败：新源码不在结果里")
        return 1
    print("[OK] 校验 1：新源码已写入")

    # ---- 校验 2：除 scriptCode 外，其余内容逐字节一致 ----
    # 旧值区域在原串里的位置 → 前后两段必须完全相同
    idx = inner_bytes.find(b"scriptCode")
    pos = idx + len(b"scriptCode")
    prefix_same = inner_bytes[:pos] == new_inner[:pos]
    suffix_same = (inner_bytes[pos + len(old_region):] ==
                   new_inner[pos + len(new_bytes):])
    if not (prefix_same and suffix_same):
        print("! 校验失败：scriptCode 之外的内容被改动了")
        return 1
    print("[OK] 校验 2：scriptCode 之外逐字节一致")

    # ---- 校验 3：结果能被 msgpack 完整解包（结构没坏）----
    # 内层是 binary 头 + msgpack，用流式解包看能否读出顶层对象
    try:
        up = msgpack.Unpacker(raw=False, strict_map_key=False,
                              max_buffer_size=0)
        up.feed(new_inner)
        got = None
        for obj in up:
            got = obj
            break
        if got is None:
            raise ValueError("解出 None")
        print(f"[OK] 校验 3：结构完好（顶层解出 {type(got).__name__}）")
    except Exception as e:  # noqa: BLE001
        print(f"! 校验 3 失败（结构可能坏了）: {type(e).__name__}: {e}")
        return 1

    # ---- 写盘 ----
    if out.exists():
        bak = out.with_suffix(out.suffix + ".bak")
        shutil.copy2(out, bak)
        print(f"已备份原文件 → {bak}")
    write_scene(SCENE, entries, inner_name, new_inner, out)
    size = out.stat().st_size
    print(f"[OK] 已写出: {out}  ({size} 字节)")

    print()
    print("下一步：在 Sim IPT 里打开这个新场景，")
    print("ScriptAction 节点自带脚本，无需手工粘贴。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
