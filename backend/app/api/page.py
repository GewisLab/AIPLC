"""
前端页面 —— 单文件 HTML，含样式与脚本

设计要点：
  1. 零依赖：不用 Vue/React 打包，直接浏览器打开就能跑，
     答辩时不用担心构建失败。
  2. 实时刷新：用 WebSocket 接收后端推送，每帧更新数字与曲线。
  3. 指标可视：把「指令下发耗时 / 采集频率」直接显示在页面上，
     让评委一眼看到我们满足大赛指标。
  4. 浅色主题：与答辩现场投影环境一致，文字清晰。

页面由 FastAPI 在访问 / 时返回，不需要单独起静态服务器。
"""

PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AI+工业机器人数智化监控平台</title>
<style>
  /* ===== 配色：浅色主题，投射清晰 ===== */
  :root{
    --bg:#f5f7fa; --card:#ffffff; --border:#e3e8ef;
    --text:#1f2937; --muted:#6b7280;
    --primary:#2563eb; --primary-light:#dbeafe;
    --success:#16a34a; --success-light:#dcfce7;
    --danger:#dc2626; --danger-light:#fee2e2;
    --warn:#d97706;
  }
  *{margin:0;padding:0;box-sizing:border-box}
  body{
    font-family:"Microsoft YaHei","PingFang SC",sans-serif;
    background:var(--bg); color:var(--text);
    padding:20px; line-height:1.6;
  }
  header{
    background:var(--card); border:1px solid var(--border);
    border-radius:10px; padding:16px 20px; margin-bottom:16px;
    display:flex; justify-content:space-between; align-items:center;
    flex-wrap:wrap; gap:12px;
  }
  header h1{font-size:20px; font-weight:600}
  .sub{color:var(--muted); font-size:13px; margin-top:2px}
  .badge{
    padding:6px 14px; border-radius:20px; font-size:13px;
    font-weight:600; display:inline-flex; align-items:center; gap:6px;
  }
  .badge.on{background:var(--success-light); color:var(--success)}
  .badge.off{background:var(--danger-light); color:var(--danger)}
  .dot{width:8px;height:8px;border-radius:50%;background:currentColor}

  /* 用 minmax(0,1fr) 而不是 1fr：1fr 的隐式最小尺寸是 auto，
     遇到长中文内容时列宽会被内容顶开/压缩，导致文字挤成竖条。
     minmax(0,1fr) 允许列收缩到 0，配合卡片的 min-width:0 才能正常断行。 */
  .grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin-bottom:16px}
  @media(max-width:900px){.grid{grid-template-columns:minmax(0,1fr)}}
  .card{
    background:var(--card); border:1px solid var(--border);
    border-radius:10px; padding:16px;
    min-width:0;   /* 允许卡片在 grid 中收缩，配合上面的 minmax 使用 */
  }
  .card h2{font-size:14px;color:var(--muted);font-weight:600;margin-bottom:10px}

  /* 机械臂六关节角 */
  .joint-row{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:9px}
  @media(max-width:900px){.joint-row{grid-template-columns:repeat(3,minmax(0,1fr))}}
  @media(max-width:520px){.joint-row{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .joint{
    display:flex;align-items:baseline;gap:3px;min-width:0;
    background:var(--bg); border:1px solid var(--border);
    border-radius:8px; padding:9px 11px;
  }
  .joint-name{font-size:12px;color:var(--muted);flex-shrink:0}
  .joint-val{
    font-size:17px;font-weight:600;font-variant-numeric:tabular-nums;
    min-width:0;overflow-wrap:anywhere;
  }
  /* 机械臂速度 / 加速度（Step42：官方模块4 要求「实时显示运行速度」）*/
  .motion-grid{
    display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;
  }
  @media(max-width:900px){.motion-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  @media(max-width:520px){.motion-grid{grid-template-columns:minmax(0,1fr)}}
  .motion-box{
    min-width:0;background:var(--bg);border:1px solid var(--border);
    border-radius:8px;padding:9px 11px;
  }
  .motion-label{font-size:12px;color:var(--muted);margin-bottom:2px}
  .motion-num{
    font-size:23px;font-weight:700;font-variant-numeric:tabular-nums;
    color:var(--primary);min-width:0;overflow-wrap:anywhere;
  }
  .motion-box.idle .motion-num{color:var(--muted)}
  /* 分关节速度条：用条形长度表示快慢，比数字更直观 */
  .spd-row{
    display:grid;grid-template-columns:repeat(6,minmax(0,1fr));
    gap:9px;margin-top:9px;
  }
  @media(max-width:900px){.spd-row{grid-template-columns:repeat(3,minmax(0,1fr))}}
  @media(max-width:520px){.spd-row{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .spd-cell{
    min-width:0;background:var(--bg);border:1px solid var(--border);
    border-radius:8px;padding:8px 11px;
  }
  .spd-head{
    display:flex;justify-content:space-between;align-items:baseline;
    gap:4px;font-size:11px;color:var(--muted);min-width:0;
  }
  .spd-num{
    font-size:15px;font-weight:600;color:var(--text);
    font-variant-numeric:tabular-nums;min-width:0;overflow-wrap:anywhere;
  }
  .spd-bar{
    height:4px;background:var(--border);border-radius:2px;
    margin-top:6px;overflow:hidden;
  }
  .spd-fill{height:100%;width:0;background:var(--primary);border-radius:2px;
    transition:width .18s linear}
  .value{font-size:30px;font-weight:700;color:var(--primary)}
  .unit{font-size:14px;color:var(--muted);margin-left:4px;font-weight:400}
  canvas{width:100%;height:150px;display:block}
  .btn{
    padding:10px 16px; border:none; border-radius:6px; cursor:pointer;
    font-size:14px; font-weight:600; font-family:inherit;
    background:var(--primary); color:#fff; margin:4px 6px 4px 0;
    transition:opacity .2s;
  }
  .btn:hover{opacity:.85}
  .btn.off{background:#6b7280}
  .btn.stop{background:var(--danger)}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{padding:7px 10px;text-align:left;border-bottom:1px solid var(--border)}
  th{color:var(--muted);font-weight:600;background:#fafbfc}
  .tag{
    padding:2px 8px; border-radius:4px; font-size:12px; font-weight:600;
  }
  .tag.read{background:var(--primary-light); color:var(--primary)}
  .tag.write{background:var(--success-light); color:var(--success)}
  .metric{font-size:13px;color:var(--muted);margin-top:4px}
  /* 卡片内所有长文本都要能正常断行，防止中文被挤成竖条 */
  .card h2,.card .metric,.card td,.card th,.card div{overflow-wrap:anywhere}
  .metric b{color:var(--text)}
  .ok{color:var(--success);font-weight:600}
  .bad{color:var(--danger);font-weight:600}
  #log{
    font-family:Consolas,monospace; font-size:12px;
    max-height:150px; overflow-y:auto; color:var(--muted);
  }
  #log div{padding:2px 0;border-bottom:1px dashed #eef1f5}
  .speech{
    width:100%; padding:8px 10px; margin-bottom:8px;
    border:1px solid var(--border); border-radius:6px;
    font-size:13px; font-family:inherit; box-sizing:border-box;
  }
  .speech:focus{outline:none;border-color:var(--primary)}
  #speechReply.ok{color:var(--success)}
  #speechReply.bad{color:var(--danger)}

  /* ===== 报警面板：三级配色+ 紧急级闪烁 ===== */
  .alarm-bar{
    display:flex; align-items:center; gap:10px;
    padding:12px 16px; border-radius:10px; margin-bottom:16px;
    border:2px solid var(--success); background:var(--success-light);
    transition:all .3s;
  }
  .alarm-bar.lv1{border-color:#eab308;background:#fef9c3}
  .alarm-bar.lv2{border-color:#f97316;background:#ffedd5}
  .alarm-bar.lv3{border-color:#dc2626;background:#fee2e2;
    animation:blink 1s steps(2,start) infinite}
  /* 紧急级红闪：现场最醒目的告警方式 */
  @keyframes blink{
    0%,100%{background:#fee2e2;box-shadow:0 0 0 0 rgba(220,38,38,.45)}
    50%{background:#dc2626;box-shadow:0 0 0 12px rgba(220,38,38,0)}
  }
  .alarm-bar.lv3 .alarm-title,.alarm-bar.lv3 .alarm-sub{color:#fff}
  .alarm-icon{font-size:26px;line-height:1}
  /* 关键：中间的文本块必须 flex:1 且 min-width:0。
     flex:1 让它占据剩余空间，min-width:0 允许它在空间不足时正常收缩。
     缺任何一个，长报警文案都会把 flex 子项压到内容宽度以下，
     中文会逐字换行，文字被挤成一条竖线。 */
  .alarm-info{flex:1;min-width:0}
  .alarm-title{font-size:17px;font-weight:700;color:var(--success)}
  .alarm-sub{font-size:13px;color:var(--muted);margin-top:1px;
    word-break:break-word;overflow-wrap:anywhere}
  .alarm-count{
    margin-left:auto; font-size:13px; font-weight:700;
    padding:5px 12px; border-radius:16px; white-space:nowrap;
    background:var(--success); color:#fff;
  }
  .alarm-bar.lv1 .alarm-count{background:#eab308}
  .alarm-bar.lv2 .alarm-count{background:#f97316}
  .alarm-bar.lv3 .alarm-count{background:#fff;color:#dc2626}

  /* 历史曲线区块 */
  .hist-ctl{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
  .range-btn{
    padding:5px 12px; border:1px solid var(--border); border-radius:6px;
    background:#fff; cursor:pointer; font-size:12px; font-family:inherit;
    color:var(--text); transition:all .2s;
  }
  .range-btn.on{background:var(--primary);border-color:var(--primary);color:#fff}
  .range-btn:hover{border-color:var(--primary)}
  .hist-stat{
    font-size:12px; color:var(--muted); margin-top:8px;
    display:flex; gap:16px; flex-wrap:wrap;
  }
  .hist-stat b{color:var(--text)}
  canvas.hist{height:180px}

  /* 趋势分析 */
  .trend-ctl{
    display:flex;gap:7px;align-items:center;flex-wrap:wrap;
    margin-bottom:11px;
  }
  .trend-level{
    margin-left:auto;font-size:12px;font-weight:700;
    padding:4px 11px;border-radius:12px;
  }
  .trend-level.ok{background:#ecfdf5;color:#065f46;border:1px solid #a7f3d0}
  .trend-level.warn{background:#fffbeb;color:#92400e;border:1px solid #fde68a}
  .trend-level.err{background:#fef2f2;color:#991b1b;border:1px solid #fecaca}
  .trend-grid{
    display:grid;grid-template-columns:repeat(3,1fr);gap:9px;
  }
  .trend-item{
    border:1px solid var(--border);border-radius:8px;
    padding:10px 11px;background:#fafbfc;
  }
  .trend-item.warn{background:#fffbeb;border-color:#fde68a}
  .trend-item.err{background:#fef2f2;border-color:#fecaca}
  .trend-item.susp{background:#f5f3ff;border-color:#ddd6fe}
  .trend-hd{
    display:flex;align-items:center;justify-content:space-between;
    margin-bottom:6px;
  }
  .trend-name{font-size:13px;font-weight:700}
  .trend-dir{
    font-size:10px;padding:2px 7px;border-radius:9px;
    background:#e0e7ff;color:#3730a3;
  }
  .trend-cur{font-size:18px;font-weight:700;line-height:1.2}
  .trend-cur small{font-size:11px;font-weight:400;color:var(--muted)}
  .trend-rows{
    margin-top:7px;font-size:11px;color:var(--muted);
    display:flex;flex-direction:column;gap:3px;
  }
  .trend-rows b{color:var(--text)}
  .trend-pred{
    margin-top:7px;padding-top:6px;
    border-top:1px dashed var(--border);
    font-size:11px;
  }
  .trend-alert{
    margin-top:7px;padding:5px 7px;border-radius:5px;
    font-size:11px;line-height:1.5;
  }
  .trend-alert.warn{background:#fef3c7;color:#92400e}
  .trend-alert.error{background:#fee2e2;color:#991b1b}
  .trend-alert.info{background:#eef2ff;color:#3730a3}
  .trend-why{
    font-size:11px;color:var(--muted);margin-top:9px;
    padding-top:8px;border-top:1px dashed var(--border);
  }
  @media(max-width:900px){.trend-grid{grid-template-columns:1fr}}

  /* 工业智能体 */
  .ag-row{display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap;align-items:center}
  .ag-select{
    padding:7px 9px;border:1px solid var(--border);border-radius:6px;
    font-size:12px;font-family:inherit;background:#fff;
  }
  .ag-input{
    flex:1;min-width:220px;padding:8px 10px;
    border:1px solid var(--border);border-radius:6px;
    font-size:13px;font-family:inherit;
  }
  .ag-input:focus{outline:none;border-color:var(--primary)}
  .ag-stage{margin-bottom:10px}
  .ag-stage-title{
    font-size:12px;font-weight:600;margin-bottom:5px;
    display:flex;align-items:center;gap:6px;
  }
  .ag-num{
    width:18px;height:18px;border-radius:50%;
    background:var(--primary);color:#fff;
    font-size:11px;display:inline-flex;
    align-items:center;justify-content:center;flex-shrink:0;
  }
  .ag-box{
    border:1px solid var(--border);border-radius:8px;
    padding:10px 12px;background:#fafbfc;font-size:12px;
  }
  .ag-box.ok{background:#f0fdf4;border-color:#bbf7d0}
  .ag-box.warn{background:#fff7ed;border-color:#fed7aa}
  .ag-box.bad{background:#fef2f2;border-color:#fecaca}
  .ag-params{
    display:flex;flex-wrap:wrap;gap:6px;margin-top:4px;
  }
  .ag-chip{
    padding:3px 9px;border-radius:12px;font-size:11px;
    background:#eef2ff;color:#4338ca;font-weight:600;
  }
  .ag-chip.clamped{background:#fee2e2;color:#dc2626}
  .code-box{
    font-family:Consolas,'Courier New',monospace;
    font-size:11.5px;line-height:1.7;
    background:#1e293b;color:#e2e8f0;
    padding:10px 12px;border-radius:6px;
    max-height:200px;overflow:auto;
    white-space:pre;min-width:0;
  }
  .code-box .cmt{color:#64748b}
  .caps-grid{
    display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
    gap:8px;font-size:12px;
  }
  .caps-card{
    border:1px solid var(--border);border-radius:6px;
    padding:8px 10px;background:#fafbfc;
  }
  .caps-card b{color:var(--primary)}

  /* 设备联调区（官方 2.2.2 手动输入IP+一键断连 / 2.2.3 ≥3台设备） */
  .dev-toolbar{
    display:flex;gap:8px;align-items:center;flex-wrap:wrap;
    margin-bottom:10px;
  }
  .dev-list{display:flex;flex-direction:column;gap:7px}
  .dev-item{
    display:flex;align-items:center;gap:9px;
    padding:8px 10px;border:1px solid var(--border);
    border-radius:7px;background:#fafbfc;
  }
  .dev-item.cur{border-color:var(--primary);background:#eff6ff}
  .dev-dot{
    width:9px;height:9px;border-radius:50%;
    background:#cbd5e1;flex-shrink:0;
  }
  .dev-dot.on{background:var(--success);box-shadow:0 0 0 3px rgba(22,163,74,.15)}
  .dev-info{flex:1;min-width:0}
  .dev-name{font-size:13px;font-weight:600}
  .dev-target{
    font-size:11px;color:var(--muted);font-family:ui-monospace,monospace;
    overflow-wrap:anywhere;
  }
  .dev-role{
    font-size:10px;padding:2px 6px;border-radius:9px;
    background:#e0e7ff;color:#3730a3;flex-shrink:0;
  }
  .dev-lat{font-size:11px;color:var(--muted);flex-shrink:0}
  .dev-btn{
    padding:5px 10px;font-size:11px;border-radius:5px;
    border:1px solid var(--border);background:#fff;
    cursor:pointer;font-family:inherit;flex-shrink:0;
  }
  .dev-btn:hover{border-color:var(--primary);color:var(--primary)}
  .dev-btn.pri{background:var(--primary);color:#fff;border-color:var(--primary)}
  .dev-btn.warn{border-color:#f59e0b;color:#b45309}
  .dev-btn:disabled{opacity:.5;cursor:not-allowed}
  .dev-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:9px}
  .dev-field{display:flex;flex-direction:column;gap:3px}
  .dev-field label{font-size:11px;color:var(--muted)}
  .dev-field input{
    padding:6px 8px;border:1px solid var(--border);
    border-radius:5px;font-size:12px;font-family:inherit;
  }
  .dev-field input:focus{outline:none;border-color:var(--primary)}
  .dev-sw{
    display:flex;align-items:center;justify-content:space-between;
    padding:8px 10px;border:1px solid var(--border);
    border-radius:7px;background:#fafbfc;
  }
  .dev-sw-name{font-size:12px;font-weight:600}
  .dev-sw-hint{font-size:10px;color:var(--muted);margin-top:1px}
  .dev-stat{
    display:flex;gap:14px;flex-wrap:wrap;margin-top:9px;
    padding-top:9px;border-top:1px dashed var(--border);
    font-size:11px;color:var(--muted);
  }
  .dev-stat b{color:var(--text)}
  .dev-ok{color:var(--success);font-weight:600}
  .dev-bad{color:var(--danger);font-weight:600}
  .dev-msg{
    margin-top:8px;padding:7px 9px;border-radius:6px;
    font-size:12px;display:none;
  }
  .dev-msg.show{display:block}
  .dev-msg.ok{background:#ecfdf5;color:#065f46;border:1px solid #a7f3d0}
  .dev-msg.bad{background:#fef2f2;color:#991b1b;border:1px solid #fecaca}
  @media(max-width:640px){.dev-grid{grid-template-columns:1fr}}

  /* 三层校验与冲突展示 */
  .ag-layer{
    display:flex;align-items:center;gap:8px;
    padding:6px 9px;border-radius:6px;margin-bottom:5px;
    background:#f3f4f6;border-left:3px solid #9ca3af;
  }
  .ag-layer.pass{background:#ecfdf5;border-left-color:#16a34a}
  .ag-layer.fail{background:#fef2f2;border-left-color:#dc2626}
  .ag-layer.warn{background:#fffbeb;border-left-color:#f59e0b}
  .ag-layer-name{font-size:12px;font-weight:600;flex-shrink:0}
  .ag-layer-desc{
    font-size:11px;color:var(--muted);flex:1;min-width:0;
    overflow-wrap:anywhere;
  }
  .ag-layer-mark{font-size:12px;font-weight:700;flex-shrink:0}
  .ag-layer.pass .ag-layer-mark{color:#16a34a}
  .ag-layer.fail .ag-layer-mark{color:#dc2626}
  .ag-layer.warn .ag-layer-mark{color:#d97706}
  .ag-deploy{
    margin-top:8px;padding:8px 10px;border-radius:7px;
    font-size:12px;font-weight:600;text-align:center;
  }
  .ag-deploy.ok{background:#ecfdf5;color:#065f46;border:1px solid #a7f3d0}
  .ag-deploy.bad{background:#fef2f2;color:#991b1b;border:1px solid #fecaca}
  .ag-cf{
    border:1px solid #fecaca;border-radius:6px;
    padding:8px 10px;margin-bottom:6px;background:#fef7f7;
  }
  .ag-cf.warn{background:#fffbeb;border-color:#fde68a}
  .ag-cf-head{
    display:flex;align-items:center;gap:6px;
    font-size:12px;font-weight:700;margin-bottom:3px;
  }
  .ag-cf-tag{
    font-size:10px;padding:1px 6px;border-radius:8px;
    background:#fee2e2;color:#991b1b;
  }
  .ag-cf.warn .ag-cf-tag{background:#fef3c7;color:#92400e}
  .ag-cf-msg{font-size:11px;color:#374151;line-height:1.5;overflow-wrap:anywhere}
  .ag-cf-fix{
    font-size:11px;color:#6b7280;margin-top:3px;
    padding-left:11px;border-left:2px solid #e5e7eb;
  }
  .ag-io-tb{width:100%;border-collapse:collapse;font-size:11px}
  .ag-io-tb th,.ag-io-tb td{
    padding:3px 6px;border-bottom:1px solid #f0f0f0;text-align:left;
  }
  .ag-io-tb th{color:var(--muted);font-weight:600}
  .ag-io-tb td:first-child{
    font-family:ui-monospace,monospace;font-weight:600;color:#2563eb;
  }

  /* 知识问答区 */
  .ask-box{display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap}
  .ask-input{
    flex:1;min-width:200px;padding:8px 10px;
    border:1px solid var(--border); border-radius:6px;
    font-size:13px; font-family:inherit;
  }
  .ask-input:focus{outline:none;border-color:var(--primary)}
  .ans-box{
    border:1px solid var(--border); border-radius:8px;
    padding:12px 14px; background:#fafbfc; margin-bottom:10px;
  }
  .ans-box.empty{color:var(--muted);text-align:center;padding:22px 14px}
  .ans-title{font-size:14px;font-weight:600;margin-bottom:6px;color:var(--text)}
  .ans-text{font-size:13px;line-height:1.7;white-space:pre-wrap;
    color:#374151;word-break:break-word;overflow-wrap:anywhere}
  .ans-steps{
    margin-top:10px; padding-top:10px;
    border-top:1px dashed var(--border);
  }
  .ans-steps .st-title{font-size:12px;font-weight:600;color:var(--primary);
    margin-bottom:6px}
  .ans-steps ol{margin:0;padding-left:20px;font-size:13px;line-height:1.8}
  .ans-refs{margin-top:8px;font-size:11px;color:var(--muted)}
  .ai-badge{
    display:inline-block; margin-top:8px; padding:3px 9px;
    border-radius:10px; font-size:11px; font-weight:600;
    background:var(--primary-light); color:var(--primary);
  }
  .ai-badge.wait{background:#fef3c7;color:#b45309}
  .kb-list{max-height:300px;overflow-y:auto;font-size:12px}
  .kb-item{
    padding:7px 9px; border-bottom:1px solid var(--border);
    cursor:pointer; transition:background .15s;
  }
  .kb-item:hover{background:#f0f7ff}
  .kb-cat{
    display:inline-block;padding:1px 6px;border-radius:3px;
    font-size:10px;font-weight:600;margin-right:5px;
  }
  .kb-cat.c1{background:#dbeafe;color:#2563eb}
  .kb-cat.c2{background:#dcfce7;color:#16a34a}
  .kb-cat.c3{background:#fee2e2;color:#dc2626}

  /* 报警条目 */
  .alarm-item{
    border-left:4px solid var(--border); border-radius:6px;
    padding:9px 12px; margin-bottom:8px; background:#fafbfc;
    font-size:13px;
  }
  .alarm-item.lv1{border-left-color:#eab308;background:#fefce8}
  .alarm-item.lv2{border-left-color:#f97316;background:#fff7ed}
  .alarm-item.lv3{border-left-color:#dc2626;background:#fef2f2}
  .alarm-item .ai-top{
    display:flex; align-items:center; gap:8px; margin-bottom:4px;
    flex-wrap:wrap;
  }
  .alarm-item .ai-name{font-weight:700;font-size:13px}
  /* 报警方式标签靠右但不参与压缩，长文本时自动换行到下一行 */
  .alarm-item .ai-method{
    margin-left:auto; font-size:11px; color:#6b7280; text-align:right;
    flex-shrink:0; max-width:100%;
  }
  /* 长文案（故障说明、处置指引）必须能正常断行，
     否则在窄屏或长文本下会被 flex 压成竖条 */
  .alarm-item .ai-detail{color:#4b5563;line-height:1.5;
    word-break:break-word;overflow-wrap:anywhere}
  .alarm-item .ai-guide{
    margin-top:6px; padding-top:6px; border-top:1px dashed #e5e7eb;
    font-size:12px; color:var(--muted); white-space:pre-line;
    word-break:break-word;overflow-wrap:anywhere;
  }
  .alarm-item .ai-meta{
    font-size:11px; color:var(--muted); margin-top:4px;
  }
  .lvl-tag{
    padding:2px 8px; border-radius:4px; font-size:11px;
    font-weight:700; color:#fff;
  }
  .empty-ok{color:var(--success);font-size:13px;padding:10px 0}
  /* 演示按钮组 */
  .sim-grid{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
  .sim-btn{
    padding:6px 11px; border:1px solid var(--border); border-radius:6px;
    background:#fff; cursor:pointer; font-size:12px; font-family:inherit;
    color:var(--text); transition:all .2s;
  }
  .sim-btn:hover{border-color:var(--primary);color:var(--primary)}
  .sim-btn.danger:hover{border-color:var(--danger);color:var(--danger)}
  /* 报警历史表格 */
  .hist-table{font-size:12px;max-height:180px;overflow-y:auto}
  .hist-table th,.hist-table td{padding:5px 8px}
</style>
</head>
<body>

<header>
  <div>
    <h1>AI+工业机器人数智化监控平台</h1>
    <div class="sub" id="target">Modbus TCP · 从站 ID 1 · 字节序 ABCD</div>
  </div>
  <div style="text-align:right">
    <span class="badge off" id="connBadge"><span class="dot"></span><span id="connText">连接中…</span></span>
    <div class="metric">采集频率 <b id="hz">0.0</b> Hz<span id="hzOk"></span></div>
  </div>
</header>

<div class="grid">
  <div class="card">
    <h2>温度 temp_1</h2>
    <div><span class="value" id="temp">--</span><span class="unit">℃</span></div>
    <canvas id="cTemp" height="150"></canvas>
    <div class="metric">HR 100~101 · REAL · 只读</div>
  </div>
  <div class="card">
    <h2>电压 voltage_1</h2>
    <div><span class="value" id="volt">--</span><span class="unit">V</span></div>
    <canvas id="cVolt" height="150"></canvas>
    <div class="metric">HR 102~103 · REAL · 只读</div>
  </div>
  <div class="card">
    <h2>电流 current_1</h2>
    <div><span class="value" id="curr">--</span><span class="unit">A</span></div>
    <canvas id="cCurr" height="150"></canvas>
    <div class="metric">HR 104~105 · REAL · 只读</div>
  </div>
</div>

<div class="card" style="margin-bottom:16px">
  <h2>机械臂关节位置</h2>
  <div class="joint-row" id="jointRow">
    <div class="joint"><span class="joint-name">A1</span><span class="joint-val" id="j1">--</span><span class="unit">°</span></div>
    <div class="joint"><span class="joint-name">A2</span><span class="joint-val" id="j2">--</span><span class="unit">°</span></div>
    <div class="joint"><span class="joint-name">A3</span><span class="joint-val" id="j3">--</span><span class="unit">°</span></div>
    <div class="joint"><span class="joint-name">A4</span><span class="joint-val" id="j4">--</span><span class="unit">°</span></div>
    <div class="joint"><span class="joint-name">A5</span><span class="joint-val" id="j5">--</span><span class="unit">°</span></div>
    <div class="joint"><span class="joint-name">A6</span><span class="joint-val" id="j6">--</span><span class="unit">°</span></div>
  </div>
  <div class="metric" id="jointMeta">HR 0~11 · 孪生软件写入 · 2Hz 采集</div>
</div>

<div class="card" style="margin-bottom:16px">
  <h2>机械臂运行速度</h2>
  <div class="motion-grid">
    <div class="motion-box" id="boxSpeed">
      <div class="motion-label">最大关节速度</div>
      <div class="motion-num" id="spMax">--</div>
    </div>
    <div class="motion-box" id="boxSpeedSum">
      <div class="motion-label">六关节速度合计</div>
      <div class="motion-num" id="spSum">--</div>
    </div>
    <div class="motion-box" id="boxAccel">
      <div class="motion-label">最大关节加速度</div>
      <div class="motion-num" id="acMax">--</div>
    </div>
  </div>
  <div class="spd-row">
    <div class="spd-cell"><div class="spd-head"><span>A1</span><span class="spd-num" id="vs1">--</span></div><div class="spd-bar"><div class="spd-fill" id="vb1"></div></div></div>
    <div class="spd-cell"><div class="spd-head"><span>A2</span><span class="spd-num" id="vs2">--</span></div><div class="spd-bar"><div class="spd-fill" id="vb2"></div></div></div>
    <div class="spd-cell"><div class="spd-head"><span>A3</span><span class="spd-num" id="vs3">--</span></div><div class="spd-bar"><div class="spd-fill" id="vb3"></div></div></div>
    <div class="spd-cell"><div class="spd-head"><span>A4</span><span class="spd-num" id="vs4">--</span></div><div class="spd-bar"><div class="spd-fill" id="vb4"></div></div></div>
    <div class="spd-cell"><div class="spd-head"><span>A5</span><span class="spd-num" id="vs5">--</span></div><div class="spd-bar"><div class="spd-fill" id="vb5"></div></div></div>
    <div class="spd-cell"><div class="spd-head"><span>A6</span><span class="spd-num" id="vs6">--</span></div><div class="spd-bar"><div class="spd-fill" id="vb6"></div></div></div>
  </div>
  <div class="metric" id="motionMeta">有限差分法实时解算 · 2Hz · 不额外占用通信报文</div>
</div>

<div class="alarm-bar" id="alarmBar">
  <span class="alarm-icon" id="alarmIcon">✅</span>
  <div class="alarm-info">
    <div class="alarm-title" id="alarmTitle">系统正常</div>
    <div class="alarm-sub" id="alarmSub">全部参数在正常范围内，无活动报警</div>
  </div>
  <span class="alarm-count" id="alarmCount">0 条报警</span>
</div>

<div class="grid">
  <div class="card" style="grid-column:1/-1">
    <h2>设备联调</h2>
    <div class="dev-toolbar">
      <button class="dev-btn pri" onclick="connectAllDevs()">一键连接全部</button>
      <button class="dev-btn warn" onclick="disconnectAllDevs()">一键断开全部</button>
      <button class="dev-btn" onclick="sendCoordinated()">多设备协同动作</button>
      <button class="dev-btn" onclick="showAddProfile()">新增设备档案</button>
    </div>
    <div class="dev-list" id="devList">加载中…</div>
    <div class="dev-stat" id="devStat"></div>
    <div class="dev-msg" id="devMsg"></div>

    <div id="devAddBox" style="display:none;margin-top:11px;padding-top:11px;border-top:1px dashed var(--border)">
      <div class="dev-grid">
        <div class="dev-field"><label>设备名称</label><input id="pfName" placeholder="如 现场西门子PLC"></div>
        <div class="dev-field"><label>IP 地址</label><input id="pfHost" placeholder="192.168.1.10" value="127.0.0.1"></div>
        <div class="dev-field"><label>端口</label><input id="pfPort" placeholder="502" value="502"></div>
        <div class="dev-field"><label>从站号</label><input id="pfSlave" placeholder="1" value="1"></div>
        <div class="dev-field"><label>设备角色</label>
          <select id="pfRole" class="ag-select">
            <option value="plc">PLC 控制单元</option>
            <option value="robot">工业机器人</option>
            <option value="sensor">传感器</option>
          </select>
        </div>
        <div class="dev-field"><label>备注</label><input id="pfNote" placeholder="可选"></div>
      </div>
      <div style="margin-top:8px;display:flex;gap:8px">
        <button class="dev-btn pri" onclick="saveProfile()">保存档案</button>
        <button class="dev-btn" onclick="showAddProfile(false)">取消</button>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>现场外设</h2>
    <div style="display:flex;flex-direction:column;gap:8px">
      <div class="dev-sw">
        <div><div class="dev-sw-name">现场指示灯</div><div class="dev-sw-hint">写 Coil 3</div></div>
        <button class="dev-btn" id="swLight" onclick="togglePeripheral('indicator_light')">OFF</button>
      </div>
      <div class="dev-sw">
        <div><div class="dev-sw-name">风扇</div><div class="dev-sw-hint">写 Coil 4</div></div>
        <button class="dev-btn" id="swFan" onclick="togglePeripheral('fan')">OFF</button>
      </div>
    </div>
    <div class="dev-stat" id="periStat"></div>
  </div>
</div>

<div class="grid">
  <div class="card">
    <h2>工业智能体</h2>
    <div class="ag-row">
      <select class="ag-select" id="agPlc"></select>
      <select class="ag-select" id="agRobot"></select>
    </div>
    <div class="ag-row">
      <input id="agInput" class="ag-input"
             placeholder="说工艺需求，比如：帮我把工件抓起来，速度150，夹持力45牛"
             onkeydown="if(event.key==='Enter') runAgent()">
      <button class="btn" onclick="runAgent()">生成程序</button>
    </div>
    <div class="sim-grid">
      <button class="sim-btn" onclick="quick('帮我把工件抓起来，速度150，夹持力45牛')">物料搬运</button>
      <button class="sim-btn" onclick="quick('更换到3号工具，速度60')">机械手更换</button>
      <button class="sim-btn" onclick="quick('给工件涂胶，胶量0.8毫升，半径50，圆形轨迹')">圆弧涂胶</button>
      <button class="sim-btn" onclick="quick('给工件点焊，电流120安，时间0.5秒')">焊接</button>
      <button class="sim-btn" onclick="quick('移动到x300 y100 z50')">移动</button>
      <button class="sim-btn danger" onclick="quick('把速度调到 9999 抓取工件')">越界演示</button>
    </div>

    <div class="ag-stage">
      <div class="ag-stage-title"><span class="ag-num">1</span>意图理解</div>
      <div class="ag-box" id="agParse">待输入</div>
    </div>
    <div class="ag-stage">
      <div class="ag-stage-title"><span class="ag-num">2</span>安全校验</div>
      <div class="ag-box" id="agSafe">待输入</div>
    </div>
    <div class="ag-stage">
      <div class="ag-stage-title"><span class="ag-num">3</span>PLC 程序</div>
      <div class="code-box" id="agCode">待生成</div>
    </div>
    <div class="ag-stage">
      <div class="ag-stage-title"><span class="ag-num">4</span>机器人指令</div>
      <div class="ag-box" id="agRobot2">待生成</div>
    </div>
    <div class="ag-stage">
      <div class="ag-stage-title"><span class="ag-num">5</span>三层校验</div>
      <div class="ag-box" id="agLayers">待校验</div>
      <div id="agConflicts"></div>
    </div>
    <div class="ag-stage">
      <div class="ag-stage-title">
        <span class="ag-num">6</span>IO 端口映射表
        <span style="font-weight:400;font-size:11px;color:var(--muted)">
          现场照此接线</span>
      </div>
      <div class="ag-box" id="agIoMap">待生成</div>
    </div>
  </div>

  <div class="card">
    <h2>支持型号</h2>
    <div class="caps-grid" id="agCaps">加载中…</div>
    <h2 style="margin-top:14px">工艺动作与安全范围</h2>
    <div class="metric" id="agActions" style="max-height:220px;overflow-y:auto">
      加载中…
    </div>
    <div class="metric" style="margin-top:10px" id="agStat">—</div>
  </div>
</div>

<div class="grid">
  <div class="card">
    <h2>知识问答</h2>
    <div class="ask-box">
      <input id="askInput" class="ask-input"
             placeholder="问点专业的，比如：伺服报警 AL.E001 怎么办"
             onkeydown="if(event.key==='Enter') doAsk()">
      <button class="btn" onclick="doAsk()">提问</button>
    </div>
    <div class="ans-box empty" id="ansBox">
      输入问题，或点击右侧知识条目快速查看
    </div>
    <div class="metric" id="kbStat">加载中…</div>
  </div>

  <div class="card">
    <h2>知识条目</h2>
    <div class="kb-list" id="kbList">加载中…</div>
  </div>
</div>

<div class="grid">
  <div class="card">
    <h2>历史曲线</h2>
    <div class="hist-ctl">
      <button class="range-btn on" onclick="loadHistory(1)" id="rb1">1 小时</button>
      <button class="range-btn" onclick="loadHistory(24)" id="rb24">24 小时</button>
      <button class="range-btn" onclick="loadHistory(168)" id="rb168">7 天</button>
      <button class="range-btn" onclick="exportCsv()" style="margin-left:auto">导出 CSV</button>
    </div>
    <canvas id="cHistTemp" class="hist" height="180"></canvas>
    <canvas id="cHistCurr" class="hist" height="180"></canvas>
    <div class="hist-stat">
      <span>数据点数 <b id="hPoints">0</b></span>
      <span>查询耗时 <b id="hMs">--</b></span>
      <span>已存时长 <b id="hSpan">--</b></span>
      <span>数据库 <b id="hSize">--</b></span>
    </div>
  </div>

  <div class="card" style="grid-column:1/-1">
    <h2>趋势分析</h2>
    <div class="trend-ctl">
      <span style="font-size:12px;color:var(--muted)">预测未来</span>
      <button class="range-btn" onclick="loadTrend(6, 15)">15 分钟</button>
      <button class="range-btn on" onclick="loadTrend(6, 30)">30 分钟</button>
      <button class="range-btn" onclick="loadTrend(6, 60)">1 小时</button>
      <button class="range-btn" onclick="loadTrend(24, 60)">6 小时数据</button>
      <span id="trendLevel" class="trend-level"></span>
    </div>
    <div class="trend-grid" id="trendGrid">加载中…</div>
    <div class="hist-stat" id="trendStat"></div>
    <div id="trendAlerts"></div>
  </div>

  <div class="card">
    <h2>存储状态</h2>
    <div class="metric">
      保留期<b id="stRetention">--</b> 天
      <span id="stRetentionOk"></span>
    </div>
    <div class="metric">
      已存记录 <b id="stRecords">--</b> 条
    </div>
    <div class="metric">
      最早数据 <b id="stOldest">--</b>
    </div>
    <div class="metric">
      最新数据 <b id="stNewest">--</b>
    </div>
    <div class="metric">
      存储频率 <b id="stRate">--</b> Hz
    </div>
    <div class="metric" style="margin-top:8px">
      故障时段分布 <b id="stAlarms">--</b>
    </div>
    <div class="metric">
      丢弃条数 <b id="stDropped">0</b>
    </div>
  </div>
</div>

<div class="grid">
  <div class="card">
    <h2>控制面板</h2>
    <button class="btn" onclick="cmd('robot_on')">启动机器人</button>
    <button class="btn stop" onclick="cmd('robot_off')">停止机器人</button>
    <br>
    <button class="btn" onclick="cmd('gripper_close')">夹爪闭合</button>
    <button class="btn off" onclick="cmd('gripper_open')">夹爪张开</button>
    <div class="metric" style="margin-top:10px">
      物料信号 material_arrived：<b id="mat">--</b>
    </div>

    <h2 style="margin-top:16px">中文口令</h2>
    <div class="metric" style="margin-bottom:8px" id="aiBadge">AI 状态加载中…</div>
    <input id="speech" class="speech" placeholder="试试说：那台机器赶紧停下来吧"
           onkeydown="if(event.key==='Enter') speak()">
    <button class="btn" onclick="speak()">说出指令</button>
    <div class="metric" id="speechReply" style="margin-top:8px">
      试试：那台机器赶紧停下来吧 / 让爪子松开一点 / 现在什么情况
    </div>
  </div>

  <div class="card">
    <h2>报警面板</h2>
    <div id="alarmList"><div class="empty-ok">✅ 暂无活动报警</div></div>

    <h2 style="margin-top:14px">故障演示</h2>
    <div class="metric" style="margin-bottom:6px">
      一键注入模拟故障，验证诊断与报警链路
    </div>
    <div class="sim-grid">
      <button class="sim-btn" onclick="sim('warm')">温度 75℃ 提示级</button>
      <button class="sim-btn" onclick="sim('hot')">温度 85℃ 警告级</button>
      <button class="sim-btn danger" onclick="sim('overheat')">温度 100℃ 紧急级</button>
      <button class="sim-btn danger" onclick="sim('overload')">电流 22A 过载</button>
      <button class="sim-btn danger" onclick="sim('lowvolt')">电压 175V 欠压</button>
      <button class="sim-btn danger" onclick="sim('collide')">电流突升 碰撞</button>
      <button class="sim-btn danger" onclick="sim('commbreak')">通信中断</button>
      <button class="sim-btn" onclick="sim('recover')">✓ 恢复</button>
    </div>
    <div class="sim-grid">
      <button class="sim-btn" onclick="toggleSound()" id="soundBtn">🔇 声音报警：关</button>
      <button class="sim-btn" onclick="loadAlarmHistory()">刷新报警历史</button>
      <button class="sim-btn" onclick="resetAlarms()">清空历史</button>
    </div>

    <h2 style="margin-top:14px">诊断算法</h2>
    <div id="ruleList" class="metric">加载中…</div>
  </div>

  <div class="card">
    <h2>地址表</h2>
    <table>
      <thead><tr><th>变量名</th><th>类型</th><th>地址</th><th>方向</th><th>含义</th></tr></thead>
      <tbody id="addrBody"></tbody>
    </table>
  </div>

  <div class="card">
    <h2>性能指标</h2>
    <div class="metric">
      指令下发耗时（要求 ≤100ms）：<b id="cmdMs">--</b> <span id="cmdMsOk"></span>
    </div>
    <div class="metric">
      状态回传耗时（要求 ≤200ms）：<b id="latMs">--</b> <span id="latMsOk"></span>
    </div>
    <div class="metric">
      采集频率（要求 ≥10Hz）：<b id="hz2">--</b> <span id="hz2Ok"></span>
    </div>
    <div class="metric">总采样数：<b id="total">0</b>　错误数：<b id="errs">0</b></div>
    <h2 style="margin-top:14px">报警指标</h2>
    <div class="metric">
      异常识别耗时（要求 ≤1000ms）：<b id="diagMs">--</b>
    </div>
    <div class="metric">
      报警总数：<b id="alarmTotal">0</b>　自动停机：<b id="autoStop">0</b> 次
    </div>
    <h2 style="margin-top:14px">报警历史</h2>
    <div class="hist-table">
      <table>
        <thead><tr><th>时间</th><th>级别</th><th>故障</th><th>说明</th></tr></thead>
        <tbody id="histBody">
          <tr><td colspan="4" style="color:var(--muted)">暂无记录</td></tr>
        </tbody>
      </table>
    </div>
    <h2 style="margin-top:14px">指令日志</h2>
    <div id="log"></div>
  </div>
</div>

<script>
/* ================= 鉴权 fetch 拦截（Step53）=================
   后端在 </head> 前注入了 window.__AUTH_TOKEN__。
   这里统一劫持 fetch，让所有写操作自动带上 token——
   比逐个改 15 处 fetch 调用可靠得多，且漏不掉。
   ---------------------------------------------------------- */
(function(){
  const _tok = window.__AUTH_TOKEN__;
  if(!_tok) return;                    // 后端未注入（鉴权关闭）则不拦截
  const _orig = window.fetch.bind(window);
  window.fetch = function(input, init){
    try{
      let url = (typeof input === 'string') ? input : (input && input.url);
      const method = ((init && init.method) ||
                      (input && input.method) || 'GET').toUpperCase();
      // 只给写操作加 token，读接口加了也是浪费
      if(url && url.startsWith('/api/') && method !== 'GET' && method !== 'HEAD'){
        init = init || {};
        const h = new Headers(init.headers || {});
        h.set('X-Auth-Token', _tok);
        init.headers = h;
        input = (typeof input === 'string') ? input : input;
      }
    }catch(e){ /* 拦截失败就退回原生行为，不影响功能 */ }
    return _orig(input, init);
  };
})();

/* ================= 全局状态 ================= */
let ws = null;                 // WebSocket 连接
const history = { temp:[], volt:[], curr:[] };  // 曲线数据，最多 60 点
const MAX_POINTS = 60;

/* ---- 报警相关状态 ---- */
let soundOn = false;           // 声音报警开关（默认关，避免扰民）
let lastWorst = 'NORMAL';      // 上一次的最高报警级别，用于边沿触发声音
let audioCtx = null;           // Web Audio 上下文

/* ================= 声音报警 =================
   用 Web Audio 现场合成警报音，不依赖任何音频文件，
   这样整个项目依然是零依赖单文件。 */
function beep(freq, dur, type){
  try{
    if(!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.type = type || 'sine';
    o.frequency.value = freq;
    g.gain.value = 0.15;
    o.connect(g); g.connect(audioCtx.destination);
    const now = audioCtx.currentTime;
    g.gain.setValueAtTime(0.15, now);
    g.gain.exponentialRampToValueAtTime(0.001, now + dur);
    o.start(now); o.stop(now + dur);
  }catch(e){ /* 浏览器不支持音频时静默降级 */ }
}

function playAlarmSound(level){
  if(!soundOn || level === 'NORMAL') return;
  if(level === 'HINT'){
    beep(660, 0.15);                        // 提示级：短促一声
  } else if(level === 'WARNING'){
    beep(520, 0.22); beep(520, 0.22);       // 警告级：两声，节拍平缓
  } else if(level === 'CRITICAL'){
    // 紧急级：高频连续急促鸣叫，最醒目
    beep(950, 0.12); setTimeout(()=>beep(950,0.12), 150);
    setTimeout(()=>beep(950,0.12), 300);
  }
}

function toggleSound(){
  soundOn = !soundOn;
  const b = document.getElementById('soundBtn');
  b.textContent = soundOn ? '🔊 声音报警：开' : '🔇 声音报警：关';
  b.style.borderColor = soundOn ? '#dc2626' : '';
  b.style.color = soundOn ? '#dc2626' : '';
  if(soundOn){ audioCtx = null; beep(700, 0.08); }
  addLog(soundOn ? '声音报警已开启' : '声音报警已关闭', true);
}

/* ================= 工具函数 ================= */
function drawChart(canvasId, data, color, unit){
  const c = document.getElementById(canvasId);
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = 150;
  c.width = w * dpr; c.height = h * dpr;
  const ctx = c.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  if(data.length < 2) return;

  // 取数据范围，留 10% 余量避免曲线贴边
  let min = Math.min(...data), max = Math.max(...data);
  if(max - min < 1e-6){ min -= 1; max += 1; }
  const pad = (max - min) * 0.1; min -= pad; max += pad;

  // 网格
  ctx.strokeStyle = '#eef1f5'; ctx.lineWidth = 1;
  for(let i = 1; i < 4; i++){
    const y = h / 4 * i;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
  }

  // 曲线
  ctx.strokeStyle = color; ctx.lineWidth = 2;
  ctx.beginPath();
  data.forEach((v, i) => {
    const x = w / (MAX_POINTS - 1) * i;
    const y = h - (v - min) / (max - min) * h;
    i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
  });
  ctx.stroke();

  // 当前值标签
  const last = data[data.length - 1];
  const ly = h - (last - min) / (max - min) * h;
  ctx.fillStyle = color;
  ctx.beginPath(); ctx.arc(w - 4, ly, 3, 0, Math.PI*2); ctx.fill();
  ctx.fillStyle = '#6b7280'; ctx.font = '11px sans-serif';
  ctx.fillText(unit, 4, 12);
}

function push(arr, v){
  arr.push(v);
  if(arr.length > MAX_POINTS) arr.shift();
}

/* 日志输出（Step53-M2 修复：防XSS）
   ⚠️ 原来这里 d.innerHTML = `...[${t}] ${msg}`，
      msg 直接裸拼进 HTML —— 而 msg 里可能有用户口令、也有 GLM-4 的输出，
      两者都是不可信输入。输入 <img src=x onerror=alert(1)> 就会被执行。

   修复：改用 DOM API 构建节点。
   textContent 是「纯文本赋值」，浏览器会把它当字面量而非 HTML 解析，
   从根上消除了注入面 —— 比补 esc() 更可靠，
   因为它不依赖「有没有忘记调用转义函数」。 */
function addLog(msg, ok){
  const d = document.createElement('div');

  // 图标单独一个 span，样式通过 class 控制，不拼进 HTML
  const mark = document.createElement('span');
  mark.style.color = ok ? '#16a34a' : '#dc2626';
  mark.textContent = ok ? '✓' : '✗';
  d.appendChild(mark);

  const t = new Date().toLocaleTimeString();
  // 时间与内容都用 textContent，天然防注入
  d.appendChild(document.createTextNode(' [' + t + '] ' + String(msg)));

  const box = document.getElementById('log');
  box.insertBefore(d, box.firstChild);
  while(box.children.length > 30) box.removeChild(box.lastChild);
}

/* ================= 指令下发 ================= */
async function cmd(action){
  try{
    const r = await fetch('/api/command', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({action: action, value:true})
    });
    const d = await r.json();
    if(d.ok){
      addLog(`${d.action} 成功，耗时 ${d.elapsed_ms} ms`, true);
      document.getElementById('cmdMs').textContent = d.elapsed_ms + ' ms';
      const ok = d.elapsed_ms <= 100;
      document.getElementById('cmdMsOk').innerHTML =
        ok ? '<span class="ok">达标</span>' : '<span class="bad">超标</span>';
    } else {
      addLog(`${d.action} 失败：${d.error || d}`, false);
    }
  }catch(e){
    addLog('指令发送异常：' + e, false);
  }
}

/* ================= 中文口令 ================= */
async function loadAiStatus(){
  try{
    const s = await (await fetch('/api/ai-status')).json();
    const el = document.getElementById('aiBadge');
    if(s.available){
      el.innerHTML = '✅ 已接入 ' + s.provider + ' · 模型 <b>' + s.model
                    + '</b> · 已调用 ' + s.call_count + ' 次';
      el.className = 'metric ok';
    } else {
      el.textContent = '⚠️ 大模型未接入，当前使用关键词规则兜底';
      el.className = 'metric bad';
    }
  }catch(e){
    const el = document.getElementById('aiBadge');
    el.textContent = '⚠️ 无法获取AI 状态';
    el.className = 'metric bad';
  }
}

async function speak(){
  const box = document.getElementById('speech');
  const text = box.value.trim();
  if(!text){ box.focus(); return; }
  try{
    const r = await fetch('/api/speak', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({text: text})
    });
    const d = await r.json();
    const el = document.getElementById('speechReply');

    // 显示识别来源与置信度，让评委看到 AI 确实在工作
    // 【Step53-M2 修复】src 里含 d.confidence / d.parse_ms 等后端字段，
    // 用 innerHTML 拼虽然这些字段是数字，但结构脆弱 ——
    // 一旦后端加个字符串字段就可能被注入。改用 DOM 构建。
    el.textContent = '';

    // 1) AI 回复正文 —— 用 textContent，GLM-4 输出再恶意也是纯文本
    const replyEl = document.createElement('div');
    replyEl.textContent = d.reply || '';
    el.appendChild(replyEl);

    // 2) 换行
    el.appendChild(document.createElement('br'));

    // 3) 来源标注（结构固定，用 DOM 构建而非拼字符串）
    const srcEl = document.createElement('span');
    if(d.source === 'llm'){
      srcEl.className = 'ok';
      srcEl.textContent = 'AI 识别';
      const det = document.createElement('span');
      det.textContent = ` 置信度 ${d.confidence} · 解析 ${d.parse_ms}ms`;
      srcEl.appendChild(det);
    }else{
      srcEl.className = 'bad';
      srcEl.textContent = '关键词兜底，大模型未响应';
    }
    el.appendChild(srcEl);

    el.className = 'metric ' + (d.ok ? 'ok' : 'bad');

    // addLog 内部已用 textContent，用户口令含 HTML 也安全
    addLog(`口令「${text}」→ ${d.action}  ${d.reply}`, d.ok);
    box.value = '';
    loadAiStatus();   // 刷新调用次数
  }catch(e){
    addLog('口令发送异常：' + e, false);
  }
}

/* ================= 报警渲染 ================= */
const LV_META = {
  NORMAL:{level:0, icon:'✅', title:'系统正常', color:'#16a34a'},
  HINT:  {level:1, icon:'⚠️', title:'提示级报警', color:'#eab308'},
  WARNING:{level:2, icon:'🔶', title:'警告级报警', color:'#f97316'},
  CRITICAL:{level:3,icon:'🚨', title:'紧急级报警', color:'#dc2626'},
};

function renderAlarms(st){
  if(!st) return;
  const worst = st.worst || 'NORMAL';
  const meta = LV_META[worst] || LV_META.NORMAL;
  const alarms = st.alarms || [];

  // ---- 顶部状态条：颜色随等级变化，紧急级闪烁由 CSS 完成 ----
  const bar = document.getElementById('alarmBar');
  bar.className = 'alarm-bar' + (meta.level ? ' lv' + meta.level : '');
  document.getElementById('alarmIcon').textContent = meta.icon;
  document.getElementById('alarmTitle').textContent = meta.title;

  // 副标题：最严重那条的说明，评委一眼看清发生了什么
  let sub = '全部参数在正常范围内，无活动报警';
  if(alarms.length){
    sub = alarms[0].detail;
    if(alarms.length > 1) sub += `　等 ${alarms.length} 条`;
  }
  document.getElementById('alarmSub').textContent = sub;
  document.getElementById('alarmCount').textContent = alarms.length + ' 条报警';

  // ---- 报警条目列表 ----
  const box = document.getElementById('alarmList');
  if(!alarms.length){
    box.innerHTML = '<div class="empty-ok">✅ 暂无活动报警</div>';
  } else {
    box.innerHTML = '';
    alarms.forEach(a => {
      const lv = a.level || 1;
      const d = document.createElement('div');
      d.className = 'alarm-item lv' + lv;
      const snap = a.sensors || {};
      const meta2 = `<span class="ai-meta">${a.started_at_text} · 温度 ${snap.temp_1}℃ · 电压 ${snap.voltage_1}V · 电流 ${snap.current_1}A</span>`;
      const action = a.action
        ? `<div class="ai-meta" style="color:#dc2626">⚡ ${a.action}</div>` : '';
      d.innerHTML =
        `<div class="ai-top">`
        + `<span class="lvl-tag" style="background:${a.color}">${a.level_name}</span>`
        + `<span class="ai-name">${a.name}</span>`
        + `<span class="ai-method">${a.method}</span>`
        + `</div>`
        + `<div class="ai-detail">${a.detail}</div>`
        + meta2 + action
        + `<div class="ai-guide">处置指引：${a.guidance}</div>`;
      box.appendChild(d);
    });
  }

  // ---- 边沿触发声音：只在等级升级那一刻响，避免持续鸣叫 ----
  const rank = {NORMAL:0, HINT:1, WARNING:2, CRITICAL:3};
  if((rank[worst]||0) > (rank[lastWorst]||0)){
    playAlarmSound(worst);
    addLog(`触发${meta.title}：${sub}`, worst === 'CRITICAL');
  }
  lastWorst = worst;
}

async function sim(fault){
  try{
    const r = await fetch('/api/diagnostics/simulate', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({fault: fault})
    });
    const d = await r.json();
    if(d.ok){
      addLog(fault === 'recover'
        ? '已清除模拟故障，恢复真实数据'
        : `注入模拟故障：${d.desc}`, fault !== 'recover');
    }else{
      addLog('注入失败：' + (d.error || d), false);
    }
  }catch(e){ addLog('注入请求异常：' + e, false); }
}

async function loadRules(){
  try{
    const r = await (await fetch('/api/diagnostics/rules')).json();
    const box = document.getElementById('ruleList');
    let html = `<b>已实装 ${r.count} 类诊断算法</b><br>`;
    r.algorithms.forEach((a,i) => {
      html += `<div style="margin:5px 0;overflow-wrap:anywhere">`
        + `<span style="color:#2563eb;font-weight:600">${i+1}. ${a.name}</span>`
        + ` <span style="color:#6b7280">${a.category}</span></div>`;
    });
    html += `<div style="margin-top:8px;padding-top:6px;border-top:1px dashed #e5e7eb;color:#6b7280">`
      + `抗误报机制：${r.design.debounce}；${r.design.hysteresis}</div>`;
    box.innerHTML = html;
  }catch(e){ /* 规则加载失败不阻塞页面 */ }
}

async function loadAlarmHistory(){
  try{
    const d = await (await fetch('/api/alarms/history?limit=20')).json();
    const body = document.getElementById('histBody');
    if(!d.items || !d.items.length){
      body.innerHTML = '<tr><td colspan="4" style="color:var(--muted)">暂无记录</td></tr>';
      return;
    }
    body.innerHTML = '';
    d.items.forEach(h => {
      const tr = document.createElement('tr');
      const dur = h.ended_at ? (h.duration_ms/1000).toFixed(1) + 's'
                             : '持续中';
      tr.innerHTML = `<td>${h.started_at_text}</td>`
        + `<td><span class="lvl-tag" style="background:${h.color}">${h.level_name}</span></td>`
        + `<td>${h.name}<br><span style="color:#6b7280">${dur}</span></td>`
        + `<td>${h.detail}</td>`;
      body.appendChild(tr);
    });
  }catch(e){ /* 历史加载失败不阻塞页面 */ }
}

async function resetAlarms(){
  try{
    await fetch('/api/alarms/reset', {method:'POST'});
    loadAlarmHistory();
    addLog('报警历史已清空', true);
  }catch(e){ addLog('清空失败：' + e, false); }
}

/* ================= 设备联调 ================= */
// 外设开关状态（与服务端不同步，每次刷新时重新读）
const periState = { indicator_light: false, fan: false };

function devMsg(text, ok) {
  const el = document.getElementById('devMsg');
  if (!el) return;
  el.textContent = text;
  el.className = 'dev-msg show ' + (ok ? 'ok' : 'bad');
  clearTimeout(devMsg._t);
  devMsg._t = setTimeout(() => { el.className = 'dev-msg'; }, 5000);
}

//设备档案 id 可能含中文（历史数据），拼接前要编码
function devUrl(id) {
  return '/api/connection/profiles/' + encodeURIComponent(id);
}

function renderDevices(d) {
  const list = document.getElementById('devList');
  const cur = d.current_id;
  list.innerHTML = d.profiles.map(p => {
    const dev = (d.devices.devices || []).find(x => x.id === p.id) || {};
    const on = !!dev.connected;
    const lat = dev.latency && dev.latency.avg_ms
      ? dev.latency.avg_ms + 'ms' : '-';
    // 档案 id 可能含中文，直接拼进 onclick 会在 HTML 属性里截断。
    // 改成把 id 放进 data-* 属性，由事件委托读取，彻底避开引号嵌套问题。
    const pid = esc(p.id);
    return '<div class="dev-item' + (p.id === cur ? ' cur' : '') + '" data-pid="' + pid + '">'
      + '<span class="dev-dot' + (on ? ' on' : '') + '"></span>'
      + '<div class="dev-info">'
      + '<div class="dev-name">' + esc(p.name)
      + (p.id === cur ? '（当前）' : '') + '</div>'
      + '<div class="dev-target">' + esc(p.target)
      + ' · ' + esc(p.byte_order_desc) + '</div>'
      + '</div>'
      + '<span class="dev-role">' + esc(p.role_name) + '</span>'
      + '<span class="dev-lat">' + lat + '</span>'
      + '<button class="dev-btn" onclick="switchDev(this)">切换</button>'
      + '<button class="dev-btn" onclick="delProfile(this)">删</button>'
      + '</div>';
  }).join('');

  // 统计条：这是官方 2.2.3 的「≥3 台设备」指标
  const st = document.getElementById('devStat');
  const ok = d.devices.connected;
  st.innerHTML = '<span>设备档案 <b>' + d.profiles.length + '</b> 个</span>'
    + '<span>在线 <b class="' + (d.devices.meets_min ? 'dev-ok' : 'dev-bad') + '">'
    + ok + '</b> 台</span>'
    + '<span>达标线≥3 台：<b class="'
    + (d.devices.meets_min ? 'dev-ok' : 'dev-bad') + '">'
    + (d.devices.meets_min ? '已达标' : '未达标') + '</b></span>'
    + '<span>当前目标 <b>' + esc(d.current_target) + '</b></span>';
}

async function loadDevices() {
  try {
    const d = await api('/api/connection/status');
    renderDevices(d);
  } catch (e) { /* 状态刷新失败不阻塞主流程 */ }
}

async function connectAllDevs() {
  devMsg('正在连接全部设备…', true);
  const r = await api('/api/connection/connect-all', 'POST', {});
  devMsg('连接完成：' + r.connected + '/' + r.total + ' 台在线'
    + (r.meets_min ? '，已达官方≥3 台要求' : '，未达 3 台'),
    r.connected > 0);
  await loadDevices();
}

async function disconnectAllDevs() {
  const r = await api('/api/connection/disconnect?all_devices=true', 'POST', {});
  devMsg('已断开 ' + r.disconnected + ' 台设备，观察采集页报警与自动重连', true);
  await loadDevices();
}

// 从按钮所在的设备行读取档案 id。
// 不用 onclick="fn('id')" 的写法：档案 id 可能含中文或引号，
// 拼进 HTML 属性会被截断，本页又整体位于 Python 三引号内，转义层层叠加极易出错。
async function switchDev(btn) {
  const pid = btn.closest('.dev-item').dataset.pid;
  const r = await api(devUrl(pid) + '/switch', 'POST', {});
  if (!r.ok) { devMsg(r.error || '切换失败', false); return; }
  devMsg('已切换到「' + r.profile.name + '」' + r.current_target, true);
  await loadDevices();
}

async function delProfile(btn) {
  const pid = btn.closest('.dev-item').dataset.pid;
  if (!confirm('确定删除该设备档案？现场演示前请谨慎。')) return;
  const r = await api(devUrl(pid), 'DELETE');
  devMsg(r.message || (r.error || '操作完成'), !!r.ok);
  await loadDevices();
}

function showAddProfile(show) {
  const box = document.getElementById('devAddBox');
  if (box) box.style.display = show === false ? 'none' : 'block';
}

async function saveProfile() {
  const body = {
    name: document.getElementById('pfName').value.trim(),
    host: document.getElementById('pfHost').value.trim(),
    port: parseInt(document.getElementById('pfPort').value) || 502,
    slave_id: parseInt(document.getElementById('pfSlave').value) || 1,
    role: document.getElementById('pfRole').value,
    note: document.getElementById('pfNote').value.trim(),
  };
  if (!body.name) { devMsg('请填写设备名称', false); return; }
  const r = await api('/api/connection/profiles', 'POST', body);
  if (!r.ok) { devMsg(r.error, false); return; }
  devMsg('已' + (r.action === 'created' ? '新增' : '更新') + '档案：'
    + r.profile.name + '（' + r.profile.target + '），共 ' + r.count + ' 个', true);
  document.getElementById('pfName').value = '';
  document.getElementById('pfNote').value = '';
  showAddProfile(false);
  await loadDevices();
}

// 多设备协同：下发动作并显示各设备的实际到达时刻与时序误差
async function sendCoordinated() {
  const d = await api('/api/connection/profiles');
  const acts = d.profiles.map(p => ({
    profile_id: p.id, coil: 'robot_running', value: true }));
  devMsg('正在向 ' + acts.length + ' 台设备同时下发…', true);
  const r = await api('/api/devices/coordinated', 'POST', { actions: acts });
  if (r.errors && r.errors.length) {
    devMsg('部分设备失败：' + r.errors.join('；'), false);
  } else {
    devMsg('已向 ' + r.device_count + ' 台设备下发，动作时序误差 '
      + r.timing_spread_ms + 'ms（要求≤' + r.limit_ms + 'ms）'
      + (r.meets_limit ? '，已达标' : '，超标'), r.meets_limit);
  }
  await loadDevices();
}

async function togglePeripheral(device) {
  const on = !periState[device];
  const r = await api('/api/connection/peripheral', 'POST',
    { device: device, on: on });
  if (!r.ok) { devMsg(r.error || '控制失败', false); return; }
  periState[device] = on;
  const btn = document.getElementById(device === 'indicator_light' ? 'swLight' : 'swFan');
  if (btn) {
    btn.textContent = on ? 'ON' : 'OFF';
    btn.className = 'dev-btn' + (on ? ' pri' : '');
  }
  const el = document.getElementById('periStat');
  if (el) {
    el.innerHTML = '上次控制：' + r.device_name + ' -> ' + r.state
      + '，耗时 ' + r.cost_ms + 'ms'
      + ' <span class="' + (r.metric_ok ? 'dev-ok' : 'dev-bad') + '">'
      + (r.metric_ok ? '达标' : '超标') + '</span>';
  }
}

/* ================= 工业智能体 ================= */
let agPollTimer = null;

function quick(text){
  document.getElementById('agInput').value = text;
  runAgent();
}

async function runAgent(){
  const box = document.getElementById('agInput');
  const q = box.value.trim();
  if(!q){ box.focus(); return; }

  document.getElementById('agCode').textContent = '生成中…';
  try{
    const r = await (await fetch('/api/agent/run', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({
        text: q,
        plc: document.getElementById('agPlc').value,
        robot: document.getElementById('agRobot').value,
        use_llm: 'auto'
      })
    })).json();

    if(!r.ok){
      document.getElementById('agCode').textContent = r.error || '生成失败';
      return;
    }
    renderAgent(r);
    if(r.ai_pending) pollAgentParse(q);
  }catch(e){
    document.getElementById('agCode').textContent = '请求异常：' + e;
  }
}

function renderAgent(r){
  const p = r.parsed, v = r.validation, s = r.syntax, prog = r.program;

  // ---- 1. 意图理解 ----
  const el1 = document.getElementById('agParse');
  let chips = '';
  Object.keys(p.params).forEach(k => {
    const clamped = (v.params[k] !== p.params[k]);
    chips += `<span class="ag-chip${clamped ? ' clamped' : ''}">`
           + `${k} = ${p.params[k]}</span>`;
  });
  el1.className = 'ag-box';
  el1.innerHTML = `<b>${esc(p.action_name)}</b>`
    + `　<span style="color:#6b7280">来源 ${p.source === 'llm' ? 'AI 语义理解' : '关键词兜底'}`
    + ` · 置信度 ${p.confidence || '-'}</span>`
    + `<div class="ag-params">${chips || '<span style="color:#9ca3af">使用默认参数</span>'}</div>`;

  // ---- 2. 安全校验 ----
  const el2 = document.getElementById('agSafe');
  if(v.violations && v.violations.length){
    el2.className = 'ag-box warn';
    el2.innerHTML = `<b>发现 ${esc(v.violations.length)} 处越界，已自动钳制</b>`
      + v.violations.map(x =>
          `<div style="margin-top:4px;color:#b45309">· ${x.message}</div>`).join('');
  } else {
    el2.className = 'ag-box ok';
    el2.innerHTML = '<b>参数全部在安全范围内</b>'
      + `<span style="color:#16a34a"> 无需修正</span>`;
  }

  // ---- 3. PLC 梯形图 ----
  // 逐行包 span（注释行灰色），再用换行符拼接。
  // 注意：本页整体位于 Python 三引号字符串内，JS 里不能出现转义换行符，
  // 会被 Python 提前解释成真换行而破坏字符串，所以改用 fromCharCode(10)。
  const NL = String.fromCharCode(10);
  const code = prog.ladder.map(l => {
    if(!l.trim() || l.trim().startsWith(';')) return `<span class="cmt">${esc(l)}</span>`;
    return esc(l);
  }).join(NL);
  document.getElementById('agCode').innerHTML = code;

  // ---- 4. 机器人指令 ----
  const el4 = document.getElementById('agRobot2');
  const rprog = prog.robot_program.map(x => `<div>· ${esc(x)}</div>`).join('')
                || '<div style="color:#9ca3af">无</div>';
  el4.className = 'ag-box';
  el4.innerHTML = rprog;

  // ---- 5. 三层校验 ----
  renderLayers(r);

  // ---- 6. IO 端口映射表 ----
  renderIoMap(r);
}

// 三层校验渲染：安全 → 语法 → 逻辑与 IO 冲突
function renderLayers(r) {
  const L = r.layers || {};
  const el = document.getElementById('agLayers');
  const cf = document.getElementById('agConflicts');
  if (!el || !L.syntax) return;

  const rows = [];
  // 安全校验
  const sv = L.safety.valid;
  rows.push('<div class="ag-layer ' + (sv ? 'pass' : 'fail') + '">'
    + '<span class="ag-layer-name">安全校验</span>'
    + '<span class="ag-layer-desc">' + esc(L.safety.desc) + '</span>'
    + '<span class="ag-layer-mark">' + (sv ? '通过' : '越界') + '</span></div>');

  // 语法校验
  const yv = L.syntax.valid;
  rows.push('<div class="ag-layer ' + (yv ? 'pass' : 'fail') + '">'
    + '<span class="ag-layer-name">语法校验</span>'
    + '<span class="ag-layer-desc">' + esc(L.syntax.desc) + '</span>'
    + '<span class="ag-layer-mark">' + (yv ? '通过' : '有错') + '</span></div>');

  // 逻辑与 IO 冲突
  const lc = L.logic;
  const cls = lc.valid ? 'pass' : 'fail';
  rows.push('<div class="ag-layer ' + cls + '">'
    + '<span class="ag-layer-name">逻辑与 IO 冲突</span>'
    + '<span class="ag-layer-desc">' + esc(lc.desc) + '</span>'
    + '<span class="ag-layer-mark">'
    + (lc.error_count ? lc.error_count + ' 错误' : '通过')
    + (lc.warning_count ? ' / ' + lc.warning_count + ' 警告' : '')
    + '</span></div>');

  // 可否下发现场
  rows.push('<div class="ag-deploy ' + (r.deployable ? 'ok' : 'bad') + '">'
    + (r.deployable ? '✓ 三层校验全过，可直接下发现场设备'
                    : '✗ 存在未通过项，修正后再下发')
    + '</div>');

  el.className = 'ag-box';
  el.innerHTML = rows.join('');

  // 冲突明细
  const issues = (lc.issues || []).concat(
    (L.syntax.issues || []).slice(0, 3)).concat(
    (L.safety.issues || []).slice(0, 3));
  if (!issues.length) { cf.innerHTML = ''; return; }

  cf.innerHTML = issues.map(c => {
    const isWarn = c.level === 'WARNING';
    const cat = c.category || (c.level === 'ERROR' ? '逻辑冲突' : '语法错误');
    return '<div class="ag-cf' + (isWarn ? ' warn' : '') + '">'
      + '<div class="ag-cf-head"><span class="ag-cf-tag">'
      + (isWarn ? '警告' : '错误') + '</span>' + esc(cat)
      + (c.line ? ' · 第 ' + c.line + ' 行' : '') + '</div>'
      + '<div class="ag-cf-msg">' + esc(c.message) + '</div>'
      + (c.suggestion ? '<div class="ag-cf-fix">建议：'
         + esc(c.suggestion) + '</div>' : '')
      + '</div>';
  }).join('');
}

// IO 端口映射表渲染：现场照此接线
function renderIoMap(r) {
  const el = document.getElementById('agIoMap');
  const m = r.io_map;
  if (!el || !m || !m.items) return;
  const roleName = { in: '输入', out: '输出', bit: '中间位',
                     word: '数据字', timer: '定时器', counter: '计数器' };
  el.className = 'ag-box';
  el.innerHTML = '<table class="ag-io-tb">'
    + '<tr><th>地址</th><th>区</th><th>用途</th><th>说明</th></tr>'
    + m.items.map(it => '<tr>'
      + '<td>' + esc(it.key) + '</td>'
      + '<td>' + esc(roleName[it.role] || it.role) + '</td>'
      + '<td>' + esc(it.label) + '</td>'
      + '<td>' + (it.size > 1 ? '占 ' + it.size + ' 字' : '—') + '</td>'
      + '</tr>').join('')
    + '</table>';
}

/* HTML 转义 —— 防御 XSS（Step53-M1/M2 修复）
   ⚠️ 原实现只转义 & < >，漏了 " 和 '。
   这两个在下面两种场景里会直接导致注入：
     1) 属性值内：<div title="${esc(x)}">，x 含 " 就能逃逸出属性
     2) JS 字符串内：<a href='${esc(x)}'>，x 含 ' 就能逃逸
   补全后才是真正安全的转义函数。 */
function esc(s){
  return String(s)
    .replace(/&/g,'&amp;')   // & 必须最先转，否则会把已转的实体二次转义
    .replace(/</g,'&lt;')
    .replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;')
    .replace(/'/g,'&#39;');
}

function pollAgentParse(text){
  if(agPollTimer) clearInterval(agPollTimer);
  let n = 0;
  agPollTimer = setInterval(async () => {
    if(++n > 30){ clearInterval(agPollTimer); agPollTimer = null; return; }
    try{
      const d = await (await fetch(
        '/api/agent/parse-result?q=' + encodeURIComponent(text))).json();
      if(d.ready){
        clearInterval(agPollTimer);
        agPollTimer = null;
        const r = d.result;
        const el = document.getElementById('agParse');
        let chips = '';
        Object.keys(r.params).forEach(k => {
          chips += `<span class="ag-chip">${k} = ${r.params[k]}</span>`;
        });
        el.className = 'ag-box ok';
        el.innerHTML = `<b>${esc(r.action_name)}</b>`
          + `　<span style="color:#6b7280">AI 语义理解（后台 `
          + `${d.elapsed_ms}ms）· 置信度 ${r.confidence}</span>`
          + `<div class="ag-params">${chips}</div>`;
        loadAgStat();
      }
    }catch(e){ /* 轮询失败忽略 */ }
  }, 500);
}

async function loadAgentCaps(){
  try{
    const d = await (await fetch('/api/agent/capabilities')).json();

    // PLC 下拉
    const sp = document.getElementById('agPlc');
    sp.innerHTML = d.plc_models.map(m =>
      `<option value="${m.key}">${m.name}（${m.instructions} 条指令）</option>`).join('');
    // 机器人下拉
    const sr = document.getElementById('agRobot');
    sr.innerHTML = d.robot_models.map(m =>
      `<option value="${m.key}">${m.name}（${m.axes} 轴 ${m.payload_kg}kg）</option>`).join('');

    // 能力卡片
    let html = '';
    d.plc_models.forEach(m => {
      html += `<div class="caps-card"><b>${m.name}</b><br>`
            + `<span style="color:#6b7280">${m.maker} · ${m.instructions} 条指令</span></div>`;
    });
    d.robot_models.forEach(m => {
      html += `<div class="caps-card"><b>${m.name}</b><br>`
            + `<span style="color:#6b7280">${m.axes}轴 · 负载${m.payload_kg}kg<br>`
            + `重复定位 ±${m.repeatability_mm}mm</span></div>`;
    });
    document.getElementById('agCaps').innerHTML = html;

    // 工艺动作表
    let acts = '';
    d.actions.forEach(a => {
      acts += `<div style="margin:6px 0"><b>${a.name}</b> `
            + `<span style="color:#6b7280">${a.desc}</span><br>`;
      a.params.forEach(p => {
        acts += `<span style="color:#4338ca">${p.label}</span> `
              + `<span style="color:#6b7280">${p.min}~${p.max}${p.unit}（默认 ${p.default}）</span>　`;
      });
      acts += `</div>`;
    });
    document.getElementById('agActions').innerHTML = acts;
  }catch(e){ /* 加载失败不阻塞 */ }
}

async function loadAgStat(){
  try{
    const s = await (await fetch('/api/agent/stats')).json();
    document.getElementById('agStat').innerHTML =
      `已生成程序 <b>${s.generate_total}</b> 个　`
      + `安全拦截 <b>${s.blocked_total}</b> 次　`
      + `语法校验通过率 <b>${s.validate_pass_rate}%</b>`;
  }catch(e){ /* 统计失败不阻塞 */ }
}

/* ================= 知识库问答 ================= */
let aiPollTimer = null;   // AI 答案轮询定时器

async function doAsk(){
  const box = document.getElementById('askInput');
  const q = box.value.trim();
  if(!q){ box.focus(); return; }

  const ans = document.getElementById('ansBox');
  ans.className = 'ans-box empty';
  ans.textContent = '检索中…';

  try{
    const r = await (await fetch('/api/knowledge/ask', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({text: q, use_llm: true})
    })).json();

    if(!r.ok){
      ans.className = 'ans-box empty';
      ans.textContent = r.error || '提问失败';
      return;
    }

    renderAnswer(r, q);
    box.value = '';

    // AI 答案异步生成中，轮询取回
    if(r.ai_pending) pollAiResult(q);
    loadKbStat();

  }catch(e){
    ans.className = 'ans-box empty';
    ans.textContent = '请求异常：' + e;
  }
}

function renderAnswer(r, question){
  const ans = document.getElementById('ansBox');
  ans.className = 'ans-box';

  let html = '';
  // 标题取引用条目标题，让用户一眼知道答的是什么
  const topTitle = r.references && r.references[0]
                   ? r.references[0].title : '知识库答案';
  html += `<div class="ans-title">${topTitle}</div>`;
  html += `<div class="ans-text">${r.answer}</div>`;

  // 步骤图解（官方要求「文字+步骤图解」）
  if(r.steps && r.steps.length){
    html += `<div class="ans-steps"><div class="st-title">操作步骤</div><ol>`;
    r.steps.forEach(s => html += `<li>${s}</li>`);
    html += `</ol></div>`;
  }

  // 引用来源，增强可信度
  if(r.references && r.references.length > 1){
    html += `<div class="ans-refs">相关条目：`
      + r.references.map(x => x.title).join(' / ') + `</div>`;
  }

  // AI 状态标签
  if(r.ai_pending){
    html += `<span class="ai-badge wait" id="aiBadgeKb">AI 正在润色，稍候自动更新…</span>`;
  }

  ans.innerHTML = html;

  // 记录检索耗时，证明响应快
  addLog(`知识问答「${question}」→ ${r.cost_ms}ms`, true);
}

function pollAiResult(question){
  // 先清掉上一次的定时器，避免多个轮询并行
  if(aiPollTimer) clearInterval(aiPollTimer);

  let tried = 0;
  aiPollTimer = setInterval(async () => {
    tried++;
    // 最多轮询 15 秒（每 500ms 一次）
    if(tried > 30){
      clearInterval(aiPollTimer);
      aiPollTimer = null;
      return;
    }
    try{
      const d = await (await fetch(
        '/api/knowledge/ai-result?q=' + encodeURIComponent(question))).json();
      if(d.ready){
        clearInterval(aiPollTimer);
        aiPollTimer = null;
        // 用 AI 版答案替换正文，保留步骤与引用
        const el = document.querySelector('#ansBox .ans-text');
        if(el){
          el.textContent = d.answer;
          // 标注这是 AI 生成并显示后台耗时
          const badge = document.getElementById('aiBadgeKb');
          if(badge){
            badge.className = 'ai-badge';
            badge.textContent = `AI 润色完成（后台 ${d.elapsed_ms}ms）`;
          }
        }
        loadKbStat();
      }
    }catch(e){ /* 轮询失败忽略 */ }
  }, 500);
}

async function loadKnowledge(){
  try{
    const d = await (await fetch('/api/knowledge')).json();
    const box = document.getElementById('kbList');
    box.innerHTML = '';

    const catCls = {'控制原理':'c1', '操作流程':'c2', '故障排查':'c3'};
    const order = ['控制原理', '操作流程', '故障排查'];

    order.forEach(cat => {
      const items = d.entries.filter(e => e.category === cat);
      if(!items.length) return;
      const h = document.createElement('div');
      h.style.cssText = 'padding:6px 9px;background:#f3f4f6;font-weight:600;'
                      + 'font-size:12px;position:sticky;top:0;z-index:1';
      h.textContent = `${cat}（${items.length} 条）`;
      box.appendChild(h);

      items.forEach(e => {
        const d2 = document.createElement('div');
        d2.className = 'kb-item';
        d2.title = '点击查看详情';
        d2.innerHTML = `<span class="kb-cat ${esc(catCls[e.category] || 'c1')}">`
                     + `${e.id}</span>${e.title}`;
        d2.onclick = () => showKbDetail(e);
        box.appendChild(d2);
      });
    });
  }catch(e){ /* 加载失败不阻塞 */ }
}

function showKbDetail(e){
  const ans = document.getElementById('ansBox');
  ans.className = 'ans-box';
  let html = `<div class="ans-title">${e.title}</div>`
           + `<div class="ans-text">${e.content}</div>`;
  if(e.steps && e.steps.length){
    html += `<div class="ans-steps"><div class="st-title">操作步骤</div><ol>`;
    e.steps.forEach(s => html += `<li>${s}</li>`);
    html += `</ol></div>`;
  }
  html += `<div class="ans-refs">分类：${e.category}　编号：#${e.id}</div>`;
  ans.innerHTML = html;
}

async function loadKbStat(){
  try{
    const s = await (await fetch('/api/knowledge/stats')).json();
    const el = document.getElementById('kbStat');
    el.innerHTML = `已收录 <b>${esc(s.total_entries)}</b> 条知识`
      + `（要求 ≥${s.requirement} 条${s.meets_requirement ? '，达标' : ''}）`
      + `　提问 <b>${s.queries}</b> 次`
      + `　检索命中率 <b>${s.hit_rate}%</b>`
      + `　AI 润色 <b>${s.llm_answers}</b> 次`;
  }catch(e){ /* 统计失败不阻塞 */ }
}

/* ================= 趋势分析 ================= */
// 官方 2.2.4：支持历史数据的趋势分析。
// 和报警的区别：报警是「已经出事了」，趋势分析是「快出事了」。

async function loadTrend(hours, predictMinutes) {
  const grid = document.getElementById('trendGrid');
  if (!grid) return;
  try {
    const r = await api('/api/trend?hours=' + hours
      + '&predict_minutes=' + predictMinutes);
    renderTrend(r);
  } catch (e) {
    grid.textContent = '趋势数据加载失败：' + e;
  }
}

function renderTrend(r) {
  const grid = document.getElementById('trendGrid');
  const lv = document.getElementById('trendLevel');

  if (!r.ok) {
    grid.textContent = r.error || '暂无足够历史数据做趋势分析';
    if (lv) { lv.textContent = ''; lv.className = 'trend-level'; }
    return;
  }

  // 整体预警级别标签
  if (lv) {
    const map = { OK: ['正常', 'ok'], WARNING: ['有趋势预警', 'warn'],
                  ERROR: ['预测值越限', 'err'] };
    const m = map[r.overall_level] || ['未知', ''];
    lv.textContent = m[0];
    lv.className = 'trend-level ' + m[1];
  }

  grid.innerHTML = r.items.map(it => {
    if (!it.ok) {
      // 数据不足/设备停机——明确说出来，不能当成「稳定」
      return '<div class="trend-item susp">'
        + '<div class="trend-hd"><span class="trend-name">'
        + esc(it.field) + '</span>'
        + '<span class="trend-dir">数据异常</span></div>'
        + '<div style="font-size:11px;color:#6b7280;line-height:1.5">'
        + esc(it.reason || '') + '</div></div>';
    }
    const cls = it.alert_level === 'ERROR' ? 'err'
      : it.alert_level === 'WARNING' ? 'warn' : '';
    const pred = it.predict && it.predict.length
      ? it.predict[it.predict.length - 1] : null;

    let html = '<div class="trend-item ' + cls + '">'
      + '<div class="trend-hd"><span class="trend-name">'
      + esc(it.label) + '</span>'
      + '<span class="trend-dir">' + esc(it.direction_cn) + '</span></div>'
      + '<div class="trend-cur">' + it.current
      + ' <small>' + esc(it.unit) + '</small></div>'
      + '<div class="trend-rows">'
      + '<div>范围 <b>' + it.min + ' ~ ' + it.max + '</b></div>'
      + '<div>平均 <b>' + it.avg + '</b></div>'
      + '<div>变化速率 <b>' + (it.rate_per_min > 0 ? '+' : '')
      + it.rate_per_min + '</b> ' + esc(it.unit) + '/min</div>'
      + '<div>拟合可信度 R² <b>' + it.r2 + '</b>'
      + (it.r2_reliable ? '' : ' <span style="color:#92400e">(噪声，'
        + '不报速率预警)</span>') + '</div>'
      + (it.turning_points && it.turning_points.length
         ? '<div>拐点 <b>' + it.turning_points.length + '</b> 个</div>' : '')
      + '</div>';

    if (pred) {
      html += '<div class="trend-pred">'
        + '预测 <b>' + pred.minutes + '</b> 分钟后：<b>'
        + pred.value + '</b> ' + esc(it.unit) + '</div>';
    }
    (it.alerts || []).forEach(a => {
      const k = a.level === 'ERROR' ? 'error' : 'warn';
      html += '<div class="trend-alert ' + k + '">'
        + esc(a.message) + '</div>';
    });
    return html + '</div>';
  }).join('');

  // 统计条
  const q = r.query || {};
  document.getElementById('trendStat').innerHTML =
    '<span>分析样本 <b>' + (q.points || 0) + '</b> 点</span>'
    + '<span>采样间隔 <b>' + (q.interval_s || '--') + '</b> 秒</span>'
    + '<span>数据窗口 <b>' + (q.hours || '--') + '</b> 小时</span>'
    + '<span>查询耗时 <b>' + (q.cost_ms != null ? q.cost_ms : '--') + '</b> ms</span>'
    + '<span>预测未来 <b>' + r.predict_minutes + '</b> 分钟</span>';

  // 方法说明
  const alertsBox = document.getElementById('trendAlerts');
  alertsBox.innerHTML = '<div class="trend-why">'
    + '<b>分析方法</b>：最小二乘线性回归（预测未来值）｜'
    + '移动平均平滑（消除传感器噪声）｜'
    + '滑动斜率（反映变化快慢）｜'
    + '决定系数 R²（过滤非线性的噪声，R²&lt;0.6 时不报速率预警）｜'
    + '拐点识别（趋势反转常是故障恢复或新故障的信号）'
    + '<br><b>纯 Python 实现</b>，未引入 numpy/sklearn——'
    + '答辩环境少一个依赖就少一份风险。'
    + '</div>';
}

/* ================= 历史曲线与存储 ================= */
let histRange = 1;         // 当前查看的时间范围（小时）

/* 画带时间轴的历史曲线。
   与实时曲线的区别：x 轴是时间戳，要显示成 HH:MM 而不是序号。*/
function drawHistChart(canvasId, pts, key, color, unit){
  const c = document.getElementById(canvasId);
  if(!c) return;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = 180;
  c.width = w * dpr; c.height = h * dpr;
  const ctx = c.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const vals = pts.map(p => p[key]).filter(v => v !== null && v !== undefined);
  if(vals.length < 2){
    ctx.fillStyle = '#9ca3af'; ctx.font = '12px sans-serif';
    ctx.fillText('暂无数据', w/2 - 30, h/2);
    return;
  }

  let min = Math.min(...vals), max = Math.max(...vals);
  if(max - min < 1e-6){ min -= 1; max += 1; }
  const pad = (max - min) * 0.12; min -= pad; max += pad;

  const t0 = pts[0].ts, t1 = pts[pts.length-1].ts;
  const span = Math.max(t1 - t0, 1);
  const PAD_L = 44, PAD_B = 20;      // 左侧留Y轴标签，底部留时间标签
  const plotW = w - PAD_L - 6, plotH = h - PAD_B - 8;

  // 横向网格 + Y 轴刻度
  ctx.strokeStyle = '#eef1f5'; ctx.lineWidth = 1;
  ctx.fillStyle = '#9ca3af'; ctx.font = '10px sans-serif';
  ctx.textAlign = 'right';
  for(let i = 0; i <= 4; i++){
    const v = max - (max - min) * i / 4;
    const y = 8 + plotH * i / 4;
    ctx.beginPath(); ctx.moveTo(PAD_L, y); ctx.lineTo(w - 6, y); ctx.stroke();
    ctx.fillText(v.toFixed(1), PAD_L - 4, y + 3);
  }

  // X 轴时间标签（最多 4 个，避免拥挤）
  ctx.textAlign = 'center';
  const nLab = Math.min(4, pts.length);
  for(let i = 0; i < nLab; i++){
    const idx = Math.floor(i * (pts.length - 1) / Math.max(nLab - 1, 1));
    const ts = pts[idx].ts;
    const x = PAD_L + plotW * idx / (pts.length - 1);
    const spanH = histRange;
    let label;
    if(spanH >= 24){
      const d = new Date(ts * 1000);
      label = (d.getMonth()+1) + '/' + d.getDate() + ' '
              + String(d.getHours()).padStart(2,'0') + ':'
              + String(d.getMinutes()).padStart(2,'0');
    } else {
      label = new Date(ts*1000).toLocaleTimeString('zh-CN',
                    {hour12:false, hour:'2-digit', minute:'2-digit'});
    }
    ctx.fillStyle = '#9ca3af';
    ctx.fillText(label, x, h - 5);
  }

  // 曲线 + 报警区间标注
  ctx.save();
  ctx.beginPath(); ctx.rect(PAD_L, 8, plotW, plotH); ctx.clip();

  // 把报警发生的时段用浅红底标出来，一眼看出故障窗口
  const LV = {CRITICAL:'#dc2626', WARNING:'#f97316', HINT:'#eab308'};
  let segStart = -1;
  for(let i = 0; i < pts.length; i++){
    const lv = pts[i].alarm_worst;
    const bad = lv && lv !== 'NORMAL';
    if(bad && segStart < 0) segStart = i;
    if((!bad || i === pts.length-1) && segStart >= 0){
      const x1 = PAD_L + plotW * segStart / (pts.length - 1);
      const x2 = PAD_L + plotW * i / (pts.length - 1);
      ctx.fillStyle = (pts[segStart].alarm_worst === 'CRITICAL'
                        ? 'rgba(220,38,38,.12)'
                        : 'rgba(249,115,22,.12)');
      ctx.fillRect(x1, 8, Math.max(x2 - x1, 2), plotH);
      segStart = -1;
    }
  }

  ctx.strokeStyle = color; ctx.lineWidth = 1.8;
  ctx.beginPath();
  let started = false;
  pts.forEach((p, i) => {
    const v = p[key];
    if(v === null || v === undefined) return;
    const x = PAD_L + plotW * i / (pts.length - 1);
    const y = 8 + plotH * (1 - (v - min) / (max - min));
    started ? ctx.lineTo(x, y) : (ctx.moveTo(x, y), started = true);
  });
  ctx.stroke();
  ctx.restore();

  // 单位标注
  ctx.fillStyle = color; ctx.font = '11px sans-serif'; ctx.textAlign = 'left';
  ctx.fillText(unit, PAD_L + 2, 8);
}

async function loadHistory(hours){
  // 兜底：hours 必须是 1 / 24 / 168 之一。
  // 页面其它地方若误传（最典型是 setInterval 直接传函数，
  // 定时器句柄会变成第一个参数），这里拦住，避免请求发出
  // /api/history?hours=undefined 让后端返回 422、历史曲线空白。
  if ([1, 24, 168].indexOf(hours) < 0) hours = histRange || 1;
  histRange = hours;
  // 按钮高亮
  [1,24,168].forEach(h => {
    const b = document.getElementById('rb' + h);
    if(b) b.className = 'range-btn' + (h === hours ? ' on' : '');
  });
  try{
    const d = await (await fetch(`/api/history?hours=${hours}&limit=3000`)).json();
    if(d.error){
      document.getElementById('hPoints').textContent = '查询失败';
      return;
    }
    const pts = d.points || [];
    drawHistChart('cHistTemp', pts, 'temp', '#2563eb', '温度 ℃');
    drawHistChart('cHistCurr', pts, 'curr', '#d97706', '电流 A');
    document.getElementById('hPoints').textContent = d.count;
    document.getElementById('hMs').textContent = d.elapsed_ms + ' ms';
    loadStorageStats();
  }catch(e){ /* 查询失败不阻塞页面 */ }
}

async function loadStorageStats(){
  try{
    const s = await (await fetch('/api/storage/stats')).json();
    document.getElementById('hSize').textContent = s.db_size_mb + ' MB';
    document.getElementById('hSpan').textContent = s.actual_span_days + ' 天';
    document.getElementById('stRetention').textContent = s.retention_days;
    document.getElementById('stRetentionOk').innerHTML = s.retention_ok
      ? '<span class="ok">达标</span>' : '<span class="bad">不足</span>';
    document.getElementById('stRecords').textContent = s.total_records;
    document.getElementById('stOldest').textContent = s.oldest_text;
    document.getElementById('stNewest').textContent = s.newest_text;
    document.getElementById('stRate').textContent = s.sample_rate_hz;
    document.getElementById('stDropped').textContent = s.dropped;
    // 故障时段分布
    const dist = s.alarm_distribution || {};
    const abnormal = Object.entries(dist)
      .filter(([k]) => k !== 'NORMAL')
      .map(([k,v]) => `${k} ${v} 条`);
    document.getElementById('stAlarms').textContent =
      abnormal.length ? abnormal.join('，') : '无异常时段';
  }catch(e){ /* 统计失败不阻塞页面 */ }
}

function exportCsv(){
  // 直接跳转下载，浏览器会弹「保存为」
  window.location.href = `/api/export/csv?hours=${histRange}`;
  addLog(`导出 ${histRange} 小时历史数据为 CSV`, true);
}

/* ================= 状态刷新 ================= */
async function refreshStatus(){
  try{
    const s = await (await fetch('/api/status')).json();
    document.getElementById('hz').textContent = s.sample_hz;
    document.getElementById('hz2').textContent = s.sample_hz + ' Hz';
    document.getElementById('total').textContent = s.total_samples;
    document.getElementById('errs').textContent = s.errors;
    if(s.latency && s.latency.count > 0){
      document.getElementById('latMs').textContent =
        s.latency.avg_ms + ' ms (max ' + s.latency.max_ms + ')';
      const ok = s.latency.max_ms <= 200;
      document.getElementById('latMsOk').innerHTML =
        ok ? '<span class="ok">达标</span>' : '<span class="bad">超标</span>';
    }
    document.getElementById('hzOk').innerHTML = s.sample_hz_ok
      ? '<span class="ok">达标</span>' : '';
    document.getElementById('hz2Ok').innerHTML = s.sample_hz_ok
      ? '<span class="ok">达标</span>' : '';

    // 报警状态（每 2 秒刷新，与诊断结果保持同步）
    if(s.alarm){
      renderAlarms(s.alarm);
      const st = s.alarm.stats || {};
      document.getElementById('alarmTotal').textContent = st.alarms_total || 0;
      document.getElementById('autoStop').textContent = st.auto_stops || 0;
      document.getElementById('diagMs').textContent =
        (st.diagnosis_ms_last || 0) + ' ms';
    }
  }catch(e){ /* 状态刷新失败不阻塞主流程 */ }
}

/* ================= 接收实时数据 ================= */
function connectWS(){
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  // 【Step53】WebSocket 握手是 GET，不能用 Header，
  // 所以 token 走查询参数。后端 /ws 端点不强制校验（本机已放行），
  // 但带上它保证将来收紧策略时也不用改前端。
  const _t = window.__AUTH_TOKEN__
             ? ('?token=' + encodeURIComponent(window.__AUTH_TOKEN__))
             : '';
  ws = new WebSocket(`${proto}://${location.host}/ws${_t}`);

  ws.onopen = () => console.log('WebSocket 已连接');
  ws.onclose = () => {
    console.log('WebSocket 断开，3 秒后重连');
    setTimeout(connectWS, 3000);
  };
  ws.onerror = e => console.error('WebSocket 错误', e);

  ws.onmessage = ev => {
    const f = JSON.parse(ev.data);

    // 连接状态
    const badge = document.getElementById('connBadge');
    const text = document.getElementById('connText');
    if(f.connected){
      badge.className = 'badge on'; text.textContent = '从站在线';
    } else {
      badge.className = 'badge off'; text.textContent = '从站离线';
    }

    // 传感器数字
    const s = f.sensors || {};
    if(s.temp_1  !== undefined) document.getElementById('temp').textContent = s.temp_1.toFixed(2);
    if(s.voltage_1 !== undefined) document.getElementById('volt').textContent = s.voltage_1.toFixed(1);
    if(s.current_1 !== undefined) document.getElementById('curr').textContent = s.current_1.toFixed(2);

    // 物料信号
    const mat = document.getElementById('mat');
    mat.textContent = f.material_arrived ? '已到位' : '未到位';
    mat.className = f.material_arrived ? 'ok' : '';

    // 机械臂六关节角（孪生软件写入，2Hz 采集）
    const jt = f.joints;
    if(jt && jt.joints && jt.joints.length === 6){
      for(let i = 0; i < 6; i++){
        const el = document.getElementById('j' + (i + 1));
        if(el) el.textContent = jt.joints[i].toFixed(2);
      }
      const meta = document.getElementById('jointMeta');
      if(meta) meta.textContent = 'HR 0~11 · 孪生软件写入 · 2Hz 采集 · 实时跟随';
    }

    // 机械臂运行速度与加速度（Step42新增，官方模块4 明文要求）
    // 数据来源：services/motion_calc.py 由关节角差分实时解算
    const mo = f.motion;
    if(mo){
      // 首帧或刚重连时速度还不存在，此时保持「--」不要显示 0，
      // 因为 0.00°/s 会让人误以为机械臂静止，其实是没数据。
      const hasSpeed = mo.speeds && mo.speeds.length === 6;
      const spMax = document.getElementById('spMax');
      const spSum = document.getElementById('spSum');
      const acMax = document.getElementById('acMax');

      if(hasSpeed){
        if(spMax){
          spMax.textContent = mo.speed_max.toFixed(2);
          spMax.parentElement.classList.remove('idle');
        }
        if(spSum){
          spSum.textContent = mo.speed_total.toFixed(2);
          spSum.parentElement.classList.remove('idle');
        }
      }else{
        if(spMax) spMax.textContent = '--';
        if(spSum) spSum.textContent = '--';
        if(spMax) spMax.parentElement.classList.add('idle');
        if(spSum) spSum.parentElement.classList.add('idle');
      }

      if(acMax){
        if(mo.accels && mo.accel_max !== null && mo.accel_max !== undefined){
          acMax.textContent = mo.accel_max.toFixed(2);
          acMax.parentElement.classList.remove('idle');
        }else{
          acMax.textContent = '--';
          acMax.parentElement.classList.add('idle');
        }
      }

      // 分关节速度条：条长按「该关节速度 / 200°/s」归一化。
      // 200 是六轴机械臂单关节的常见额定速度量级，
      // 超出的会被限幅到满条，配合数字一起看。
      for(let i = 0; i < 6; i++){
        const num = document.getElementById('vs' + (i + 1));
        const bar = document.getElementById('vb' + (i + 1));
        if(!num) continue;
        if(hasSpeed){
          const v = mo.speeds[i];
          num.textContent = v.toFixed(2);
          if(bar){
            const pct = Math.min(100, Math.abs(v) / 200 * 100);
            bar.style.width = pct.toFixed(1) + '%';
          }
        }else{
          num.textContent = '--';
          if(bar) bar.style.width = '0%';
        }
      }

      const mm = document.getElementById('motionMeta');
      if(mm){
        let txt = '有限差分法实时解算 · 2Hz · 不额外占用通信报文';
        if(mo.stale){
          txt = '采集有抖动，本次沿用上一帧解算值 · 2Hz';
        }else if(mo.moving){
          txt = '机械臂运动中 · 位置差分解算 · 2Hz · 不额外占用通信报文';
        }
        mm.textContent = txt;
      }
    }

    // 曲线
    if(s.temp_1 !== undefined){
      push(history.temp, s.temp_1);
      push(history.volt, s.voltage_1);
      push(history.curr, s.current_1);
      drawChart('cTemp', history.temp, '#2563eb', '℃');
      drawChart('cVolt', history.volt, '#16a34a', 'V');
      drawChart('cCurr', history.curr, '#d97706', 'A');
    }

    if(f.sample_hz){
      document.getElementById('hz').textContent = f.sample_hz;
    }

    // 报警：数据帧自带报警结论，10Hz 即时反映，不等 2 秒轮询
    if(f.alarms !== undefined && f.alarm_worst !== undefined){
      renderAlarms({worst: f.alarm_worst, alarms: f.alarms});
    }
  };
}

/* ================= 加载地址表 ================= */
async function loadAddressMap(){
  try{
    const m = await (await fetch('/api/address-map')).json();
    document.getElementById('target').textContent =
      `${m.protocol} · ${m.host}:${m.port} · 从站 ID ${m.slave_id} · 字节序 ${m.byte_order_desc}`;
    const body = document.getElementById('addrBody');
    body.innerHTML = '';
    m.registers.forEach(r => {
      const tr = document.createElement('tr');
      tr.innerHTML = `<td><b>${esc(r.name)}</b></td>`
        + `<td>${r.type}</td>`
        + `<td>${r.type === 'HR' ? r.address + '~' + (r.address+1) : r.address}</td>`
        + `<td><span class="tag ${r.direction === '读' ? 'read' : 'write'}">${r.direction}</span></td>`
        + `<td>${r.desc} ${r.unit ? '(' + r.unit + ')' : ''}</td>`;
      body.appendChild(tr);
    });
  }catch(e){
    console.error('地址表加载失败', e);
  }
}

/* ================= 启动 ================= */
loadAddressMap();
loadAiStatus();
loadRules();
loadAlarmHistory();
loadStorageStats();
loadKnowledge();
loadKbStat();
loadAgentCaps();
loadAgStat();
loadDevices();
connectWS();
refreshStatus();
// 自动刷新必须显式传时间范围。
// 直接 setInterval(loadHistory, 30000) 会把定时器句柄当第一个参数传进 hours，
// 请求变成 /api/history?hours=undefined → 后端 422，历史曲线永远空白。
// refreshHistory() 沿用用户当前选择的范围（histRange），
// 用户点过「24 小时」后自动刷新就保持 24 小时，不会被重置回 1 小时。
setTimeout(function(){ loadHistory(histRange); }, 800);   // 等首帧数据落库后再查历史
setTimeout(function(){ loadTrend(histRange, 30); }, 2500); // 趋势分析需要多点数据，稍等再算
setInterval(function(){ loadHistory(histRange); }, 30000);  // 历史曲线每 30 秒刷新
setInterval(function(){ loadTrend(histRange, 30); }, 120000); // 趋势分析每 2 分钟刷新
setInterval(refreshStatus, 2000);   // 状态每 2 秒刷新一次
setInterval(loadAiStatus, 5000);    // AI 状态每 5 秒刷新一次
setInterval(loadAlarmHistory, 10000); // 报警历史每 10 秒刷新一次
setInterval(loadKbStat, 15000);    // 知识库统计每 15 秒刷新一次
setInterval(loadDevices, 5000);    // 设备在线状态每 5 秒刷新
</script>
</body>
</html>
"""