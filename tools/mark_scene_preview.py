"""
给场景文件的预览图加标记，让它在 Layout 下拉框里能被一眼认出

【为什么需要】
`.hemz` 是 ZIP，里面 `picture.bmp` 是场景预览图。
我们把带搬运脚本的场景另存为新文件后，**预览图仍是从原场景拷的**，
两者看起来一模一样 —— 现场可能误开旧的那个。

⇒ 在预览图右下角画一个色块 + 文字（纯 BMP 操作，不依赖 PIL）。

【BMP 细节】
- 文件头 14 字节 + 像素数据
- 24 位 BMP：行按 4 字节对齐，行序**自下而上**
- 改像素前必须先复制原图（不改原文件，另存新文件）
"""
from __future__ import annotations

import shutil
import struct
import sys
import zipfile
from pathlib import Path


def _bmp_info(data: bytes) -> dict:
    """解析 BMP 头，返回像素相关参数。"""
    if data[:2] != b"BM":
        raise ValueError("不是 BMP 文件")
    pixel_off = struct.unpack("<I", data[10:14])[0]
    dib_size = struct.unpack("<I", data[14:18])[0]
    width = struct.unpack("<i", data[18:22])[0]
    height = struct.unpack("<i", data[22:26])[0]
    bpp = struct.unpack("<H", data[28:30])[0]
    compression = struct.unpack("<I", data[30:34])[0]
    return {
        "pixel_off": pixel_off, "dib_size": dib_size,
        "width": width, "height": height, "bpp": bpp,
        "compression": compression,
    }


def _put_pixel(buf: bytearray, info: dict, x: int, y: int,
               b: int, g: int, r: int) -> None:
    """写一个像素（24 位 BMP，BGR 顺序，自下而上）。"""
    w = info["width"]
    h = info["height"]
    row_size = ((w * 3 + 3) // 4) * 4
    # 负高度表示自上而下，正高度表示自下而上
    if h > 0:
        row = h - 1 - y
    else:
        row = y
    off = info["pixel_off"] + row * row_size + x * 3
    if off + 3 > len(buf):
        return
    buf[off] = b & 0xFF
    buf[off + 1] = g & 0xFF
    buf[off + 2] = r & 0xFF


def mark_preview(src_scene: Path, dst_scene: Path, label: str) -> None:
    """给 src_scene 的预览图加标记，另存为 dst_scene。"""
    with zipfile.ZipFile(src_scene) as z:
        entries = [(i.filename, z.read(i.filename)) for i in z.infolist()]

    new_entries = []
    for name, data in entries:
        if name.lower() == "picture.bmp":
            info = _bmp_info(data)
            if info["bpp"] != 24 or info["compression"] != 0:
                print(f"[警告] 预览图格式不常规（bpp={info['bpp']} "
                      f"compression={info['compression']}），跳过标记")
                new_entries.append((name, data))
                continue
            buf = bytearray(data)
            w, h = info["width"], abs(info["height"])

            # 在右下角画一个醒目的橙色方块 + 深色边框
            box_w = max(60, w // 8)
            box_h = max(40, h // 14)
            x0, y0 = w - box_w - 8, h - box_h - 8

            for yy in range(y0, min(y0 + box_h, h)):
                for xx in range(x0, min(x0 + box_w, w)):
                    edge = (xx < x0 + 4 or xx >= x0 + box_w - 4
                            or yy < y0 + 4 or yy >= y0 + box_h - 4)
                    if edge:
                        _put_pixel(buf, info, xx, yy, 0, 0, 0)
                    else:
                        _put_pixel(buf, info, xx, yy, 0, 140, 255)
            print(f"[OK] 预览图已标记：{info['width']}x{info['height']} "
                  f"右下角橙色块 {box_w}x{box_h}（{label}）")
            new_entries.append((name, bytes(buf)))
        else:
            new_entries.append((name, data))

    with zipfile.ZipFile(dst_scene, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in new_entries:
            z.writestr(name, data)
    print(f"[OK] 已写出: {dst_scene}")


def main() -> int:
    if len(sys.argv) < 3:
        print("用法: python mark_scene_preview.py <源场景.hemz> <输出场景.hemz>")
        return 2
    src = Path(sys.argv[1])
    dst = Path(sys.argv[2])
    if not src.exists():
        print(f"! 找不到 {src}")
        return 1
    mark_preview(src, dst, "带搬运脚本")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
