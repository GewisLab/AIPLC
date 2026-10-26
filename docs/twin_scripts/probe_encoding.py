# -*- coding: utf-8 -*-
r"""
探针：测 IronPython 2.7 里各种日志写法的行为（只读诊断，不改场景）

【为什么需要】
2026-10-26 在 Sim IPT 里跑搬运脚本，日志写出来 322 字节**全是
`(undecodable)`**，一条有效信息都没有 —— 现场只看到「点了没反应」。

根因假设：IronPython 2.7 的 `str.encode()` 不接受 `errors=` **关键字参数**
（CPython 2.7 接受）。传 `errors='replace'` 抛 TypeError ⇒ 每行都失败。

但这只是假设，**必须实测**。本探针把各种写法都试一遍，
并把结果写成**纯 ASCII**（不依赖任何编码），保证一定能读出来。

【用法】
在 Sim IPT 里打开本文件 → 运行 → 读 D:\机器人大赛\probe_enc.txt

【测什么】
1. `str.encode('gbk')` / `str.encode('utf-8')` 是否可用
2. `str.encode('gbk', errors='replace')` 关键字形式是否可用
3. `str.encode('gbk', 'replace')` 位置参数形式是否可用
4. 源码里的中文字面量是 str 还是 unicode
5. `open(path,'wb')` 写 bytes 是否可用
6. `open(path,'w')` 写 str（Py2 里 str 就是字节）是否可用
7. 中文分别用 gbk / utf-8 编码后的字节长度对比
8. `sys.getdefaultencoding()` 是什么
"""
import sys

OUT = r'D:\机器人大赛\probe_enc.txt'
R = []


def rec(msg):
    R.append(msg)


rec('=== encoding probe ===')
rec('python version: %s' % sys.version.replace('\n', ' '))
try:
    rec('default encoding: %s' % sys.getdefaultencoding())
except Exception as e:
    rec('getdefaultencoding err')

# ---- 源码里的中文字面量到底是什么类型 ----
CN = '中文测试'
try:
    rec('type(CN) = %s' % type(CN).__name__)
except Exception as e:
    rec('type err: %s' % e)

# ---- unicode 字面量 ----
try:
    U = u'中文测试'
    rec('type(u"...") = %s' % type(U).__name__)
except Exception as e:
    rec('unicode literal err: %s' % e)

# ---- 各种 encode 写法 ----
trials = [
    ('encode("gbk")',
     lambda: CN.encode('gbk')),
    ('encode("utf-8")',
     lambda: CN.encode('utf-8')),
    ('encode("gbk", errors="replace")  <-- 关键字',
     lambda: CN.encode('gbk', errors='replace')),
    ('encode("gbk", "replace")        <-- 位置参数',
     lambda: CN.encode('gbk', 'replace')),
    ('unicode.encode("gbk")',
     lambda: u'中文测试'.encode('gbk')),
    ('unicode.encode("gbk", "replace")',
     lambda: u'中文测试'.encode('gbk', 'replace')),
]

for name, fn in trials:
    try:
        b = fn()
        rec('OK   %-42s -> len=%d hex=%s'
            % (name, len(b), b[:12].encode('ascii', 'replace')))
    except Exception as e:
        rec('FAIL %-42s -> %s: %s' % (name, type(e).__name__, str(e)[:60]))

# ---- 写文件的各种方式 ----
p_bin = r'D:\机器人大赛\_probe_bin.tmp'
p_txt = r'D:\机器人大赛\_probe_txt.tmp'

try:
    f = open(p_bin, 'wb')
    f.write(b'\x01\x02\x03')
    f.close()
    rec('OK   open(wb).write(bytes)')
except Exception as e:
    rec('FAIL open(wb): %s: %s' % (type(e).__name__, str(e)[:60]))

try:
    f = open(p_txt, 'w')
    f.write(CN)
    f.close()
    rec('OK   open(w).write(str)')
except Exception as e:
    rec('FAIL open(w): %s: %s' % (type(e).__name__, str(e)[:60]))

# ---- 最关键：按本项目 flush_log 的写法实跑一遍 ----
for enc in ('gbk', 'utf-8'):
    p = r'D:\机器人大赛\_probe_%s.tmp' % enc
    try:
        f = open(p, 'wb')
        for line in R:
            try:
                if not isinstance(line, bytes):
                    line = line.encode(enc, errors='replace')
                if not line.endswith(b'\n'):
                    line = line + b'\n'
                f.write(line)
            except Exception:
                f.write(b'(undecodable)\n')
        f.close()
        rec('OK   flush_log-style write with %s' % enc)
    except Exception as e:
        rec('FAIL flush_log-style %s: %s: %s'
            % (type(e).__name__, enc, str(e)[:50]))

# ---- 降级写法（本次修复采用的那种）实跑 ----
p = r'D:\机器人大赛\_probe_fallback.tmp'
try:
    f = open(p, 'wb')
    for line in R:
        try:
            if isinstance(line, bytes):
                b = line
            else:
                try:
                    b = line.encode(enc)
                except Exception:
                    b = ('[enc-fail:%s] %s' % (enc, line)).encode('ascii',
                                                                  'replace')
            if not b.endswith(b'\n'):
                b = b + b'\n'
            f.write(b)
        except Exception:
            f.write(b'(write-failed)\n')
    f.close()
    rec('OK   fallback-style write (no errors= kwarg)')
except Exception as e:
    rec('FAIL fallback-style: %s: %s' % (type(e).__name__, str(e)[:60]))

# ---- 最终结果：写纯 ASCII 报告（一定可读）----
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

# 同时把各探针文件的大小报出来，方便判断哪个写法真的写进去了
try:
    import os
    for p in (p_bin, p_txt, r'D:\机器人大赛\_probe_gbk.tmp',
              r'D:\机器人大赛\_probe_utf-8.tmp',
              r'D:\机器人大赛\_probe_fallback.tmp'):
        try:
            rec('size %-46s = %d bytes'
                % (os.path.basename(p), os.path.getsize(p)))
        except Exception:
            rec('size %-46s = (missing)' % os.path.basename(p))
    f = open(OUT, 'wb')
    for line in R:
        try:
            f.write(line.encode('ascii', 'replace') + b'\n')
        except Exception:
            f.write(b'(ascii-fail)\n')
    f.close()
except Exception:
    pass
