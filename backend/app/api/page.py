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

  .grid{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:16px}
  @media(max-width:900px){.grid{grid-template-columns:1fr}}
  .card{
    background:var(--card); border:1px solid var(--border);
    border-radius:10px; padding:16px;
  }
  .card h2{font-size:14px;color:var(--muted);font-weight:600;margin-bottom:10px}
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
    <div class="metric">HR 0~1 · REAL · 只读</div>
  </div>
  <div class="card">
    <h2>电压 voltage_1</h2>
    <div><span class="value" id="volt">--</span><span class="unit">V</span></div>
    <canvas id="cVolt" height="150"></canvas>
    <div class="metric">HR 2~3 · REAL · 只读</div>
  </div>
  <div class="card">
    <h2>电流 current_1</h2>
    <div><span class="value" id="curr">--</span><span class="unit">A</span></div>
    <canvas id="cCurr" height="150"></canvas>
    <div class="metric">HR 4~5 · REAL · 只读</div>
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

    <h2 style="margin-top:16px">中文口令（AI 大模型）</h2>
    <div class="metric" style="margin-bottom:8px" id="aiBadge">AI 状态加载中…</div>
    <input id="speech" class="speech" placeholder="试试说：那台机器赶紧停下来吧"
           onkeydown="if(event.key==='Enter') speak()">
    <button class="btn" onclick="speak()">说出指令</button>
    <div class="metric" id="speechReply" style="margin-top:8px">
      试试：那台机器赶紧停下来吧 / 让爪子松开一点 / 现在什么情况
    </div>
  </div>

  <div class="card">
    <h2>地址表（全项目唯一标准）</h2>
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
    <h2 style="margin-top:14px">指令日志</h2>
    <div id="log"></div>
  </div>
</div>

<script>
/* ================= 全局状态 ================= */
let ws = null;                 // WebSocket 连接
const history = { temp:[], volt:[], curr:[] };  // 曲线数据，最多 60 点
const MAX_POINTS = 60;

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

function addLog(msg, ok){
  const d = document.createElement('div');
  const t = new Date().toLocaleTimeString();
  d.innerHTML = `<span style="color:${ok?'#16a34a':'#dc2626'}">${ok?'✓':'✗'}</span> `
              + `[${t}] ${msg}`;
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
    const src = d.source === 'llm'
      ? `<span class="ok">AI 识别</span> 置信度 ${d.confidence} · 解析 ${d.parse_ms}ms`
      : `<span class="bad">关键词兜底</span>（大模型未响应）`;
    el.innerHTML = d.reply + '<br>' + src;
    el.className = 'metric ' + (d.ok ? 'ok' : 'bad');

    addLog(`口令「${text}」→ ${d.action}  ${d.reply}`, d.ok);
    box.value = '';
    loadAiStatus();   // 刷新调用次数
  }catch(e){
    addLog('口令发送异常：' + e, false);
  }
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
  }catch(e){ /* 状态刷新失败不阻塞主流程 */ }
}

/* ================= 接收实时数据 ================= */
function connectWS(){
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);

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
      tr.innerHTML = `<td><b>${r.name}</b></td>`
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
connectWS();
refreshStatus();
setInterval(refreshStatus, 2000);   // 状态每 2 秒刷新一次
setInterval(loadAiStatus, 5000);    // AI 状态每 5 秒刷新一次
</script>
</body>
</html>
"""