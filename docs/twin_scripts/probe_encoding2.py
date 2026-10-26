# -*- coding: utf-8 -*-
r"""
探针 2：IronPython 2.7 到底支持哪些中文编码（只读诊断）

【背景】
探针 1（probe_encoding.py）已实测确认：
· IronPython 2.7 **不支持 `gbk`** —— LookupError: unknown encoding: gbk
· `utf-8` **完全可用**（写入 862 字节，0 个 undecodable）
· `errors=` 关键字与位置参数**都支持**
· `open(path,'w')` 文本模式会因默认编码 ascii 而失败
  ⇒ 必须用 `open(path,'wb')` 写 bytes

【本探针要回答的问题】
答辩现场用记事本/`type` 打开日志，UTF-8 会被按 GBK 显示成乱码。
既然 `gbk` 不可用，还有没有别的中文编码可用？

候选：gb18030 / cp936 / mbcs / big5 / cp950 / latin1 / utf-16 / utf-8-sig
（Windows 上 .NET 的编码名与 CPython 不同，
  比如 .NET 叫 `gb2312` 而 CPython 叫 `gbk`；
  .NET 的 `CodePagesEncodingProvider` 注册名是 `gb18030`/`gb2312` 等）

【测什么】
对每个候选编码名，测：
  1. `u'中文'.encode(name)` 是否可用
  2. 若可用，写出该编码下的字节（前 12 字节 hex + 可读性判断）
  3. Python 3 能否按同名字解码回来（保证现场可读）

【用法】
在 Sim IPT 里打开本文件 → 启动 → 读 D:\机器人大赛\probe_enc2.txt
（结果是纯 ASCII，一定可读；真正的编码测试结果写在同目录的
  _probe2_<编码名>.tmp 里）
"""
import sys

OUT = r'D:\机器人大赛\probe_enc2.txt'
R = []

CANDIDATES = [
    'utf-8', 'utf-8-sig', 'gbk', 'gb2312', 'gb18030',
    'cp936', 'mbcs', 'big5', 'cp950', 'latin1',
    'utf-16', 'utf-16-le', 'utf-16-be', 'ascii',
]


def rec(msg):
    R.append(msg)


rec('=== probe2: which chinese encodings does IronPython support? ===')
rec('python: %s' % sys.version.replace('\n', ' '))
rec('')

CN = u'中文测试ABC'

usable = []
for name in CANDIDATES:
    try:
        b = CN.encode(name)
        rec('OK   encode(%-10s) len=%-3d hex=%s'
            % (name, len(b), b[:14].encode('ascii', 'replace')))
        usable.append(name)
    except Exception as e:
        rec('FAIL encode(%-10s) %s: %s'
            % (name, type(e).__name__, str(e)[:50]))

rec('')
rec('usable encodings: %s' % (', '.join(usable) or '(none)'))

# 逐个把报告写进对应编码的文件，便于用 Python3 验证能否解回来
for name in usable:
    p = r'D:\机器人大赛\_probe2_%s.tmp' % name.replace('-', '_')
    try:
        f = open(p, 'wb')
        for line in R:
            try:
                b = line.encode(name)
            except Exception:
                b = line.encode('ascii', 'replace')
            if not b.endswith(b'\n'):
                b = b + b'\n'
            f.write(b)
        # 追加一段真正的中文，确认编码能承载中文
        try:
            f.write(CN.encode(name) + b'\n')
        except Exception:
            pass
        f.close()
        rec('wrote %s' % p)
    except Exception as e:
        rec('write %s failed: %s' % (name, e))

# 主报告（纯 ASCII）
try:
    f = open(OUT, 'wb')
    for line in R:
        try:
            f.write(line.encode('ascii', 'replace') + b'\n')
        except Exception:
            f.write(b'(ascii-fail)\n')
    f.close()
except Exception:
    pass
