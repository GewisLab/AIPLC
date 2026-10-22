/* ================= 全局异常兜底 =================
   【为什么加这个】
   app.js 里有 6 个函数（connectAllDevs / switchDev / delProfile / saveProfile /
   sendCoordinated / togglePeripheral）**完全没有 try/catch**，
   而 api() 现在会抛异常 —— 用户点了没反应，控制台也只有一条红字。
   现场答辩时这就是「看起来功能坏了」。

   还有一个更隐蔽的坑：单文件版原来有 12 处空 catch 块，
   错误被完全吞掉。比如设备面板接口失败，页面永远停在「加载中…」，
   而操作员以为设备没连上 —— 实际是代码报错了。

   这里加全局监听，把所有漏网的异常都显示到日志区，
   一行代码兜住所有情况，不用逐个函数改 try/catch。 */
(function setupGlobalErrorGuard(){
  function report(kind, detail){
    try{
      const el = document.getElementById('log');
      if(el){
        const line = document.createElement('div');
        line.className = 'err';
        line.textContent = '[' + kind + '] ' + detail;
        el.insertBefore(line, el.firstChild);
      }
      console.error('[' + kind + ']', detail);
    }catch(e){ addLog('连日志都写不进去就只能靠 console 了：' + e.message, false); }
  }

  /* 未捕获的 Promise 异常（api() 抛出来的就是这类） */
  window.addEventListener('unhandledrejection', function(ev){
    const reason = ev.reason;
    report('操作失败', (reason && reason.message) ? reason.message : String(reason));
  });

  /* 同步异常 */
  window.addEventListener('error', function(ev){
    report('脚本错误', ev.message || '未知错误');
  });
})();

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
const history = { temp:[], volt:[], curr:[], load:[] };  // 曲线数据，最多 60 点
const MAX_POINTS = 60;

/* ---- 三类核心数据来源映射（后端 contract.CORE_DATA_GROUPS 的前端镜像）----
   ⚠️ 这不是第二套口径：真正的定义在 backend/app/integration/contract.py，
   下面只是把后端返回的 source 字段翻译成徽标的 class 名，
   避免在前端硬编码「哪个信号属于哪一类」。 */
const SOURCE_META = {
  '实测回传': {cls:'measured', tag:'实测回传'},
  '物理建模': {cls:'modeled',  tag:'物理建模'},
  '动力学推算': {cls:'derived', tag:'动力学推算'},
};
/* 信号 → 徽标的直接映射表。
   用于给单张卡片打来源标。键是信号名，值取自后端分组。
   位置类信号（joint1~6 / velocity / accel）由 CORE_DATA_GROUPS 的
   运动轨迹分组统一给出「实测回传」。 */
let SIGNAL_SOURCE = {};        // 信号名 → {cls, tag}，由 loadCoreGroups() 填充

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
/* 图表按canvas 集中登记，便于 resize 时统一重绘，也便于节流。
   之前只有 10Hz 推送时才会重画，窗口尺寸变化完全无感知——
   投影仪分辨率一变、评委手动调整窗口，曲线立刻拉伸模糊。
   现在登记在册，resize 触发后按最新数据重绘一遍即可复原。 */
const CHART_REGISTRY = [];

/* ---- 绘制节流（第二步优化引入）----
   【为什么要节流】
   后端每秒钟推10 帧数据，每帧都会调用 4 次 drawChart，
   也就是每秒 40 次 canvas 全量重绘。而显示器刷新通常是 60Hz，
   人眼根本看不出 40 次和 60 次的差别—— 多出来的 20 多次纯属浪费。
   在配置一般的老笔记本上，这些浪费会直接体现为曲线掉帧、界面发涩。

   【怎么节流】
   用 requestAnimationFrame 把「本刷新周期内多次请求」合并成「一次绘制」。
   关键点：rAF 的回调参数是时间戳，在同一帧内多次调用 rAF，
   浏览器只会执行最后一次，中间的自然被丢弃—— 这正是我们要的去重。
   而且 rAF 在标签页切到后台时浏览器会自动暂停，
   比自己判断 hidden 更可靠。

   【为什么不改调用处】
   4 个调用点各自加判断会重复 4 遍逻辑，容易漏。
   把节流收进函数内部，调用处一行不动，维护成本最低。 */
let _rafPending = false;
function schedulePaint(){
  if(_rafPending) return;      // 本帧已排队，等着就行
  _rafPending = true;
  requestAnimationFrame(() => {
    _rafPending = false;
    paintAllCharts();
  });
}

/* 把登记表里所有画布按最新数据画一遍 */
function paintAllCharts(){
  for(const r of CHART_REGISTRY){
    if(!r.data) continue;
    // 历史曲线即使点数不足也要画——它要负责显示「暂无数据」提示；
    // 实时曲线点数不足 2 个画不出曲线，早期返回即可，不必浪费画布。
    if(r.histKey) paintHistChart(r.id, r.data, r.histKey, r.color, r.unit);
    else if(r.data.length >= 2) paintChart(r.id, r.data, r.color, r.unit);
  }
}

/* 对外入口：登记数据 + 请求一次绘制。
   调用方无需关心节流细节，也无需改写原有调用方式。 */
function drawChart(canvasId, data, color, unit){
  let reg = CHART_REGISTRY.find(r => r.id === canvasId);
  if(!reg){ reg = {id: canvasId}; CHART_REGISTRY.push(reg); }
  reg.data = data; reg.color = color; reg.unit = unit;
  schedulePaint();
}

/* 实际绘制（只在rAF 回调里跑） */
function paintChart(canvasId, data, color, unit){
  const c = document.getElementById(canvasId);
  if(!c) return;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = 150;
  // 尺寸没变就不重设 canvas.width/height：
  // 重设会清空整块画布并复位变换，是曲线偶发闪一下的根源。
  const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
  if(c.width !== pw || c.height !== ph){
    c.width = pw; c.height = ph;
  }
  const ctx = c.getContext('2d');
  // setTransform 每次重置变换矩阵，比 scale 叠加更可靠：
  // 即便之前有残留缩放，本帧的坐标系也是干净的。
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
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

/* ================= 统一请求封装 =================
   【为什么需要这个函数】
   设备面板与趋势分析共 9 处调用它，但此前**从未定义过** ——
   因为每处调用都包在 try/catch 里且 catch 为空，ReferenceError 被静默吞掉，
   导致设备档案列表、一键连接、切换/删除档案、多设备协同、外设开关
   全部失效且页面毫无报错。设备面板是官方「≥3 台设备」指标的展示位，
   答辩时被点开就是空白，属于必须修的必修项。

   【约定的调用签名】（依据 9 处调用点反推，并与后端路由逐条核对）
     api(url)                → GET，返回解析后的 JSON
     api(url, 'POST', body)  → POST，body 自动 JSON 序列化
     api(url, 'DELETE')      → DELETE，无 body

   【顺便解决第 4 项：请求超时】
   原先全项目 AbortController 出现 0 次。答辩现场网络不稳时，
   fetch 会一直挂着，界面永远停在「生成中…」，操作员无从判断发生了什么。
   这里统一加超时：到点主动中断并抛出可读错误。

   【为什么超时后抛异常而不是静默返回 null】
   调用方多数已写了 try/catch，且多数 catch 是空的。
   抛异常至少保证 Promise 状态确定，不会让界面永久停在等待态。
   关键路径（设备面板）另行判断 pageHidden，避免后台标签页里误报。*/
const REQUEST_TIMEOUT_MS = 10000;

async function api(url, method, body){
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), REQUEST_TIMEOUT_MS);
  try{
    const opts = {
      method: method || 'GET',
      headers: {},
      signal: ctrl.signal,
    };
    if(body !== undefined && opts.method !== 'GET'){
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const r = await fetch(url, opts);
    // 后端出错时往往返回非 2xx，直接 .json() 会抛难懂的解析错误，
    // 这里先按文本取，再尝试解析，把后端的错误信息带出来。
    const text = await r.text();
    let data;
    try{
      data = text ? JSON.parse(text) : {};
    }catch(parseErr){
      throw new Error('响应不是合法 JSON（HTTP ' + r.status + '）');
    }
    if(!r.ok){
      const detail = (data && (data.error || data.detail))
                     || ('HTTP ' + r.status);
      throw new Error(detail);
    }
    return data;
  }catch(e){
    if(e && e.name === 'AbortError'){
      throw new Error('请求超时（超过 ' + (REQUEST_TIMEOUT_MS/1000) + ' 秒）');
    }
    throw e;
  }finally{
    clearTimeout(timer);   // 无论成功失败都要清，否则定时器会堆积
  }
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
      /* 【issue #8 · L1 修复 2026-10-21】provider/model 来自后端，转义 */
      el.innerHTML = '✅ 已接入 ' + esc(s.provider) + ' · 模型 <b>' + esc(s.model)
                    + '</b> · 已调用 ' + esc(s.call_count) + ' 次';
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
  }catch(e){ addLog('规则加载失败不阻塞页面：' + e.message, false); }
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
      /* 【issue #8 · L1 修复 2026-10-21】
         原来 h.color 直接插进 style="background:${h.color}" ——
         这是**属性注入**：内容里只要有一个双引号就能闭合属性、
         塞进 onmouseover 之类的事件处理器。
         h.detail / h.name / h.level_name 也都是后端来的字符串。
         全部走 esc() 转义。 */
      tr.innerHTML = `<td>${esc(h.started_at_text)}</td>`
        + `<td><span class="lvl-tag" style="background:${esc(h.color)}">${esc(h.level_name)}</span></td>`
        + `<td>${esc(h.name)}<br><span style="color:#6b7280">${esc(dur)}</span></td>`
        + `<td>${esc(h.detail)}</td>`;
      body.appendChild(tr);
    });
  }catch(e){ addLog('历史加载失败不阻塞页面：' + e.message, false); }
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

/* auto=true 表示这是**轮询类**失败（后台自动发的），
   可以在下次轮询成功时自动消除；
   默认 false 表示**手动类**（用户刚点的操作），需要他自己看到，
   只能通过「关闭提示」按钮清除。 */
function devMsg(text, ok, auto) {
  const el = document.getElementById('devMsg');
  if (!el) return;
  el.textContent = text;
  el.className = 'dev-msg show ' + (ok ? 'ok' : 'bad');
  clearTimeout(devMsg._t);
  /* 【review 修正 2026-10-22】显示/隐藏「关闭」按钮，
     让失败常驻提示真的有手动关闭途径（见 index.html 的 devMsgClose）。 */
  _syncDevMsgClose();
  /* 【review 修正 2026-10-21】成功消息 5 秒后自动消失没问题，
     但**失败消息不能消失** ——
     「设备状态读取失败」这种提示如果 5 秒后就没了，
     操作员根本没看见，却以为设备是正常的。

     【P3 修正 2026-10-22】上一版只做到「失败常驻」，
     但漏了清除时机：设备恢复后没有任何路径把它换掉，
     红色告警会**永久驻留** —— 操作员看到的是
     「设备读取失败」但设备其实已经好了。

     【review 三轮 2026-10-22 —— 上一版的注释与实现不符】
     上一版注释声称「下一次成功调用 devMsg(..., true) 会覆盖它
     并自动隐藏（loadDevices 每 5 秒都会调，所以能自愈）」——
     但**这条自愈路径根本不存在**：
       - loadDevices() 的成功分支只调 renderDevices(d)，
         从不调 devMsg(..., true)
       - setInterval(loadDevices, 5000) 里也没有任何 devMsg 调用

     结果：一次瞬时失败 → 红色「设备状态读取失败」**永久驻留**，
     此后设备恢复、列表正常刷新，那条告警还在 ——
     操作员被一条永不消失的**假告警**持续误导。
     实测复现：失败 1 次 + 成功轮询 20 次，className 仍是 dev-msg show bad。

     所以「失败常驻」不能无限制，得有明确退出路径：
       - devMsg(text, ok, **auto**) 的 auto=true 标记「**自动清除类**」
         （只有轮询失败 loadDevices 会这样标），靠下次成功自愈
       - 默认的（**手动操作类**：切换失败、控制失败）保持常驻 ——
         那是用户刚点的操作，需要他看见，只能用「关闭提示」按钮清除

     devMsgClear(true) 只清自动类，手动类留着。 */
  devMsg._autoFlag = (auto === true);
  if(ok){
    devMsg._t = setTimeout(() => { el.className = 'dev-msg'; }, 5000);
  }
}

/* 提示条「关闭」按钮的显隐跟随提示条。
   没有这个同步，按钮就一直是隐藏的死元素。 */
function _syncDevMsgClose() {
  const btn = document.getElementById('devMsgClose');
  const el = document.getElementById('devMsg');
  if (!btn || !el) return;
  btn.style.display = (el.className.indexOf('show') >= 0) ? '' : 'none';
}

/* 清除设备联调提示。
   autoOnly=true 时**只清自动类**（轮询失败），
   手动操作类（切换/控制失败）保持常驻 —— 那是用户刚点的操作。

   【review 修正 2026-10-22】上一版这个函数在整个 web/ 里**零引用**
   （无按钮、无 onclick），属于不可达的死代码 —— 用户没有任何关闭途径。
   现在有两个真实调用点：
     1. loadDevices() 成功分支自愈调用（见上）
     2. 提示条右侧的「关闭」按钮（见 devMsg 的 innerHTML）
   verify_panels.js 里有断言防止它再次变成死代码。 */
function devMsgClear(autoOnly) {
  const el = document.getElementById('devMsg');
  if (!el) return false;
  // 手动类提示（未标记 _autoFlag）不清，除非显式传 autoOnly=false
  if(autoOnly === true && !devMsg._autoFlag) return false;
  clearTimeout(devMsg._t);
  el.className = 'dev-msg';
  el.textContent = '';
  devMsg._autoFlag = false;
  _syncDevMsgClose();
  return true;
}

//设备档案 id 可能含中文（历史数据），拼接前要编码
function devUrl(id) {
  return '/api/connection/profiles/' + encodeURIComponent(id);
}

function renderDevices(d) {
  const list = document.getElementById('devList');

  /* 【结构兼容】这里的数据来自 /api/connection/status，
     而该接口的 profiles 字段是个对象（内含 count/current_id/profiles 数组），
     不是数组本身。之前代码直接 d.profiles.map(...) 会抛 TypeError，
     又因为外层是 try/catch 静默失败 —— 设备面板一直空白。
     下面同时兼容两种形态：数组 / 对象。*/
  const prof = d.profiles || {};
  const items = Array.isArray(prof) ? prof : (prof.profiles || []);
  const cur = prof.current_id || d.current_id || '';

  list.innerHTML = items.map(p => {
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
  const dev = d.devices || {};
  const ok = dev.connected || 0;
  const meets = dev.meets_min;
  st.innerHTML = '<span>设备档案 <b>' + items.length + '</b> 个</span>'
    + '<span>在线 <b class="' + (meets ? 'dev-ok' : 'dev-bad') + '">'
    + ok + '</b> 台</span>'
    + '<span>达标线≥3 台：<b class="'
    + (meets ? 'dev-ok' : 'dev-bad') + '">'
    + (meets ? '已达标' : '未达标') + '</b></span>'
    + '<span>当前目标 <b>' + esc(d.current_target || '') + '</b></span>';

  /* 标记「已经成功渲染过」——
     loadDevices 失败时据此判断能不能覆盖列表：
     成功过一次就别清空（清空会让操作员误以为设备全没了）。 */
  list.dataset.loaded = '1';
}

async function loadDevices() {
  try {
    const d = await api('/api/connection/status');
    renderDevices(d);
    /* 【review 修正 2026-10-22】自愈：读到了就说明上次失败是瞬时的，
       把自动类的失败提示清掉。

       为什么必须在这里显式清：loadDevices 的成功分支原本只调 renderDevices，
       从不碰 devMsg —— 而 devMsg 的失败态又会永久常驻。
       两者叠加的结果是「一次瞬时失败 → 假告警永不消失」。

       传 true = 只清自动类。手动操作类（切换档案失败、控制失败）
       仍然常驻 —— 那是用户刚点的操作，需要他自己看到。 */
    devMsgClear(true);
  } catch (e) {
    /* 这里原来完全吞掉异常，设备面板会永远停在「加载中…」，
       操作员会以为设备没连上，实际是接口报错。
       现在明确写出来 —— 失败要说人话。

       【review 修正 2026-10-21】原来失败时直接把 devList.innerHTML
       整个替换成错误消息 —— 这会把**已经渲染出来的设备列表清空**，
       操作员看到的不是"读取失败"而是"设备全没了"，更容易误判。
       改成：保留原列表，错误信息单独显示在提示条里。 */
    const box = document.getElementById('devList');
    if(box && !box.dataset.loaded){
      /* 首次就失败（还没有过成功的列表）—— 这时才显示占位错误 */
      box.innerHTML = '<div class="dev-msg bad">设备状态读取失败：' + esc(e.message) + '</div>';
    }
    devMsg('设备状态读取失败：' + e.message, false, true);  // auto=轮询类
    addLog('设备状态读取失败：' + e.message, false);
  }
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
    /* 【issue #8 · H4 修复 2026-10-21】口径要说准：
       这个数测的是「命令下发时序离散度」（各设备实际发出时刻的最大差），
       **不是**物理动作同步误差 —— 后者要设备侧时间戳/硬件触发才能测。
       所以措辞上区分开，别笼统说「动作时序误差」。 */
    devMsg('已向 ' + r.device_count + ' 台设备下发，命令下发时序离散度 '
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
    /* 【issue #8 · L1 修复 2026-10-21】device_name/state 来自后端，转义 */
    el.innerHTML = '上次控制：' + esc(r.device_name) + ' -> ' + esc(r.state)
      + '，耗时 ' + esc(r.cost_ms) + 'ms'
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
    }catch(e){ addLog('轮询失败忽略：' + e.message, false); }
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
  }catch(e){ addLog('加载失败不阻塞：' + e.message, false); }
}

async function loadAgStat(){
  try{
    const s = await (await fetch('/api/agent/stats')).json();
    document.getElementById('agStat').innerHTML =
      `已生成程序 <b>${s.generate_total}</b> 个　`
      + `安全拦截 <b>${s.blocked_total}</b> 次　`
      + `语法校验通过率 <b>${s.validate_pass_rate}%</b>`;
  }catch(e){ addLog('统计失败不阻塞：' + e.message, false); }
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
    }catch(e){ addLog('轮询失败忽略：' + e.message, false); }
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
  }catch(e){ addLog('加载失败不阻塞：' + e.message, false); }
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
  }catch(e){ addLog('统计失败不阻塞：' + e.message, false); }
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
   与实时曲线的区别：x 轴是时间戳，要显示成 HH:MM 而不是序号。
   同 drawChart：这里只登记 + 排队，实际绘制交给 paintHistChart。*/
function drawHistChart(canvasId, pts, key, color, unit){
  let reg = CHART_REGISTRY.find(r => r.id === canvasId);
  if(!reg){ reg = {id: canvasId}; CHART_REGISTRY.push(reg); }
  reg.data = pts; reg.color = color; reg.unit = unit; reg.histKey = key;
  schedulePaint();
}

function paintHistChart(canvasId, pts, key, color, unit){
  const c = document.getElementById(canvasId);
  if(!c) return;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = 180;
  // 同 paintChart：尺寸未变则不重设，避免清空画布造成闪烁
  const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
  if(c.width !== pw || c.height !== ph){
    c.width = pw; c.height = ph;
  }
  const ctx = c.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);   // 重置变换，比 scale 叠加可靠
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
  }catch(e){ addLog('查询失败不阻塞页面：' + e.message, false); }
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
  }catch(e){ addLog('统计失败不阻塞页面：' + e.message, false); }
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
  }catch(e){
    /* 这里原来完全吞掉异常，顶部那排指标（采集频率 / 时延 / 报警计数）
       会**静默冻结在旧值** —— 评委看到的是一个还在跳动的正常页面，
       实际后台早就断了。冻结比报错更危险，因为它骗人。
       现在至少在日志区留一条，页面其他部分照常刷新。 */
    addLog('状态刷新失败（顶部指标可能显示旧值）：' + e.message, false);
  }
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

    /* 传感器阈值分级徽标
       移植自 React 版 SensorPanel.jsx 的 warn/crit 判定（那边是唯一有这个功能的）。
       阈值取自后端 backend/app/services/diagnostics.py 的同一套判据，
       与诊断算法保持一致 —— 前端显示的等级和真报警等级不会打架。 */
    if(s.temp_1  !== undefined) setSensorLevel('lvTemp', s.temp_1, 70, 80, 90, '℃');
    if(s.voltage_1 !== undefined) setSensorLevel('lvVolt', s.voltage_1, 240, 245, 250, 'V');
    if(s.current_1 !== undefined) setSensorLevel('lvCurr', s.current_1, null, 10, 15, 'A');

    // 负载率（赛题三类核心数据之三，动力学推算值）
    // 读帧顶层字段——后端已在采集循环里从 sensors 提升上来了。
    if(f.load_rate !== undefined && f.load_rate !== null){
      const lr = f.load_rate;
      const el = document.getElementById('loadRate');
      if(el) el.textContent = lr.toFixed(1);
      // 进度条分档：与 diagnostics 的过载阈值口径一致（80% 提示 / 92% 警告）
      const bar = document.getElementById('loadBar');
      if(bar){
        bar.style.width = Math.min(100, Math.max(0, lr)) + '%';
        bar.className = 'load-bar-fill ' + (lr >= 92 ? 'danger' : (lr >= 80 ? 'warn' : 'ok'));
      }
    }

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
      if(f.load_rate !== undefined && f.load_rate !== null){
        push(history.load, f.load_rate);
        drawChart('cLoad', history.load, '#b45309', '%');
      }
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

/* ================= 渲染三类核心数据来源面板 =================
   分组、信号清单、来源判定全部来自后端 contract.CORE_DATA_GROUPS，
   前端只负责把 source 字符串映射成徽标样式，不自行判断。 */
function renderCoreGroups(groups){
  const box = document.getElementById('coreGroups');
  if(!box) return;
  box.innerHTML = '';
  if(!groups || !groups.length){
    box.innerHTML = '<div class="empty-ok">后端未返回核心数据分组</div>';
    return;
  }
  groups.forEach(g => {
    const meta = SOURCE_META[g.source] || {cls:'modeled', tag:g.source || '未标注'};
    // 重建信号 → 来源映射，供地址表与后续展示复用
    (g.signals || []).forEach(s => { SIGNAL_SOURCE[s] = meta; });

    const div = document.createElement('div');
    div.className = 'core-group ' + meta.cls;
    const note = g.authentic
      ? (g.source_desc || '真实测量数据，答辩可直接称「实测回传」')
      : '⚠ 非传感器实测：' + (g.source_desc || '答辩须主动说明推算口径');
    div.innerHTML =
        `<div class="core-group-top">`
      +   `<span class="core-group-name">${esc(g.group)}</span>`
      +   `<span class="src-tag ${meta.cls}">${esc(meta.tag)}</span>`
      + `</div>`
      + `<div class="core-group-official">${esc(g.official)}</div>`
      + `<div class="core-group-signals">${esc((g.signals || []).join(' · '))}</div>`
      + `<div class="core-group-note">${esc(note)}</div>`;
    box.appendChild(div);
  });
}

/* ================= 加载地址表 ================= */
async function loadAddressMap(){
  try{
    const m = await (await fetch('/api/address-map')).json();

    // 三类核心数据来源面板（字段来自 contract.CORE_DATA_GROUPS）
    renderCoreGroups(m.core_data_groups);

    document.getElementById('target').textContent =
      `${m.protocol} · ${m.host}:${m.port} · 从站 ID ${m.slave_id} · 字节序 ${m.byte_order_desc}`;
    const body = document.getElementById('addrBody');
    body.innerHTML = '';
    m.registers.forEach(r => {
      // 每行末尾补一个来源徽标，让评委一眼看到哪几个是「真测的」
      const meta = SIGNAL_SOURCE[r.name];
      const tag = meta ? `<span class="src-tag ${meta.cls}">${esc(meta.tag)}</span>` : '';
      const tr = document.createElement('tr');
      tr.innerHTML = `<td><b>${esc(r.name)}</b></td>`
        + `<td>${r.type}</td>`
        + `<td>${r.type === 'HR' ? r.address + '~' + (r.address+1) : r.address}</td>`
        + `<td><span class="tag ${r.direction === '读' ? 'read' : 'write'}">${r.direction}</span></td>`
        + `<td>${esc(r.desc)} ${r.unit ? '(' + r.unit + ')' : ''} ${tag}</td>`;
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

/* ================= 窗口缩放时重绘画图 =================
   【为什么要防抖】
   拖动窗口边缘时 resize 每秒可触发上百次，每次都重绘 6 张canvas
   会把主线程占满，反而更卡。用 150ms 防抖：拖动过程中不画，
   松手稳定后才画一次。

   【为什么不能用 devicePixelRatio 变化来代替 resize]
   浏览器缩放（Ctrl+/-）也会改变 devicePixelRatio，但不一定触发
   逐元素的 clientWidth 更新时机，两者都监听更稳妥。

   【为什么这里调 paintAllCharts 而不是重新登记】
   登记表里已存着最新数据，直接画一遍即可；
   走 drawHistChart 反而会多绕一层 schedulePaint，多等一个刷新帧。*/
(function setupResizeRedraw(){
  let timer = null;
  function onResize(){
    if(timer) clearTimeout(timer);
    timer = setTimeout(() => { timer = null; paintAllCharts(); }, 150);
  }
  window.addEventListener('resize', onResize);
  window.addEventListener('orientationchange', onResize);
})();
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

/* ================= 一致性验证面板 =================
   【为什么要有这个面板】
   决赛要求原文：「验证虚拟仿真与实体控制逻辑的一致性」。
   后端 /api/consistency/* 三个端点早就实现好了（提交 3e0d226），
   但原来只有 React 版 web/src/components/ConsistencyPanel.jsx 有界面 ——
   而现场跑的是这份单文件版，导致这个决赛硬指标在页面上没有任何入口。
   本段就是把它移植过来（原生 JS，不用 React 语法）。

   【验证方法：写后读回 round-trip】
   被动只读只能证明「有数据」，写后读回才能证明「字节序与地址映射没有错位」。
   每个可写信号写入已知探测值 → 立即读回 → 比对 → 恢复原值。
   恢复失败会明确标红，不会静默留下探测值。 */

/* 后端返回的信号名是拼音（契约里的名字），这里给出中文标签，
   答辩时评委看中文更直观。 */
const CV_SIGNAL_LABEL = {
  robot_running:    '机器人启停',
  gripper_close:    '夹爪闭合',
  minglingma:       '指令码',
  minglingfujiazhi: '指令附加值',
  minglingzhixing:  '指令执行',
};

function cvLabel(name){
  return CV_SIGNAL_LABEL[name] || name;
}

function cvSetText(id, text, cls){
  const el = document.getElementById(id);
  if(!el) return;
  el.innerHTML = cls ? ('<span class="' + cls + '">' + text + '</span>') : text;
}

/* 设置**已转义**的 HTML 片段。
   【为什么需要它 —— review 修正 2026-10-21】
   cvSetText 直接拼 innerHTML，调用方若把用户输入或异常信息塞进去就成了 XSS。
   典型例子：轨迹优化里 JSON.parse 失败时，V8 的报错会**回显输入原文**：
       SyntaxError: Unexpected token '<', "<img src=x onerror=alert(1)>" is not valid JSON
   这个字符串原样进 innerHTML 就会执行。

   用法：凡是内容里可能混入用户输入或异常信息的，**必须**走这个函数，
   并且在拼接前对动态部分调用 esc()。 */
function cvSetHtml(id, html, cls){
  const el = document.getElementById(id);
  if(!el) return;
  el.innerHTML = cls ? ('<span class="' + cls + '">' + html + '</span>') : html;
}

/* 执行写后读回一致性验证 */
async function runConsistencyVerify(){
  const btn = document.getElementById('cvVerifyBtn');
  const badge = document.getElementById('cvBadge');
  if(btn){ btn.disabled = true; btn.textContent = '验证中…'; }
  if(badge) badge.innerHTML = '';
  cvSetText('cvWarn', '');
  cvSetText('cvChecks', '');

  try{
    const r = await api('/api/consistency/verify', 'POST');
    renderConsistencyResult(r);
    addLog('一致性验证：' + (r && r.passed) + '/' + (r && r.total) + ' 一致'
      + ((r && r.restored) ? '，探测值已恢复' : '，探测值未恢复'), !!(r && r.ok && r.restored));
  }catch(e){
    cvSetHtml('cvWarn', '验证失败：' + esc(e.message), 'cv-warn');
    addLog('一致性验证失败：' + e.message, false);
  }finally{
    if(btn){ btn.disabled = false; btn.textContent = '执行一致性验证'; }
  }
}

/* 渲染验证结果：一致项统计 + 探测值恢复状态 + 逐项明细表 */
function renderConsistencyResult(r){
  if(!r) return;

  const badge = document.getElementById('cvBadge');
  if(badge){
    const good = r.ok && r.restored;
    badge.innerHTML = '<span class="tag ' + (good ? 'write' : 'read') + '">'
      + (good ? '全部一致' : '存在不一致') + '</span>';
  }

  const total = r.total ?? 0;
  const passed = r.passed ?? 0;
  const allOk = (total > 0 && passed === total);
  const metrics = document.getElementById('cvMetrics');
  if(metrics){
    metrics.innerHTML =
      '<div class="cv-metric"><span class="v ' + (allOk ? 'ok' : 'bad') + '">'
        + passed + '/' + total + '</span><span class="l">一致项</span></div>'
      + '<div class="cv-metric"><span class="v ' + (r.restored ? 'ok' : 'bad') + '">'
        + (r.restored ? '已恢复' : '未恢复') + '</span><span class="l">探测值状态</span></div>';
  }

  /* 探测值没恢复 = 现场设备状态被改坏了，必须明确告警，不能静默 */
  if(!r.restored){
    cvSetText('cvWarn',
      '验证过程未能恢复全部探测值，请检查设备状态后重试。留下探测值比不验证更危险。', 'cv-warn');
  }

  /* 全部校验项都读不到值 → 十有八九是「连错从站」。
     这个坑踩过很多次：面板显示全 0，却不是代码问题。
     明确提示操作员切档案，比让他对着 0 发呆有用得多。 */
  if(total > 0 && passed === 0 && (r.checks || []).length){
    const allNull = (r.checks || []).every(c => c.expected === null || c.expected === undefined
      || c.actual === null || c.actual === undefined);
    if(allNull){
      cvSetText('cvWarn',
        '所有信号都读不到值 —— 多半是当前激活的设备档案与实际连接的从站不是同一个'
        + '（数字孪生产线走 1502，自研模拟器走 502，连错时读到的就是全 0）。'
        + '请在「设备联调」里切换到正确档案后重试。', 'cv-warn');
    }
  }

  const checks = r.checks || [];
  const box = document.getElementById('cvChecks');
  if(box){
    if(!checks.length){
      box.innerHTML = '<div class="cv-empty">没有可验证的信号（从站未连接时无法执行写后读回）。</div>';
      return;
    }
    let html = '<div class="cv-sub">逐项结果</div><div class="cv-tbl-wrap"><table class="cv-tbl">'
      + '<thead><tr><th>信号</th><th>类型</th><th class="num">写入</th>'
      + '<th class="num">读回</th><th>结论</th></tr></thead><tbody>';
    for(const c of checks){
      html += '<tr>'
        + '<td>' + cvLabel(c.name) + '</td>'
        + '<td>' + (c.kind ?? '—') + '</td>'
        + '<td class="num">' + (c.expected ?? '—') + '</td>'
        + '<td class="num">' + (c.actual ?? '—') + '</td>'
        + '<td><span class="tag ' + (c.ok ? 'write' : 'read') + '">'
        + (c.ok ? '一致' : '不一致') + '</span></td>'
        + '</tr>';
    }
    box.innerHTML = html + '</tbody></table></div>';
  }
}

/* 加载验证方法说明 + 孪生软件安装位置 */
async function loadConsistencyMethods(){
  const btn = document.getElementById('cvMethodsBtn');
  if(btn){ btn.disabled = true; btn.textContent = '加载中…'; }
  try{
    const m = await api('/api/consistency/methods');
    const inst = await api('/api/integration/install').catch(() => null);

    let html = '<div class="cv-sub">验证方法与安全约束</div>'
      + '<div class="cv-note" style="margin-bottom:6px">方法：' + (m.method ?? '—') + '</div>'
      + '<ol class="cv-ol">';
    for(const s of (m.steps || [])) html += '<li>' + s + '</li>';
    html += '</ol><div class="cv-note" style="margin-bottom:4px">安全约束</div><ul class="cv-ol">';
    for(const s of (m.safety || [])) html += '<li>' + s + '</li>';
    html += '</ul><div class="cv-note">本次将验证的信号：'
      + (m.writable_signals || []).map(cvLabel).join('、') + '</div>';
    cvSetText('cvMethods', html);

    /* 孪生软件安装位置：证明「自备运行环境」这条合规要求已落实 */
    const ib = document.getElementById('cvInstall');
    if(ib){
      if(!inst){
        ib.innerHTML = '';
      }else if(inst.found){
        ib.innerHTML = '<div class="cv-sub">孪生软件安装位置</div><div class="cv-tbl-wrap"><table class="cv-tbl"><tbody>'
          + '<tr><td>安装目录</td><td>' + (inst.root ?? '—') + '</td></tr>'
          + '<tr><td>版本</td><td>' + (inst.version || '—') + '</td></tr>'
          + '<tr><td>发现策略</td><td>' + (inst.source ?? '—') + '</td></tr>'
          + '<tr><td>主程序</td><td>' + (inst.executable ?? '—') + '</td></tr>'
          + '</tbody></table></div>';
      }else{
        ib.innerHTML = '<div class="cv-sub">孪生软件安装位置</div>'
          + '<div class="cv-empty">未找到安装（' + (inst.reason ?? '未知原因') + '）</div>';
      }
    }
  }catch(e){
    cvSetHtml('cvMethods', '<div class="cv-warn">加载失败：' + esc(e.message) + '</div>');
  }finally{
    if(btn){ btn.disabled = false; btn.textContent = '查看方法与安装位置'; }
  }
}

/* ================= 运动学参数库与轨迹优化面板 =================
   【为什么要有这个面板】
   赛题 2.2.1 第②条：「运动轨迹优化，自动规避奇异点与碰撞风险，缩短无效运动路径」。
   后端 services/trajectory.py + services/kinematics.py 早就实现好了（提交 3e0d226），
   原来也只有 React 版有界面，现场的单文件版没有入口 —— 这里移植过来。

   【注意】写的是原生 JS，不是 React。现场加载的是这一份。 */

/* 示例轨迹：故意包含三类问题，便于现场演示优化效果
   —— 按默认型号 IRB 2600-12/1.85 的限位设计：
      第 5 点 A5=0        → 奇异点（Cross456 构型看 A5，腕心退化）
      第 7 点 A2=170      → 超 IRB 2600 的 A2 上限（+155°）
      第 6 点 A3=120      → 超 IRB 2600 的 A3 上限（+75°）
      若干共线中间点      → 无效路径可缩短

   ⚠️ 这组数值是照着 IRB 2600 的限位挑的。
   切到 IRB 120 时限位完全不同（A2 -100~130、A3 -70~200），
   同一组点会呈现不同的优化结果 —— 这本身就是很好的演示素材。 */
/* 各型号专属的示例轨迹
   —— 切换型号时自动换成对应的那一组。

   【为什么要按型号准备不同的轨迹】
   每款机器人的关节限位不同，同一组轨迹在不同型号下的判定结果自然不同。
   这里给每款都配一组「刚好能触发该型号典型问题」的轨迹，
   现场演示时切下拉框 → 轨迹和优化结果同时变，效果一目了然。

   实测各型号触发的超限关节（后端 optimize_trajectory 跑出来的）：
     ABB IRB120          限位 5 项：A5×3 / A2 / A6      （A5 上限 130）
     ABB IRB 2600-12/1.85 限位 7 项：A3×4 / A5×2 / A2   （A3 上限仅 75，且方向反）
     库卡 KR AGILUS      限位 10 项：A2×5 / A5×3 / A3 / A6（A2 上限仅 25°，最严）
     发那科 LR Mate 200iD 限位 7 项：A5×3 / A4×2 / A2 / A6
     埃夫特 ESTAR        限位 7 项：A5×3 / A4×2 / A2 / A6

   每组都含 A5=0 的奇异点（第 5 点）与共线中间点，三类问题都会报到。 */
const TJ_SAMPLES = {
  /* 产线实际机型。含 A2=170（超 +155）、A3=120（超 +75） */
  'abb_irb2600_12_185': [
    [0, 0, 0, 0, 0, 0],
    [10, 20, 30, 40, 50, 60],
    [20, 40, 60, 80, 100, 120],
    [30, 60, 90, 120, 150, 180],
    [40, 80, 120, 160, 200, 0],
    [50, 100, 150, 200, 60, 300],
    [60, 170, 120, 240, 120, 350],
  ],
  /* 官方点名款。含 A2=140（超 +130）、A6=500（超 ±400） */
  'abb_irb120': [
    [0, 0, 0, 0, 0, 0],
    [10, 20, 30, 40, 50, 60],
    [20, 40, 60, 80, 100, 120],
    [30, 60, 90, 120, 150, 180],
    [40, 80, 120, 160, 200, 0],
    [50, 100, 150, 200, 60, 300],
    [60, 140, 180, 240, 140, 500],
  ],
  /* 库卡 A2 上限只有 25°，所以 A2 全程偏高 → 触发最多 */
  'kuka_kr_agilus': [
    [0, 0, 0, 0, 0, 0],
    [10, 15, 30, 40, 50, 60],
    [20, 30, 60, 80, 100, 120],
    [30, 40, 90, 120, 150, 180],
    [40, 50, 120, 160, 200, 0],
    [50, 60, 150, 200, 60, 300],
    [60, 80, 180, 240, 130, 400],
  ],
  /* 发那科 A4 限位较窄（±190）→ 触发 A4 */
  'fanuc_lr_mate_200id': [
    [0, 0, 0, 0, 0, 0],
    [10, 20, 30, 40, 50, 60],
    [20, 40, 60, 80, 100, 120],
    [30, 60, 90, 120, 150, 180],
    [40, 80, 120, 160, 200, 0],
    [50, 100, 150, 200, 60, 300],
    [60, 150, 180, 240, 130, 400],
  ],
  /* 埃夫特 A4 ±180 / A2 ±110 → 触发 A4 与 A2 */
  'efort_estar': [
    [0, 0, 0, 0, 0, 0],
    [10, 20, 30, 40, 50, 60],
    [20, 40, 60, 80, 100, 120],
    [30, 60, 90, 120, 150, 180],
    [40, 80, 120, 160, 200, 0],
    [50, 100, 150, 200, 60, 300],
    [60, 120, 180, 240, 130, 400],
  ],
};

/* 取某型号的示例轨迹；没有专属的就用产线机型那组 */
function tjSampleFor(modelKey){
  return TJ_SAMPLES[modelKey] || TJ_SAMPLES['abb_irb2600_12_185'];
}

/* ---- 示例轨迹的填充保护 -------------------------------------------
   【为什么需要这个】
   型号切换时要把轨迹换成该型号的专属示例，但**不能无条件覆盖**：
   用户手输的轨迹点会被静默冲掉，且不可撤销。

   判据：只有「内容为空」或「内容仍等于上一次自动填充的示例」
   时才覆盖。也就是——
     用户没动过      → 跟着换（正常演示路径）
     用户手改过      → 保留用户输入，不动
   记录 lastAutoFilled 就是为了区分这两种情况。 */
let TJ_LAST_AUTO_FILLED = '';

/* 按型号填充示例轨迹；返回 true 表示确实填了 */
function tjApplySample(modelKey, force){
  const ta = document.getElementById('tjPoints');
  if(!ta) return false;
  const cur = (ta.value || '').trim();
  /* 已被用户改过（既非空、也不等于上次自动填的内容）→ 保留 */
  if(!force && cur && cur !== TJ_LAST_AUTO_FILLED) return false;
  const next = JSON.stringify(tjSampleFor(modelKey));
  ta.value = next;
  TJ_LAST_AUTO_FILLED = next;
  return true;
}

const TJ_KIND_LABEL = {
  singularity: '奇异点',
  limit: '关节限位',
  velocity: '超速',
  accel: '跳变',
  jump: '跳变',
  path: '路径',
};

/* 运动学参数库：展示各型号的约束，作为轨迹优化的依据 */
async function loadKinematicsModels(){
  const box = document.getElementById('tjModels');
  const sel = document.getElementById('tjModel');
  try{
    const d = await api('/api/kinematics/models');
    const list = d.models || [];
    if(box){
      if(!list.length){
        box.innerHTML = '<div class="cv-empty">未加载到运动学参数库。</div>';
      }else{
        let html = '';
        for(const m of list){
          html += '<div class="tj-model">'
            + '<div class="tj-model-top"><span class="tj-model-name">' + m.name + '</span>'
            + '<span class="tj-kind' + (m.config === 'cross456' ? '' : ' warn') + '">'
            + m.config_name + '</span></div>'
            + '<div class="tj-model-metrics">'
            + '<span class="metric">负载 <b>' + m.payload_kg + '</b> kg</span>'
            + '<span class="metric">臂展 <b>' + m.max_reach_mm + '</b> mm</span>'
            + '<span class="metric">重复精度 <b>' + m.repeatability_mm + '</b> mm</span>'
            + '<span class="metric">轴数 <b>' + m.axes + '</b></span>'
            + '</div>'
            + (m.scene_override ? '<div class="cv-note ok">已注入场景级关节范围（当前生效）</div>' : '')
            + '</div>';
        }
        box.innerHTML = html;
      }
    }
    if(sel){
      const cur = sel.value;
      let opts = '';
      for(const m of list) opts += '<option value="' + m.model_key + '">' + m.name + '</option>';
      sel.innerHTML = opts;
      /* 保留用户已选的型号；没有就默认选产线实际用的 IRB 2600-12/1.85。
         注意：IRB 2600 的 A3 限位方向与 IRB 120 相反（-180~+75 vs -70~+200），
         用错型号会把合法姿态判成超限，然后往错方向"夹"。 */
      const preferred = 'abb_irb2600_12_185';
      if(cur && list.some(m => m.model_key === cur)){
        sel.value = cur;
      }else if(list.some(m => m.model_key === preferred)){
        sel.value = preferred;
      }
      /* 下拉定下来之后，轨迹要跟着换成该型号的专属示例。
         否则会出现「型号是 IRB 2600、轨迹却是 IRB 120 的那组」的不一致。

         用同一个保护判据（不 force）：这个请求是异步的，
         若用户在它返回前已经手输了轨迹，不能被冲掉。 */
      tjApplySample(sel.value, false);
    }
  }catch(e){
    if(box) box.innerHTML = '<div class="cv-warn">运动学参数库加载失败：' + e.message + '</div>';
  }
}

/* 型号下拉变化时同步更新示例轨迹（换型号意味着限位不同） */
function tjModelChanged(){
  const sel = document.getElementById('tjModel');
  if(!sel) return;
  /* 切换型号时换成该型号专属的示例轨迹 ——
     不同机器人的限位不同，同一组点在不同型号下判定结果不同。
     现场演示时切一下下拉框，轨迹与优化结果同时变化，
     能直观说明「我们按实际机型做约束，不是套模板」。

     但**用户手输的轨迹不会被覆盖** ——
     判据见 tjApplySample：内容为空或仍等于上次自动填充值时才替换。 */
  tjApplySample(sel.value, false);
}

/* 加载优化项与阈值说明 */
async function loadOptimizeMethods(){
  const box = document.getElementById('tjMethods');
  try{
    const m = await api('/api/agent/optimize-methods');
    let html = '<div class="cv-sub">优化项与阈值</div>'
      + '<div class="cv-tbl-wrap"><table class="cv-tbl">'
      + '<thead><tr><th>优化项</th><th>判据</th></tr></thead><tbody>';
    for(const c of (m.checks || [])){
      html += '<tr><td>' + c.name + '</td><td>' + c.desc + '</td></tr>';
    }
    html += '</tbody></table></div><div class="cv-note">' + (m.note ?? '') + '</div>';
    if(box) box.innerHTML = html;
  }catch(e){
    if(box) box.innerHTML = '<div class="cv-warn">优化项加载失败：' + e.message + '</div>';
  }
}

/* 执行轨迹优化 */
async function runTrajectoryOptimize(){
  const btn = document.getElementById('tjRunBtn');
  const ta = document.getElementById('tjPoints');
  const sel = document.getElementById('tjModel');
  cvSetText('tjError', '');
  cvSetText('tjResult', '');
  cvSetText('tjMetrics', '');

  if(btn){ btn.disabled = true; btn.textContent = '优化中…'; }
  try{
    const points = JSON.parse(ta.value);
    if(!Array.isArray(points) || !points.length){
      throw new Error('轨迹点须为非空数组，形如 [[a1..a6], ...]');
    }
    const r = await api('/api/agent/optimize-trajectory', 'POST', {
      points: points,
      model_key: sel ? sel.value : 'abb_irb2600_12_185',
      interval_s: 1.0,
    });
    renderTrajectoryResult(r);
    const s = r.stats || {};
    addLog('轨迹优化：奇异点修复 ' + (s.singularity_fixed ?? 0)
      + '，限位夹紧 ' + (s.limit_clamped ?? 0)
      + '，共线点移除 ' + (s.points_removed ?? 0), r.ok !== false);
  }catch(e){
    /* e.message 会回显用户输入原文（JSON.parse 的报错带输入片段），
       必须转义后再进 DOM —— 见 cvSetHtml 的说明。 */
    cvSetHtml('tjError', '<div class="cv-warn">优化失败：' + esc(e.message) + '</div>');
    addLog('轨迹优化失败：' + e.message, false);
  }finally{
    if(btn){ btn.disabled = false; btn.textContent = '执行优化'; }
  }
}

/* 渲染优化结果：6 项统计 + 问题记录表 + 优化后轨迹 */
function renderTrajectoryResult(r){
  if(!r) return;
  if(r.ok === false){
    /* r.stats.error 来自后端响应，同样不能裸进 innerHTML */
    cvSetHtml('tjError', '<div class="cv-warn">'
      + esc((r.stats && r.stats.error) ? r.stats.error : '优化失败') + '</div>');
    return;
  }
  const s = r.stats || {};
  const saved = s.travel_saved_deg ?? 0;
  const metrics = document.getElementById('tjMetrics');
  if(metrics){
    metrics.innerHTML =
      '<div class="cv-metric"><span class="v">' + (r.point_count_before ?? 0) + '</span><span class="l">点数</span></div>'
      + '<div class="cv-metric"><span class="v ok">' + (r.point_count_after ?? 0) + '</span><span class="l">优化后</span></div>'
      + '<div class="cv-metric"><span class="v ' + (saved > 0 ? 'ok' : '') + '">' + saved + '</span><span class="l">行程节省 °</span></div>'
      + '<div class="cv-metric"><span class="v">' + (s.singularity_fixed ?? 0) + '</span><span class="l">奇异点修复</span></div>'
      + '<div class="cv-metric"><span class="v">' + (s.limit_clamped ?? 0) + '</span><span class="l">限位夹紧</span></div>'
      + '<div class="cv-metric"><span class="v">' + (s.points_removed ?? 0) + '</span><span class="l">共线点移除</span></div>';
  }

  const issues = r.issues || [];
  let html = '';
  if(issues.length){
    html += '<div class="cv-sub">问题记录（' + issues.length + ' 项）</div>'
      + '<div class="cv-tbl-wrap"><table class="cv-tbl">'
      + '<thead><tr><th>点</th><th>关节</th><th>类型</th><th>处理</th><th>说明</th></tr></thead><tbody>';
    for(const iss of issues){
      const kind = TJ_KIND_LABEL[iss.kind] || iss.kind;
      const corrected = iss.severity === 'corrected';
      html += '<tr>'
        + '<td class="num">' + (iss.point_index ?? '—') + '</td>'
        + '<td class="num">' + (iss.joint_index ?? '—') + '</td>'
        + '<td><span class="tj-kind' + (corrected ? '' : ' warn') + '">' + kind + '</span></td>'
        + '<td><span class="tag ' + (corrected ? 'write' : 'read') + '">'
        + (corrected ? '已修正' : '告警') + '</span></td>'
        + '<td>' + (iss.detail ?? '') + '</td>'
        + '</tr>';
    }
    html += '</tbody></table></div>';
  }else{
    html += '<div class="cv-empty">未发现问题，轨迹合法。</div>';
  }
  html += '<div class="cv-sub">优化后轨迹</div>'
    + '<div class="code-box">' + JSON.stringify(r.optimized ?? []) + '</div>';
  cvSetText('tjResult', html);
}

/* 页面加载时初始化这两个面板 */
(function initVerifyPanels(){
  /* 轨迹初值先按默认型号填；loadKinematicsModels() 拿到真实列表后会再同步一次，
     保证「下拉选中什么，轨迹就是哪款型号的」始终一致。

     走 tjApplySample 是为了登记 TJ_LAST_AUTO_FILLED ——
     之后才能区分「用户没动过」与「用户手改过」，
     切型号时才不会冲掉用户输入。 */
  tjApplySample('abb_irb2600_12_185', true);
  loadKinematicsModels();
  loadOptimizeMethods();
})();

/* ================= 传感器阈值分级徽标 =================
   移植自 React 版 web/src/components/SensorPanel.jsx（那边唯一有这个功能）。
   阈值与后端 backend/app/services/diagnostics.py 的诊断判据保持一致，
   所以前端徽标的等级和真报警等级不会打架。

   等级：
     正常 → hint 达到 → warn 达到 → crit 达到
   徽标显示具体判据值，评委能直接看到"为什么这一格变色"。 */
function setSensorLevel(id, value, hintHigh, warnHigh, critHigh, unit){
  const el = document.getElementById(id);
  if(!el) return;
  let cls = '', text = '正常';

  if(critHigh !== null && critHigh !== undefined && value >= critHigh){
    cls = 'src-tag derived';  // 用暖色底表示紧急
    text = '紧急 ≥' + critHigh + unit;
    el.style.background = 'var(--danger-light)';
    el.style.color = 'var(--danger)';
    el.style.borderColor = '#fca5a5';
  }else if(warnHigh !== null && warnHigh !== undefined && value >= warnHigh){
    cls = 'src-tag derived';
    text = '警告 ≥' + warnHigh + unit;
    el.style.background = '#fef3c7';
    el.style.color = 'var(--warn)';
    el.style.borderColor = '#fcd34d';
  }else if(hintHigh !== null && hintHigh !== undefined && value >= hintHigh){
    cls = 'src-tag modeled';
    text = '提示 ≥' + hintHigh + unit;
    el.style.background = 'var(--primary-light)';
    el.style.color = 'var(--primary)';
    el.style.borderColor = '#93c5fd';
  }else{
    el.style.background = 'var(--success-light)';
    el.style.color = 'var(--success)';
    el.style.borderColor = '#86efac';
    /* 正常级的上界是「提示阈值」而不是「警告阈值」。
       【review 修正 2026-10-21】原来这里写的是 warnHigh，
       导致温度 65℃ 时徽标显示「正常 <80℃」，
       可 70℃ 就已经进「提示 ≥70℃」了 —— 同一块面板上两个判据自相矛盾。
       判据应该与实际分级严格一致：
         正常 < hint  →  提示 ≥ hint  →  警告 ≥ warn  →  紧急 ≥ crit
       没有提示级的量（如电流 hint=null），
       正常级上界就退到警告阈值。 */
    const normalBound = (hintHigh !== null && hintHigh !== undefined) ? hintHigh : warnHigh;
    text = '正常 <' + normalBound + unit;
  }
  el.className = 'src-tag';
  el.textContent = text;
}

/* ================= 一键切到数字孪生（1502）=================
   移植自 React 版 web/src/components/DevicePanel.jsx 的 switchToTwin。

   【为什么必须有这个按钮 —— Step46 实测】
   现场现象：页面关节位置与速度永远 0.00。
   实测根因：后端激活的是 502 的 PLC 档案，而 Sim IPT 的数据在 1502。
   **不是同步机制坏了，是连错了从站。**
   模拟器 HR 0~11 按设计为空，页面读到真值 0，显示 0.00 而非 --。

   原来要解这个问题得先在页面新建档案再点连接，步骤多；
   这个按钮把「新建 + 连接 + 切换」压成一次点击。 */
async function switchToTwin(){
  devMsg('正在切换到数字孪生（1502）…', true);
  try{
    const r = await api('/api/connection/twin', 'POST', {});
    const target = (r && r.current_target) || '1502';
    devMsg('已切到数字孪生产线：' + target
      + '。若关节角仍显示 0.00，请确认 Sim IPT 已启动并连上 1502。', true);
    addLog('设备已切换到数字孪生：' + target, true);
    await loadDevices();
  }catch(e){
    devMsg('切换失败：' + e.message, false);
    addLog('切换数字孪生失败：' + e.message, false);
  }
}

/* ================= PLC 程序解释执行验证 =================
   【为什么要第四层】
   原来的三层校验全是**静态**的：读文本、数格式、查冲突。
   它们回答不了「这段程序跑起来对不对」。

   典型案例（2026-10-21 实测）：三菱版取件曾写
       MOV K30  D202      ← 夹持力写进数据寄存器
       LD   D202           ← 把数据寄存器当位触点用
       OUT  Y20            ← 夹爪输出
   数据寄存器与中间位是不同的存储区，Y20 永远不导通，
   **而静态校验给的是 valid=True / score=1.0（满分）**。

   第四层用软件PLC 解释器把梯形图真跑一遍，
   置位启动信号 → 执行 N 个扫描周期 → 检查输出是否按工艺动作。
   这证明的是**行为正确性**。

   对应官方量化指标 8「程序编译执行成功率 ≥95%」。 */

/* 执行当前程序的解释验证 */
async function runExecVerify(){
  const el = document.getElementById('agExec');
  const text = (document.getElementById('agInput') || {}).value || '';
  if(!text.trim()){
    el.className = 'ag-box';
    el.innerHTML = '<span style="color:var(--warn)">请先在上方输入工艺需求</span>';
    return;
  }
  el.className = 'ag-box';
  el.innerHTML = '正在解释执行…';

  try{
    const plc = (document.getElementById('agPlc') || {}).value;
    const robot = (document.getElementById('agRobot') || {}).value;
    const r = await api('/api/agent/verify-execution', 'POST', {
      text: text, plc: plc, robot: robot, use_llm: 'auto',
    });

    if(r.error){
      el.innerHTML = '<span style="color:var(--danger)">解析失败：'
        + esc(r.error) + '</span>';
      return;
    }

    const stages = [
      ['解析', r.stage_parse], ['执行', r.stage_exec], ['断言', r.stage_assert],
    ];
    let html = '<div class="ag-layer"><div class="ag-layer-name">'
      + esc(r.action_name || '') + ' · ' + esc(r.plc_name || '')
      + '</div>';
    for(const [nm, st] of stages){
      const ok = st === 'ok';
      html += '<div class="ag-layer-mark" style="color:' + (ok ? 'var(--success)' : 'var(--danger)') + '">'
        + (ok ? '✓' : '✗') + ' ' + nm + '</div>';
    }
    html += '<div class="ag-layer-desc">执行 ' + (r.scans || 0) + ' 个扫描周期'
      + '｜期望输出 ' + ((r.expected_outputs || []).join('、') || '无')
      + '｜实际输出 ' + ((r.outputs_on || []).join('、') || '无')
      + '｜导通中间位 ' + ((r.bits_on || []).join('、') || '无')
      + '</div>';
    const regs = r.regs || {};
    if(Object.keys(regs).length){
      const items = Object.entries(regs).map(([k, v]) => k + '=' + v).join('，');
      html += '<div class="ag-layer-desc">寄存器：' + esc(items) + '</div>';
    }
    if((r.problems || []).length){
      html += '<div class="ag-deploy bad">✗ '
        + r.problems.map(esc).join('；') + '</div>';
    }else{
      html += '<div class="ag-deploy ok">✓ 解释执行通过：'
        + '输出行为符合工艺预期，可下发现场</div>';
    }
    html += '</div>';
    el.innerHTML = html;
    addLog('解释执行验证：' + (r.ok ? '通过' : '未通过'
      + '（' + (r.problems || []).join('；') + ''), !!r.ok);
  }catch(e){
    el.innerHTML = '<span style="color:var(--danger)">执行失败：'
      + esc(e.message) + '</span>';
    addLog('解释执行验证失败：' + e.message, false);
  }
}

/* 跑「6 工艺 × 3 PLC」执行成功率矩阵 —— 官方指标 8 的取证入口 */
async function runExecMatrix(){
  const box = document.getElementById('agExecMatrix');
  box.innerHTML = '<div class="cv-note" style="margin-top:8px">正在跑 18 格矩阵…</div>';
  try{
    const m = await api('/api/agent/execution-matrix');
    let html = '<div class="cv-sub" style="margin-top:12px">'
      + '执行成功率矩阵（官方指标 8：程序编译执行成功率 ≥'
      + m.metric_threshold + '%）</div>'
      + '<div class="cv-metrics"><div class="cv-metric"><span class="v '
      + (m.metric_ok ? 'ok' : 'bad') + '">' + m.success_rate + '%</span>'
      + '<span class="l">' + m.passed + '/' + m.total + ' 格通过</span></div>'
      + '<div class="cv-metric"><span class="v ' + (m.metric_ok ? 'ok' : 'bad') + '">'
      + (m.metric_ok ? '达标' : '未达标') + '</span><span class="l">官方指标</span></div></div>';

    html += '<div class="cv-tbl-wrap"><table class="cv-tbl"><thead><tr>'
      + '<th>工艺</th><th>PLC</th><th>指令</th><th>期望输出</th>'
      + '<th>实际输出</th><th>结论</th></tr></thead><tbody>';
    for(const c of m.cells){
      html += '<tr><td>' + esc(c.action_name) + '</td>'
        + '<td>' + esc(c.plc_name) + '</td>'
        + '<td class="num">' + c.instructions + '</td>'
        + '<td>' + esc((c.expected_outputs || []).join('、') || '—') + '</td>'
        + '<td>' + esc((c.outputs_on || []).join('、') || '—') + '</td>'
        + '<td><span class="tag ' + (c.ok ? 'write' : 'read') + '">'
        + (c.ok ? '通过' : '不通过') + '</span></td></tr>';
    }
    html += '</tbody></table></div>';
    box.innerHTML = html;
    addLog('执行矩阵：' + m.passed + '/' + m.total + ' = ' + m.success_rate
      + '%（官方阈值 ' + m.metric_threshold + '%）', !!m.metric_ok);
  }catch(e){
    box.innerHTML = '<div class="cv-warn">矩阵执行失败：' + esc(e.message) + '</div>';
    addLog('执行矩阵失败：' + e.message, false);
  }
}

/* ================= 模块化切换（方案 B）=================
   【为什么要这么做】
   原来 28 张卡全铺在一页（513 行），答辩 8 分钟要一直上下滚动，
   而且 6 个 canvas 还在持续重绘。

   现在首屏只放「4 个KPI + 7 个模块入口」，点模块才展开该模块的区块。
   **28 张卡一张没删**，只是按官方四大模块 + 支撑功能分组显隐。

   【为什么用 data-mod 属性而不是重排 DOM】
   app.js 里有 60+ 处 getElementById 依赖现有卡片 id，
   重排 DOM 极易丢 id 或搞错层级。只加属性 + 切 display 风险最低。

   【额外收益】
   只给当前模块的 canvas 补一次尺寸再重绘，
   隐藏的模块不画曲线 —— 最多同时 4 个画布在跑，投影仪上更流畅。 */

const UI_MOD = {
  current: null,          // 当前模块 key；null 表示在首屏

  init(){
    const list = window.UI_MODULES || [];
    if(!list.length) return;

    // 渲染模块入口
    const primary = list.filter(m => m.primary);
    const aux = list.filter(m => !m.primary);
    this._render('modGridPrimary', primary);
    this._render('modGridAux', aux);

    // 插入返回栏（放在首屏之前）
    const dash = document.getElementById('uiDash');
    if(dash && !document.getElementById('uiBackBar')){
      const bar = document.createElement('div');
      bar.className = 'ui-back';
      bar.id = 'uiBackBar';
      bar.innerHTML =
        '<button class="ui-back-btn" onclick="uiGoHome()">← 返回总览</button>'
        + '<span class="ui-back-title" id="uiBackTitle"></span>'
        + '<span class="ui-back-desc" id="uiBackDesc"></span>';
      dash.parentNode.insertBefore(bar, dash);
    }

    document.body.classList.add('ui-modular');
  },

  _render(boxId, mods){
    const box = document.getElementById(boxId);
    if(!box) return;
    box.innerHTML = mods.map(m =>
      '<button class="mod" onclick="uiOpenModule(\'' + m.key + '\')">'
      + '<div class="mod-top"><span class="mod-ico">' + m.ico + '</span>'
      + '<span class="mod-name">' + esc(m.name) + '</span></div>'
      + '<div class="mod-desc">' + esc(m.desc) + '</div>'
      + '<div class="mod-tags">'
      + m.tags.map(t => '<span class="mod-tag">' + esc(t) + '</span>').join('')
      + '</div>'
      + (m.kpi ? '<div class="mod-kpi">' + esc(m.kpi) + '</div>' : '')
      + '</button>'
    ).join('');
  },

  open(key){
    const mods = window.UI_MODULES || [];
    const mod = mods.find(m => m.key === key);
    if(!mod) return;
    this.current = key;

    document.getElementById('uiDash').style.display = 'none';
    const bar = document.getElementById('uiBackBar');
    if(bar){
      bar.classList.add('on');
      document.getElementById('uiBackTitle').textContent = mod.name;
      document.getElementById('uiBackDesc').textContent = mod.desc;
    }

    // 只显示当前模块的区块
    document.querySelectorAll('[data-mod]').forEach(el => {
      el.classList.toggle('ui-active', el.getAttribute('data-mod') === key);
    });

    // 隐藏区块里的 canvas 尺寸是 0，切回来时要重画
    this._repaint(key);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  },

  home(){
    this.current = null;
    document.getElementById('uiDash').style.display = '';
    const bar = document.getElementById('uiBackBar');
    if(bar) bar.classList.remove('on');
    document.querySelectorAll('[data-mod]').forEach(el => el.classList.remove('ui-active'));
    window.scrollTo({ top: 0, behavior: 'smooth' });
  },

  /* canvas 在 display:none 时 clientWidth 取不到（是 0），
     切回来会画成一条线甚至空白。
     所以每次进入模块后补一次全量重绘 ——
     paintAllCharts() 是现有代码里所有图表的统一入口，直接调它最稳妥。 */
  _repaint(key){
    setTimeout(() => {
      if(typeof paintAllCharts === 'function'){
        try{ paintAllCharts(); }catch(e){ addLog('图表重绘失败：' + e.message, false); }
      }
    }, 60);
  },
};

function uiOpenModule(key){ UI_MOD.open(key); }
function uiGoHome(){ UI_MOD.home(); }

document.addEventListener('DOMContentLoaded', () => UI_MOD.init());
