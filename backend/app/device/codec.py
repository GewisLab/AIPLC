"""
Modbus 编解码工具 —— REAL 双寄存器与字节序处理

【为什么需要这个文件】
Modbus 协议里一个32 位浮点数（REAL）占 2 个 16 位寄存器，
但这 2 个寄存器谁在前谁在后，标准里没规定，各家厂商实现不同，
工业上统称为「字节序」（Byte Order）。

两种常见排列：
  ABCD（也叫大端 / High Word First）
      字节顺序 A B C D = 高字第1字节 高字第2字节 低字第1字节 低字第2字节
      西门子、施耐德、绝大多数国产PLC 都是这个

  CDAB（也叫字交换 / Word Swap / Little Endian）
      字节顺序 C D A B = 低字第1字节 低字第2字节 高字第1字节 高字第2字节
      部分变频器、仪表会用

【实测结论】
2026-10-15 在本项目用 12.5 / 25.5 / 220.0 / 3.75 四个已知值实测，
确认本项目对端设备采用 ABCD（高字在前）。
"""

import struct

from backend.app.device.config import BYTE_ORDER


def encode_real(value: float, order: str = BYTE_ORDER) -> list[int]:
    """
    把一个浮点数编码成 2 个 16 位寄存器（IEEE754 单精度）。

    参数：
        value : 要写入的浮点数，例如 25.5
        order : 'ABCD' 或 'CDAB'
    返回  ：[寄存器1, 寄存器2] 两个整数（0~65535）
    """
    # struct.pack(">f", x)：把浮点数编码成 4 字节，大端（高位在前）
    raw = struct.pack(">f", float(value))

    # 再拆成两个 16 位无符号整数：hi=高字, lo=低字
    hi, lo = struct.unpack(">HH", raw)

    if order == "CDAB":
        # 字交换：低字在前，高字在后
        return [lo, hi]
    return [hi, lo]            # ABCD：高字在前


def decode_real(registers: list[int], order: str = BYTE_ORDER) -> float:
    """
    把 2 个16 位寄存器解码成 IEEE754 单精度浮点数。

    参数：
        registers : [寄存器1, 寄存器2]，长度必须为 2
        order     : 'ABCD' 或 'CDAB'
    返回      ：浮点数值
    异常      ：长度不为 2 时抛 ValueError
    """
    if len(registers) != 2:
        raise ValueError(
            f"REAL 需要 2 个寄存器，收到 {len(registers)} 个"
        )

    hi, lo = registers[0], registers[1]
    if order == "CDAB":
        hi, lo = lo, hi        # 先换回来再按大端解包

    raw = struct.pack(">HH", hi, lo)
    return struct.unpack(">f", raw)[0]


def guess_byte_order(registers: list[int], plausible_range: tuple = (0, 1000)
                     ) -> tuple[str, float]:
    """
    双字节序对照：把两种解释都算出来，帮助判断哪种更合理。

    用途：现场接真实设备时，如果不确定字节序，
          就把两种结果都打出来，看哪个数值落在物理合理范围内。

    参数：
        registers     : 2 个寄存器
        plausible_range: 认为「合理」���数值区间，默认 0~1000
    返回  ：(判断结果字符串, 推荐字节序)
    """
    abcd = decode_real(registers, "ABCD")
    cdab = decode_real(registers, "CDAB")

    lo, hi = plausible_range
    abcd_ok = lo <= abcd <= hi
    cdab_ok = lo <= cdab <= hi

    if abcd_ok and not cdab_ok:
        return (f"ABCD 解析={abcd:.3f} 合理，CDAB 解析={cdab:.6g} 不合理，"
                f"判定为 ABCD", "ABCD")
    if cdab_ok and not abcd_ok:
        return (f"CDAB 解析={cdab:.3f} 合理，ABCD 解析={abcd:.6g} 不合理，"
                f"判定为 CDAB", "CDAB")
    if abcd_ok and cdab_ok:
        return (f"ABCD={abcd:.3f} 与 CDAB={cdab:.6g} 都在合理区间，"
                f"需结合量程判断", "未知")
    return (f"ABCD={abcd:.6g} 与 CDAB={cdab:.6g} 都不在合理区间 "
            f"{plausible_range}，请检查接线或地址", "未知")