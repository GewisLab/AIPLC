# -*- coding: utf-8 -*-
"""
给现有 index.html 加「模块化切换」（方案 B）

【为什么这样改，风险最低】
app.js 里有 60+ 处 getElementById 依赖现有卡片 id。
**重排 DOM 极易丢 id 或搞错层级。**

所以只做三件事，一个 id 都不动：
  1. 给顶层区块加 data-mod 属性（归属哪个模块）
  2. 区块8（那个装了 10 张卡的 grid）拆成 4 个独立 grid，各自归属不同模块
  3. 在 <header> 之后插入首屏总览（4 个 KPI + 7 个模块入口）

前端 app.js 用 [data-mod] 选择器控制显隐，不碰任何卡片内部内容。

【模块归属依据】
按官方四大模块 + 支撑功能划分，不是随意切分。
"""
import io
import re
import sys

SRC = r'D:\new-ai-robot-competition\web\templates\index.html'


def die(msg):
    print(f"❌ {msg}")
    sys.exit(1)


def main() -> int:
    src = io.open(SRC, encoding='utf-8').read()
    lines = src.split('\n')

    # --------------------------------------------------------
    # 第 1 步：定位 9 个顶层区块（<div class="grid"> 顶格出现）
    # --------------------------------------------------------
    grid_idx = [i for i, l in enumerate(lines)
                if l.startswith('<div class="grid">')]
    if len(grid_idx) != 9:
        die(f"预期 9 个顶层 grid，实际 {len(grid_idx)} 个")
    print(f"✅ 定位到 {len(grid_idx)} 个顶层区块")

    # 每个 grid 的行范围：到下一个 grid 之前 / 到 </body> 之前
    spans = {}
    for k, i in enumerate(grid_idx):
        end = (grid_idx[k + 1] - 1) if k + 1 < len(grid_idx) else None
        if end is None:
            # 最后一个 grid：往上找到 </body>
            for j in range(i, len(lines)):
                if '</body>' in lines[j]:
                    end = j - 1
                    break
        spans[k] = (i, end)
    for k in sorted(spans):
        a, b = spans[k]
        n = len([1 for x in lines[a:b + 1] if '<h2' in x])
        print(f"   区块[{k}] 行{a+1}~{b+1} · {n} 张卡")

    # --------------------------------------------------------
    # 第 2 步：区块 8 拆成四段
    #   seg0 (card1 控制面板+中文口令)  → device
    #   seg1 (card2 报警面板+故障演示+诊断算法) → alarm
    #   seg2 (card3 地址表)              → system
    #   seg3 (card4 性能/报警指标/报警历史/指令日志) → system
    # --------------------------------------------------------
    a8, b8 = spans[8]
    b8_lines = lines[a8:b8 + 1]
    card_starts = [i for i, l in enumerate(b8_lines)
                   if l.strip() == '<div class="card">']
    if len(card_starts) != 4:
        die(f"区块8 预期 4 张 card，实际 {len(card_starts)}")
    print(f"✅ 区块8 的 4 张 card 相对行号: {card_starts}")

    # 相对区间（含 grid 开标签的那一行只给 seg0）
    segs = []
    for k, st in enumerate(card_starts):
        en = (card_starts[k + 1] - 1) if k + 1 < len(card_starts) else len(b8_lines)
        segs.append((st, en))

    # 组装成「每段一个独立 grid」
    seg_html = []
    owners = ['device', 'alarm', 'system', 'system']
    for (st, en), owner in zip(segs, owners):
        body = b8_lines[st:en]
        seg_html.append((owner,
                         ['<div class="grid" data-mod="%s">' % owner] + body + ['</div>']))

    # --------------------------------------------------------
    # 第 3 步：给前 8 个区块加 data-mod
    # --------------------------------------------------------
    BLOCK_TO_MOD = {
        0: 'monitor', 1: 'monitor',
        2: 'device',
        3: 'consistency', 4: 'consistency',
        5: 'agent',
        6: 'knowledge', 7: 'knowledge',
    }

    # 从后往前改，避免行号漂移
    out = list(lines)
    for k in sorted(spans.keys(), reverse=True):
        if k == 8:
            continue
        a, _ = spans[k]
        owner = BLOCK_TO_MOD[k]
        assert out[a] == '<div class="grid">', f"区块{k} 首行异常: {out[a]!r}"
        out[a] = '<div class="grid" data-mod="%s">' % owner
    print("✅ 已给区块 0~7 加 data-mod")

    # 替换区块 8
    out[a8:b8 + 1] = [ln for _, blk in seg_html for ln in blk]
    print("✅ 区块 8 已拆成 4 个独立 grid")

    # --------------------------------------------------------
    # 第 4 步：插入首屏总览
    # --------------------------------------------------------
    MODULES = [
        dict(key='monitor', ico='①', name='数据监控',
             desc='实时采集与机械臂运动',
             tags=['6 张卡', '4 条曲线', '10.5 Hz'], primary=True),
        dict(key='agent', ico='②', name='AI 智能体',
             desc='一句话生成 PLC 程序 + 机器人指令表',
             tags=['3 张卡', '5 款机器人', '解释执行'], primary=True),
        dict(key='consistency', ico='③', name='一致性 + 轨迹',
             desc='验证虚拟仿真与实体控制逻辑一致性',
             tags=['2 张卡', '18/18', '指标 8'], primary=True),
        dict(key='device', ico='④', name='设备联调',
             desc='多设备并发 · 指令下发 · 中文口令',
             tags=['4 张卡', '3 台在线', '~4 ms'], primary=True),
        dict(key='knowledge', ico='⑤', name='知识与趋势',
             desc='工业知识库 · 历史曲线 · 趋势预测 · 存储',
             tags=['5 张卡', '22 条', '7 天'], primary=False),
        dict(key='alarm', ico='⑥', name='报警诊断',
             desc='三级报警 · 4 类诊断算法 · 抗误报',
             tags=['4 张卡', '8.2 ms', '0 误报'], primary=False),
        dict(key='system', ico='⑦', name='系统信息',
             desc='地址表 · 性能指标 · 指令日志',
             tags=['5 张卡', '0.0% 丢包'], primary=False),
    ]

    dash = ['<div id="uiDash">']
    dash.append('  <div class="kpi-row">')
    for num, unit, label, cls in [
        ('10.5', ' Hz', '采集频率', 'ok'),
        ('3', ' / 3 台', '设备在线', 'pri'),
        ('7', ' 天', '数据本地存储', 'ok'),
        ('1', ' 紧急', '活动报警', 'bad'),
    ]:
        dash.append('    <div class="kpi">')
        dash.append('      <div class="n %s">%s<small>%s</small></div>' % (cls, num, unit))
        dash.append('      <div class="l">%s</div>' % label)
        dash.append('    </div>')
    dash.append('  </div>')
    dash.append('  <div class="section-title">核心模块</div>')
    dash.append('  <div class="mod-grid" id="modGridPrimary"></div>')
    dash.append('  <div class="section-title">辅助模块</div>')
    dash.append('  <div class="mod-grid" id="modGridAux"></div>')
    dash.append('</div>')

    # 找 header 的结束位置
    hdr_end = None
    for i, l in enumerate(out):
        if l.strip() == '</header>':
            hdr_end = i
            break
    if hdr_end is None:
        die('未找到 </header>')
    out[hdr_end + 1:hdr_end + 1] = dash
    print(f"✅ 已在 </header> 后插入首屏总览（{len(dash)} 行）")

    # --------------------------------------------------------
    # 第 5 步：把 MODULES 写进页面（供 app.js 读取）
    # --------------------------------------------------------
    import json
    mod_js = ('<script>window.UI_MODULES = '
              + json.dumps(MODULES, ensure_ascii=False)
              + ';</script>')
    out.insert(hdr_end + 1 + len(dash), mod_js)

    new_src = '\n'.join(out)
    io.open(SRC, 'w', encoding='utf-8').write(new_src)
    print(f"✅ 写入完成：{len(lines)} 行 → {len(out)} 行")

    # 校验
    n_mod = len(re.findall(r'data-mod="', new_src))
    print(f"   data-mod 属性共 {n_mod} 处")
    for m in MODULES:
        n = len(re.findall(r'data-mod="%s"' % m['key'], new_src))
        print(f"     {m['name']:<12} {n} 个区块")
    return 0


if __name__ == '__main__':
    sys.exit(main())