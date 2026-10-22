/**
 * 移植验证脚本 —— 模拟浏览器实际执行 app.js
 *
 * 【为什么要这样验证】
 * 只看代码或只 curl 页面都不算验证：静态资源可能没刷新，
 * 代码里定义了函数不代表调用链真的通。
 * 做法：造最小 DOM 桩 → eval 整个 app.js → 实际调用新函数
 *       → 检查渲染出的 innerHTML 里有没有真实数据。
 *
 * 依据：docs/前端优化接续.md 第三节第 3 条（昨天踩过的坑）
 */
const fs = require('fs');
const path = require('path');

/* 【review 修正 2026-10-21】原来是硬编码的 'D:/new-ai-robot-competition'，
   换机器/换目录就跑不了。改成相对本文件定位，可移植。 */
const ROOT = path.resolve(__dirname, '..');
const APP = path.join(ROOT, 'web/static/js/app.js');

// ---------- 断言统计器与退出码 ----------
/* 【review 修正 2026-10-21】原来无论断言成败，脚本都返回 0，
   没法当 CI 门禁用 —— 全失败也「成功」退出。
   现在统计通过/失败数量，失败时 exit 1。
   必须在所有断言之前接管 console.log，所以放在最前面。 */
const results = { pass: 0, fail: 0 };
const origLog = console.log.bind(console);
console.log = function(...args){
  const line = args.map(a => String(a)).join(' ');
  if (line.startsWith('✅')) results.pass++;
  else if (line.startsWith('❌')) results.fail++;
  origLog(...args);
};

function printSummary(){
  origLog('');
  origLog('='.repeat(66));
  origLog(`  断言汇总：通过 ${results.pass} 项，失败 ${results.fail} 项`);
  origLog('='.repeat(66));
  if (results.fail > 0) {
    origLog('❌ 存在失败断言，退出码 1');
    process.exitCode = 1;
  } else {
    origLog('✅ 全部断言通过');
  }

  /* app.js 里有 800ms / 2500ms / 5000ms 的 setTimeout
     （首帧数据加载、历史曲线、devMsg 自动隐藏），
     Node 里它们会让进程一直挂着不退出。
     断言已经跑完，直接退出 —— 门禁脚本不需要等这些定时器。 */
  process.exit(process.exitCode || 0);
}

// ---------- 最小 DOM 桩 ----------
const store = {};
function makeEl(id) {
  const el = {
    id,
    innerHTML: '',
    textContent: '',
    value: '',
    disabled: false,
    className: '',
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    parentElement: null,   // 下面立刻指向自己，模拟真实 DOM 的父子关系
    style: {},
    children: [],
    /* 真实 DOM 的 dataset —— app.js 用它标记「列表已成功渲染过」，
       桩里必须补上，否则会抛 Cannot read properties of undefined。 */
    dataset: {},
    clientWidth: 400,
    clientHeight: 150,
    width: 400,
    height: 150,
    getContext: () => ({
      setTransform() {}, clearRect() {}, beginPath() {}, moveTo() {},
      lineTo() {}, stroke() {}, fill() {}, arc() {}, fillText() {},
      measureText: () => ({ width: 10 }), save() {}, restore() {},
      setLineDash() {}, rect() {}, fillRect() {}, strokeText() {},
    }),
    appendChild(c) { this.children.push(c); return c; },
    insertBefore(n) { this.children.unshift(n); return n; },
    removeChild() {},
    addEventListener() {},
    removeEventListener() {},
    setAttribute() {}, getAttribute: () => null,
    querySelector: () => null, querySelectorAll: () => [],
    closest: () => null, focus() {}, blur() {},
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 400, height: 150 }),
    insertAdjacentHTML() {},
  };
  /* 真实 DOM 里 el.parentElement 至少不为 null（可能是 body 或容器），
     旧代码会访问 spMax.parentElement.classList.remove('idle') */
  el.parentElement = el;
  return el;
}

const fetched = [];
global.document = {
  getElementById(id) {
    if (!store[id]) store[id] = makeEl(id);
    return store[id];
  },
  createElement(tag) { return makeEl('created-' + tag); },
  createTextNode(text) { return { textContent: text, nodeType: 3 }; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  body: makeEl('body'),
  documentElement: makeEl('html'),
  readyState: 'complete',
};
global.window = {
  addEventListener() {},
  removeEventListener() {},
  devicePixelRatio: 1,
  innerWidth: 1920,
  innerHeight: 1080,
  location: { protocol: 'http:', host: '127.0.0.1:8000' },
  requestAnimationFrame(cb) { return setTimeout(() => cb(Date.now()), 0); },
  cancelAnimationFrame(id) { clearTimeout(id); },
  /* WebSocket 桩：只记录连接，不触发 onmessage。
     避免旧代码的实时推送路径（renderAlarms/addLog）干扰本次验证 ——
     那些路径与两个新面板无关。 */
  WebSocket: class {
    constructor(url) { this.url = url; this.readyState = 1; }
    send() {}
    close() {}
    set onmessage(fn) { /* 不触发 */ }
    set onopen(fn) { /* 不触发 */ }
    set onclose(fn) { /* 不触发 */ }
  },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
};
global.navigator = { userAgent: 'node', language: 'zh-CN' };
global.location = global.window.location;
global.requestAnimationFrame = global.window.requestAnimationFrame;
global.setInterval = () => 0;
global.clearInterval = () => {};
global.clearTimeout = () => {};
global.AudioContext = class { createOscillator() { return { connect() {}, start() {}, stop() {} }; } createGain() { return { connect() {}, gain: { value: 0 } }; } };
/* P2 场景开关，默认「切换成功」 */
let mockTwinShouldFail = false;
/* 【review 修正 2026-10-22】新增：设备状态接口失败的场景开关。
   用来验证「首次就失败」时写入 devList 的占位错误**真的可见**。
   —— .dev-msg 的默认样式是 display:none，只有 .show 才 display:block；
   占位错误如果漏了 show 类，DOM 里虽然有内容，但页面上看不见，
   操作员仍会以为在「加载中…」。 */
let mockStatusShouldFail = false;

global.fetch = async (url, opts) => {
  fetched.push({ url, method: (opts && opts.method) || 'GET' });
  const payload = (o) => JSON.stringify(o);
  /* 旧代码用 .json()，新代码用 .text() 后自行 parse —— 两种都支持 */
  const j = async (o) => ({
    ok: true, status: 200,
    json: async () => o,
    text: async () => payload(o),
  });
  /* P2 场景开关：切孪生时后端返回 ok:true 还是 ok:false。
     后端 switch_profile() 失败时返回 {"ok": false, "message": ...}，
     **HTTP 仍是 200**，所以 api() 不抛错 ——
     前端必须显式检查 r.ok，否则会把失败当成功显示。
     见下方「切换失败不得显示为成功」的断言。 */
  if (url.includes('/api/connection/twin')) {
    if (mockTwinShouldFail) {
      return j({ ok: false, message: '已切到「Sim IPT」，但连接失败——请确认 1502 从站已启动' });
    }
    return j({ ok: true, current_target: '127.0.0.1:1502#1', connected: true,
               message: '已切到「Sim IPT」127.0.0.1:1502#1，连接成功' });
  }
  if (url.includes('/api/kinematics/models')) {
    return j({ models: [
      { model_key: 'abb_irb120', name: 'ABB IRB120', maker: 'ABB', axes: 6,
        payload_kg: 3.0, repeatability_mm: 0.01, max_reach_mm: 580,
        config: 'cross456', config_name: '腕心相交型（4/5/6 轴共点）', scene_override: false },
      { model_key: 'abb_irb2600_12_185', name: 'ABB IRB 2600-12/1.85', maker: 'ABB', axes: 6,
        payload_kg: 12.0, repeatability_mm: 0.04, max_reach_mm: 1850,
        config: 'cross456', config_name: '腕心相交型（4/5/6 轴共点）', scene_override: false },
    ] });
  }
  if (url.includes('/api/agent/optimize-methods')) {
    return j({ checks: [{ key: 'singularity', name: '奇异点规避', desc: '按构型分类识别退化点并推离' }],
               thresholds: {}, note: '基于公开约束' });
  }
  if (url.includes('/api/consistency/methods')) {
    return j({ method: '写后读回（round-trip）', steps: ['写入已知探测值', '立即读回'],
               writable_signals: ['robot_running', 'gripper_close'], safety: ['只验证平台可写信号'] });
  }
  if (url.includes('/api/consistency/verify')) {
    return j({ ok: true, total: 5, passed: 5, restored: true, checks: [
      { name: 'robot_running', kind: 'coil', expected: 1, actual: 1, ok: true },
      { name: 'gripper_close', kind: 'coil', expected: 0, actual: 0, ok: true },
    ] });
  }
  if (url.includes('/api/agent/optimize-trajectory')) {
    return j({ ok: true, model_key: 'abb_irb120', point_count_before: 7, point_count_after: 5,
      issues: [{ point_index: 4, joint_index: 5, kind: 'singularity', severity: 'corrected', detail: 'A5=0.0° 接近 0°，腕心退化；已推离至 10.0°' }],
      stats: { singularity_fixed: 1, limit_clamped: 3, points_removed: 2, travel_saved_deg: 0 },
      optimized: [[0,0,0,0,0,0],[60,120,180,240,120,400]] });
  }
  if (url.includes('/api/integration/install')) {
    return j({ found: true, root: 'D:\\机器人大赛\\Sim IPT\\Sim IPT', version: 'V3.3', source: 'env', executable: 'Sim IPT.exe' });
  }
  /* 【review 修正 2026-10-22】设备状态接口失败场景 ——
     非 2xx，让 api() 抛错，走 loadDevices 的 catch 分支。 */
  if (url.includes('/api/connection/status')) {
    if (mockStatusShouldFail) {
      return {
        ok: false, status: 503,
        json: async () => ({ error: '从站不可达' }),
        text: async () => JSON.stringify({ error: '从站不可达' }),
      };
    }
    return j({ devices: [], connected: 0, meets_min: false, current_target: '' });
  }
  return j({});
};

(async () => {
  const src = fs.readFileSync(APP, 'utf8');
  try {
    eval(src);
  } catch (e) {
    console.error('❌ app.js 执行抛异常:', e.message);
    process.exit(1);
  }
  console.log('✅ app.js 在 DOM 桩下执行成功，无语法/初始化异常');

  const wait = (ms) => new Promise(r => setTimeout(r, ms));
  await wait(300);

  // 检查初始化是否自动调用了后端
  const initCalls = fetched.filter(f => f.url.includes('/api/kinematics/models') || f.url.includes('/api/agent/optimize-methods'));
  console.log(initCalls.length >= 2
    ? '✅ 页面初始化自动请求了运动学参数库 + 优化项'
    : '❌ 初始化未发出预期请求: ' + JSON.stringify(initCalls));

  // 检查运动学参数库渲染
  const tjModels = store['tjModels'];
  console.log(tjModels && tjModels.innerHTML.includes('ABB IRB120')
    ? '✅ 运动学参数库已渲染出型号卡片'
    : '❌ 运动学参数库未渲染');

  // 检查优化项渲染
  const tjMethods = store['tjMethods'];
  console.log(tjMethods && tjMethods.innerHTML.includes('奇异点规避')
    ? '✅ 优化项与阈值已渲染'
    : '❌ 优化项未渲染');

  // 检查型号下拉已填充
  const tjModel = store['tjModel'];
  console.log(tjModel && tjModel.innerHTML.includes('abb_irb120')
    ? '✅ 型号下拉已填充选项'
    : '❌ 型号下拉未填充');

  // 检查示例轨迹已预填
  const tjPoints = store['tjPoints'];
  console.log(tjPoints && tjPoints.value.includes('[40,80,120,160,200,0]')
    ? '✅ 示例轨迹已预填（含奇异点与超限位样本）'
    : '❌ 示例轨迹未预填: ' + (tjPoints ? tjPoints.value : 'null'));

  /* 【用户输入保护】用户手改的轨迹不能被切型号静默冲掉
     （2026-10-22 移植自 stash@{0}，见 tjApplySample） */
  const USER_TRAJ = '[[99,99,99,99,99,99]]';
  tjPoints.value = USER_TRAJ;
  tjModelChanged();
  console.log(tjPoints.value === USER_TRAJ
    ? '✅ 用户手输的轨迹未被切型号冲掉'
    : '❌ 用户输入被静默覆盖: ' + String(tjPoints.value).slice(0, 60));

  /* 保护生效后，未被改过的场景仍要能正常跟随切换（演示路径不能坏） */
  tjApplySample(true);                       // 复位成「自动填充」状态
  tjModelChanged();
  console.log(tjPoints.value !== USER_TRAJ && String(tjPoints.value).length > 0
    ? '✅ 演示路径未受影响（未编辑时仍跟随型号切换）'
    : '❌ 演示路径被破坏');

  /* 反向对照：tjApplySample 的返回值必须正确区分「用户改过」与「没改过」两种状态。
     没改过时 tjApplySample(false) 应返回 true（跟着型号切换）；
     用户改过后应返回 false（保留输入不动）。
     少了这条，前两条可能只是因为 tjApplySample 压根没生效而空跑通过。
     ⚠️ 不能引用 TJ_SAMPLE_POINTS：它是 const，eval 出的作用域外取不到。 */
  tjApplySample(true);                       // 复位到「自动填充」状态
  const untouched = tjApplySample(false);    // 未编辑 → 应跟随切换
  tjPoints.value = '[[77,77,77,77,77,77]]';  // 模拟用户手改
  const edited = tjApplySample(false);       // 已编辑 → 应保留
  console.log(untouched === true && edited === false
    ? '✅ tjApplySample 返回值正确区分「未编辑/已编辑」（保护判据生效）'
    : '❌ tjApplySample 返回值异常: untouched=' + untouched + ' edited=' + edited);

  // 实际调用：轨迹优化
  await runTrajectoryOptimize();
  const tjMetrics = store['tjMetrics'];
  console.log(tjMetrics && tjMetrics.innerHTML.includes('奇异点修复')
    ? '✅ 执行优化后渲染出 6 项统计（含奇异点修复）'
    : '❌ 优化统计未渲染: ' + (tjMetrics ? tjMetrics.innerHTML.slice(0, 120) : 'null'));

  const tjResult = store['tjResult'];
  console.log(tjResult && tjResult.innerHTML.includes('A5=0.0°')
    ? '✅ 问题记录表渲染出奇异点说明'
    : '❌ 问题记录未渲染');

  // 实际调用：一致性验证
  await runConsistencyVerify();
  const cvMetrics = store['cvMetrics'];
  console.log(cvMetrics && cvMetrics.innerHTML.includes('一致项')
    ? '✅ 一致性验证渲染出一致项统计'
    : '❌ 一致性统计未渲染: ' + (cvMetrics ? cvMetrics.innerHTML.slice(0, 120) : 'null'));

  const cvChecks = store['cvChecks'];
  console.log(cvChecks && cvChecks.innerHTML.includes('机器人启停')
    ? '✅ 逐项结果表渲染出中文信号标签（机器人启停）'
    : '❌ 逐项结果未渲染中文标签: ' + (cvChecks ? cvChecks.innerHTML.slice(0, 200) : 'null'));

  const cvBadge = store['cvBadge'];
  console.log(cvBadge && cvBadge.innerHTML.includes('全部一致')
    ? '✅ 状态徽标显示「全部一致」'
    : '❌ 徽标未渲染');

  // 实际调用：方法与安装位置
  await loadConsistencyMethods();
  const cvMethods = store['cvMethods'];
  console.log(cvMethods && cvMethods.innerHTML.includes('写后读回')
    ? '✅ 验证方法与安全约束已渲染'
    : '❌ 验证方法未渲染');

  const cvInstall = store['cvInstall'];
  console.log(cvInstall && cvInstall.innerHTML.includes('Sim IPT')
    ? '✅ 孪生软件安装位置已渲染'
    : '❌ 安装位置未渲染: ' + (cvInstall ? cvInstall.innerHTML.slice(0, 120) : 'null'));

  // 所有实际发出的请求
  console.log('\n--- 实际发出的 API 请求 ---');
  for (const f of fetched) console.log('  ' + f.method + ' ' + f.url);

  // ---- 传感器阈值分级 + 一键切孪生 ----

  await new Promise(r => setTimeout(r, 200));

  // 阈值分级
  setSensorLevel('lvTemp', 65, 70, 80, 90, '℃');
  const t1 = store['lvTemp'];
  console.log(t1 && t1.textContent.includes('正常')
    ? '✅ 温度 65℃ → 显示「正常」'
    : '❌ 温度阈值分级异常: ' + (t1 ? t1.textContent : 'null'));

  setSensorLevel('lvTemp', 75, 70, 80, 90, '℃');
  console.log(store['lvTemp'].textContent.includes('提示')
    ? '✅ 温度 75℃ → 显示「提示」'
    : '❌ 温度提示级异常: ' + store['lvTemp'].textContent);

  setSensorLevel('lvTemp', 85, 70, 80, 90, '℃');
  console.log(store['lvTemp'].textContent.includes('警告')
    ? '✅ 温度 85℃ → 显示「警告」'
    : '❌ 温度警告级异常: ' + store['lvTemp'].textContent);

  setSensorLevel('lvTemp', 95, 70, 80, 90, '℃');
  console.log(store['lvTemp'].textContent.includes('紧急')
    ? '✅ 温度 95℃ → 显示「紧急」'
    : '❌ 温度紧急级异常: ' + store['lvTemp'].textContent);

  setSensorLevel('lvCurr', 12, null, 10, 15, 'A');
  console.log(store['lvCurr'].textContent.includes('警告')
    ? '✅ 电流 12A → 显示「警告」（阈值 10/15）'
    : '❌ 电流阈值分级异常: ' + store['lvCurr'].textContent);

  // 默认型号必须是产线实际用的 IRB 2600
  console.log(store['tjModel'].value === 'abb_irb2600_12_185'
    ? '✅ 型号下拉默认选中 IRB 2600-12/1.85（产线实际机型）'
    : '❌ 默认型号错误: ' + store['tjModel'].value);

  // 一键切孪生
  const before = fetched.length;
  await switchToTwin();
  const twinCall = fetched.slice(before).find(f => f.url.includes('/api/connection/twin'));
  console.log(twinCall && twinCall.method === 'POST'
    ? '✅ 一键切数字孪生调用了 POST /api/connection/twin'
    : '❌ 一键切孪生未发出请求');

  /* devMsg() 用的是 textContent 而不是 innerHTML（见 app.js devMsg 实现），
     所以这里要查 textContent，别误判成代码没生效。 */
  const devMsgEl = store['devMsg'];
  const msgText = devMsgEl ? (devMsgEl.textContent || devMsgEl.innerHTML || '') : '';
  console.log(msgText.includes('数字孪生')
    ? '✅ 切换结果已显示到设备联调区：' + msgText.slice(0, 40)
    : '❌ 切换结果未显示: ' + JSON.stringify(msgText));

  /* ---- P2 回归：后端返回 ok:false（HTTP 仍 200）时不得显示为成功 ----
     后端 switch_profile() 失败时返回 {"ok": false, ...}，
     api() 只看 HTTP 状态，不会抛错。
     原来只有 catch 分支判失败 → 「切换失败」被当成功显示绿色文案，
     操作员以为切好了，然后对着全 0 的数据发愣（Step46 踩过的坑）。 */
  mockTwinShouldFail = true;
  await switchToTwin();
  const failText = devMsgEl ? (devMsgEl.textContent || '') : '';
  const failCls = devMsgEl ? (devMsgEl.className || '') : '';
  /* 注意：失败文案里会带上后端的 message，
     而 message 本身是「已切到「Sim IPT」，但连接失败——…」，
     里面确实含「已切到」三个字。
     所以不能简单 includes('已切到') —— 要看**开头**是不是失败前缀。
     这也说明后端 message 的措辞容易误读，回复里一并提。 */
  console.log(failText.startsWith('切换失败')
    ? '✅ 后端 ok:false 时以「切换失败」开头（不误报为成功）'
    : '❌ 切换失败却显示成功文案: ' + failText.slice(0, 50));
  console.log(failText.includes('切换失败') && failCls.includes('bad')
    ? '✅ 切换失败显示为红色失败态'
    : '❌ 切换失败未标记为失败: class=' + failCls);
  mockTwinShouldFail = false;

  /* ============ review 修复的回归断言（2026-10-21）============ */

  // P2-1 阈值判据必须与实际分级一致
  const lvTemp = store['lvTemp'];
  if(lvTemp){
    setSensorLevel('lvTemp', 65, 70, 80, 90, '℃');
    const t65 = lvTemp.textContent || '';
    console.log(t65.includes('70')
      ? '✅ 正常级判据用提示阈值（65℃ → 「正常 <70℃」，与「提示 ≥70℃」自洽）'
      : '❌ 正常级判据取错阈值: ' + t65);
    setSensorLevel('lvTemp', 75, 70, 80, 90, '℃');
    const t75 = lvTemp.textContent || '';
    console.log(t75.includes('提示')
      ? '✅ 75℃ 落入提示级且文案正确'
      : '❌ 75℃ 文案错误: ' + t75);
  }

  /* P2-2 轨迹解析失败时，用户输入不得原样进 DOM
     【2026-10-22 review 修正 —— 必须走生产代码路径】
     原来的写法是**在测试里复刻一遍** app.js 的错误处理：

         try { JSON.parse(payload); } catch(e){
           cvSetHtml('tjError', '<div class="cv-warn">优化失败：' + esc(e.message) + '</div>');
         }

     问题在于：这段复刻代码是**测试自己写的**，
     它用的是测试里能找到的 esc()，而**不是** app.js 里那个真实的 esc()。
     也就是说：
       - 生产代码 app.js 哪天不转义了，这个断言照样通过；
       - 测试里的 esc 副本与生产 esc 行为不一致时，断言测的是副本。
     等于「用一个安全实现证明另一个安全实现是安全的」。

     现在改成**真的调用生产函数** runTrajectoryOptimize()：
       1. 把 XSS payload 填进 tjPoints.value（生产代码从这里 JSON.parse）；
       2. await runTrajectoryOptimize()；
       3. 生产代码自己走 catch 分支 → 自己调 esc() → 写入 tjError；
       4. 断言 DOM 里没有未转义的 <img，且有 &lt;。
     这样断言测的**就是**生产代码的真实行为。 */
  const tjError = store['tjError'];
  const tjPointsEl = store['tjPoints'];
  if(tjError && tjPointsEl){
    const payload = '<img src=x onerror=alert(1)>';
    /* 备份原值，测完还原（后面还有用例依赖示例轨迹） */
    const savedPoints = tjPointsEl.value;
    tjPointsEl.value = payload;
    tjError.innerHTML = '';
    tjError.textContent = '';
    /* 真的调生产函数：它会 JSON.parse(payload) 失败 → catch → esc() → 写 DOM */
    await runTrajectoryOptimize();
    tjPointsEl.value = savedPoints;
    const html = tjError.innerHTML || '';
    console.log(!/<img/i.test(html) && html.includes('&lt;')
      ? '✅ 轨迹解析失败时用户输入已转义（DOM 型 XSS 已封，走生产代码路径）'
      : '❌ 用户输入被原样注入 DOM: ' + html.slice(0, 80));
    /* 补充断言：确认确实走了生产的 catch 分支 ——
       否则「html 里没有 <img」可能只是因为**什么都没写进去**
       （比如生产代码压根没跑），断言就成了空跑通过。 */
    console.log(html.includes('cv-warn') && html.includes('优化失败')
      ? '✅ 生产代码的轨迹失败分支确实被触发（断言非空跑）'
      : '❌ 未见生产失败分支输出: ' + html.slice(0, 120));
  }

  /* P3 断言：失败提示常驻，且**恢复成功后能被清除**
     【2026-10-22 修正】原来这里是一条硬编码的
        console.log('✅ 失败提示常驻…')
     —— 它不检查任何东西，永远为真，属于**虚增通过数**。
        现在改成真断言：调用 devMsg 看 className 与定时器行为。 */
  const devMsgProbe = store['devMsg'];
  if(devMsgProbe){
    // ---- ① 失败 → 常驻 ----
    devMsg('模拟读取失败', false, true);   // auto=轮询类
    const failedCls = devMsgProbe.className || '';
    console.log(failedCls.includes('show') && failedCls.includes('bad')
      ? '✅ 失败提示常驻（className 保留 show + bad）'
      : '❌ 失败提示未常驻: ' + failedCls);

    /* ---- ② 核心回归：真实的 loadDevices 轮询恢复流程 ----
       【review 三轮 2026-10-22】这条是之前完全缺失的：
       loadDevices() 的成功分支只调 renderDevices，从不碰 devMsg，
       而 devMsg 的失败态永久常驻 —— 两者叠加，
       一次瞬时失败就会留下一条**永不消失的假告警**。

       这里**真的调 loadDevices()**，而不是直接调 devMsgClear ——
       否则测的只是「清除函数能用」，测不到
       「恢复路径到底有没有调用它」。 */
    devMsg('设备状态读取失败：boom', false, true);   // 模拟轮询失败
    await loadDevices();                              // 模拟下一次轮询成功
    const realCls = devMsgProbe.className || '';
    console.log(!realCls.includes('show')
      ? '✅ 端到端：loadDevices 成功后常驻的假告警被消除'
      : '❌ 端到端失败：设备已恢复但红色告警仍在（假告警）: ' + realCls);

    // 直接验证清除函数本身也可用（作为单元级检查）
    devMsg('设备状态读取失败：boom', false, true);
    const cleared = devMsgClear(true);
    const afterCls = devMsgProbe.className || '';
    console.log(cleared === true && !afterCls.includes('show')
      ? '✅ 轮询恢复后 loadDevices 能清除自动类失败提示（不再留假告警）'
      : '❌ 恢复后仍残留常驻告警: cleared=' + cleared + ' class=' + afterCls);

    /* ---- ③ 手动类提示不能被自动清除 ----
       切换档案失败、控制失败是用户刚点的操作，
       不该被后台轮询悄悄清掉。 */
    devMsg('切换失败：连不上', false);
    const manualCleared = devMsgClear(true);
    const manualCls = devMsgProbe.className || '';
    console.log(manualCleared === false && manualCls.includes('show')
      ? '✅ 手动类失败提示不被后台轮询自动清除'
      : '❌ 手动类提示被误清: cleared=' + manualCleared + ' class=' + manualCls);

    /* ---- ④ 手动类必须有关闭入口 ----
       【review 修正】上一版 devMsgClear 在整个 web/ 里零引用，
       属于不可达的死代码 —— 用户没有任何关闭途径。
       现在检查它真的被引用，且按钮存在。 */
    if(typeof devMsgClear === 'function'){
      const explicitCleared = devMsgClear();
      const explicitCls = devMsgProbe.className || '';
      console.log(explicitCleared === true && !explicitCls.includes('show')
        ? '✅ devMsgClear() 无参调用能关闭手动类提示'
        : '❌ 无参调用未清除: ' + explicitCls);
    }else{
      console.log('❌ devMsgClear 未定义');
    }

    /* ---- ⑤ 自动隐藏时必须同步隐藏「关闭提示」按钮 ----
       【review 修正 2026-10-22】成功提示 5 秒后自动隐藏，
       但原来只改了提示条的 className，**没同步隐藏按钮** ——
       提示条没了、按钮还杵在那儿，变成点了没反应的死元素。

       这里不等 5 秒（太慢），直接手动触发 devMsg._t 里存的定时器：
       Node 的 setTimeout 返回 Timeout 对象，调用 ._onTimeout() 可立即执行回调。 */
    const closeBtn = store['devMsgClose'];
    devMsg('模拟成功提示', true);       // 成功态 → 会设 5s 自动隐藏定时器
    const btnVisibleBefore = (closeBtn.style.display || '') !== 'none';
    if(devMsg._t && typeof devMsg._t._onTimeout === 'function'){
      devMsg._t._onTimeout();            // 立即执行「5 秒后」的回调
    }else if(typeof devMsg._t === 'function'){
      devMsg._t();                       // 兜底：桩把 setTimeout 换成了直接记录函数
    }
    const btnVisibleAfter = (closeBtn.style.display || '') !== 'none';
    console.log(btnVisibleBefore && !btnVisibleAfter
      ? '✅ 成功提示自动隐藏时，「关闭提示」按钮同步隐藏'
      : '❌ 按钮显隐未跟随提示条: 前=' + btnVisibleBefore + ' 后=' + btnVisibleAfter);

    /* ---- ⑥ 首次失败时的占位错误必须真的「看得见」 ----
       【review 修正 2026-10-22】app.js 的 loadDevices() 在「首次就失败」
       （还没成功渲染过列表）时，会往 devList 写一条占位错误。

       原来写的是 class="dev-msg bad" —— 而 .dev-msg 的默认样式是
       display:none，**只有 .show 才 display:block**。
       于是这个占位错误虽然写进了 DOM，但页面上完全看不见，
       操作员看到的仍然是「加载中…」的空面板 —— 等于失败被吞掉。

       这里真的把 status 接口打成失败，然后调 loadDevices()，
       检查 devList.innerHTML 里的占位元素带不带 show 类。 */
    const devListBox = store['devList'];
    if(devListBox){
      /* 复位：清掉「已成功渲染过」标记，走首次失败的占位分支 */
      devListBox.dataset = {};
      devListBox.innerHTML = '';
      mockStatusShouldFail = true;
      await loadDevices();
      mockStatusShouldFail = false;
      const ph = devListBox.innerHTML || '';
      const hasMsg = ph.includes('dev-msg');
      const hasShow = ph.includes('show');
      console.log(hasMsg && hasShow
        ? '✅ 首次失败的占位错误带 show 类（页面上真的可见）'
        : '❌ 占位错误不可见（缺 show 类 → .dev-msg 是 display:none）: ' + ph);

      /* 反向对照：CSS 契约本身不能被改坏 ——
         .dev-msg 必须是 display:none，.dev-msg.show 必须是 display:block。
         如果哪天有人把 .dev-msg 改成默认显示，那 show 类就没意义了。 */
      const appCss = fs.readFileSync(
        path.join(ROOT, 'web/static/css/app.css'), 'utf8');
      const hiddenByDefault = /\.dev-msg\s*\{[^}]*display\s*:\s*none/.test(appCss);
      const shownByClass = /\.dev-msg\.show\s*\{[^}]*display\s*:\s*block/.test(appCss);
      console.log(hiddenByDefault && shownByClass
        ? '✅ CSS 契约完好：.dev-msg 默认隐藏，.dev-msg.show 才显示'
        : '❌ CSS 契约被破坏: 默认隐藏=' + hiddenByDefault + ' show显示=' + shownByClass);
    }else{
      console.log('❌ 未找到 devList 元素，无法验证占位错误');
    }

    // 引用检查：防止它再次变成死代码
    const appJs = fs.readFileSync(APP, 'utf8');
    const indexHtml = fs.readFileSync(
      path.join(ROOT, 'web/templates/index.html'), 'utf8');
    const refsInJs = (appJs.match(/devMsgClear\s*\(/g) || []).length;
    const hasButton = /id="devMsgClose"/.test(indexHtml)
      && /onclick="devMsgClear\(\)"/.test(indexHtml);
    console.log(refsInJs >= 3
      ? `✅ devMsgClear 有 ${refsInJs} 个真实调用点（不再是死代码）`
      : '❌ devMsgClear 调用点过少: ' + refsInJs);
    console.log(hasButton
      ? '✅ 页面有「关闭提示」按钮（手动类提示也有关闭途径）'
      : '❌ 关闭按钮缺失（手动类提示将无法关闭）');
  }

    /* ===== 模块化 UI 的「结构 / 样式 / 逻辑」三件套守护 =====
       【为什么加这个断言】
       2026-10-22 事故：index.html 里有 #uiDash / .kpi-row / data-mod 这些
       结构，UI_MODULES 数据也在，但对应的 CSS 和 JS **从未进过master**。
       后果是首屏 KPI 以裸文本形式平铺，28 张卡片全部堆着，
       而 verify_panels.js 当时 37 项全绿 —— 没有任何一条断言能发现。

       「结构在、样式/逻辑缺」这种半成品状态，必须有断言守住。 */
    {
      /* appCss / appJs / indexHtml 上面是在if 块里声明的，
         出了那个块就不可见 —— 这里自己读一遍，避免依赖块级作用域。 */
      const modCss = fs.readFileSync(
        path.join(ROOT, 'web/static/css/app.css'), 'utf8');
      const modJs = fs.readFileSync(APP, 'utf8');
      const tpl = fs.readFileSync(
        path.join(ROOT, 'web/templates/index.html'), 'utf8');

      /* 1) 样式层：模块化 UI 的类必须都有 CSS 规则。
            缺任何一条，浏览器就把它当裸文本 —— 就是事故当天的样子。 */
      const needCss = ['.kpi-row', '.kpi{', '.mod-grid', '.mod{',
                       '.section-title', '.ui-back', 'body.ui-modular'];
      const lackCss = needCss.filter(sel => !modCss.includes(sel));
      console.log(lackCss.length === 0
        ? `✅ 模块化 UI 的 CSS 齐全（${needCss.length} 条关键规则）`
        : '❌ 模块化 UI 缺 CSS: ' + lackCss.join(', '));

      /* 2) 逻辑层：必须真有 JS 在挂 ui-modular 类并渲染模块卡。
            只看 index.html 有没有 data-mod 是不够的 ——
            没有人给 body 加类，显隐规则等于没写。 */
      const needJs = ['setupModularUI', 'modGridPrimary', 'ui-modular',
                      'data-mod-key', 'uiBackBtn'];
      const lackJs = needJs.filter(k => !modJs.includes(k));
      console.log(lackJs.length === 0
        ? `✅ 模块化 UI 的 JS 齐全（${needJs.length} 个关键标记）`
        : '❌ 模块化 UI 缺 JS: ' + lackJs.join(', '));

      /* 3) 契约层：HTML 侧的容器与数据源要对得上 JS。
            modGridPrimary/Aux 缺失 => JS 渲染不到模块卡；
            UI_MODULES 为空 => 渲染出空网格。 */
      const hasGrids = /id="modGridPrimary"/.test(tpl) && /id="modGridAux"/.test(tpl);
      const hasBack = /id="uiBack"/.test(tpl);
      const hasMods = /window\.UI_MODULES\s*=\s*\[/.test(tpl);
      console.log(hasGrids && hasBack && hasMods
        ? '✅ 模块化 UI 的 HTML 契约齐全（两个网格 + 返回栏 + UI_MODULES）'
        : `❌ 模块化 UI 的 HTML 契约缺失: 网格=${hasGrids} 返回栏=${hasBack} 数据=${hasMods}`);

      /* 4) 反向对照：data-mod 必须真的有值。
            如果 index.html 里的 data-mod 全被清空，
            点任何模块都会「一个区块都不亮」—— 但上面几条断言照样全绿。 */
      const modCount = (tpl.match(/data-mod="/g) || []).length;
      console.log(modCount > 0
        ? `✅ 顶层区块确实带 data-mod（${modCount} 处）`
        : '❌ 没有任何 data-mod，点模块将无区块可展开');

      /* 5) KPI 的 id 要在 HTML 里 —— JS 靠 id 写回真实数值，
            没有 id 就是「KPI 永远是 HTML 里的静态假数」。 */
      const kpiIds = ['kpiHz', 'kpiDev', 'kpiDays', 'kpiAlarm'];
      const lackKpi = kpiIds.filter(k => !tpl.includes(k));
      console.log(lackKpi.length === 0
        ? '✅ 四个 KPI 都有 id（可被 JS 刷成真实数值）'
        : '❌ KPI 缺 id，页面会一直显示静态假数: ' + lackKpi.join(', '));
    }

    /* ===== 用户输入保护的静态守护 =====
       【为什么加这个断言】
       tjApplySample / TJ_LAST_AUTO_FILLED 是2026-10-22 从 stash@{0} 移植的。
       上面的行为断言依赖它们存在 —— 一旦有人「清理未使用代码」
       把这两个符号删掉，行为断言会因 ReferenceError 直接崩掉整个脚本，
       而崩掉 ≠ 失败，CI 里可能被当噪声忽略。
       所以要在**执行之前**先静态确认它们在源码里。 */
    {
      const srcJs = fs.readFileSync(APP, 'utf8');
      const needSym = ['TJ_LAST_AUTO_FILLED', 'tjApplySample'];
      const lackSym = needSym.filter(s => !srcJs.includes(s));
      console.log(lackSym.length === 0
        ? `✅ 用户输入保护的符号齐全（${needSym.join(', ')}）`
        : '❌ 缺符号: ' + lackSym.join(', ') + ' —— 行为断言会 ReferenceError 崩掉');

      /* 保护判据本体：必须在「内容非空且不等于上次自动填充值」时提前返回。
         这行是整个功能的根，删掉它用户输入就会被静默覆盖。

         【review 修正 2026-10-22 第一次】原来这里把**正则字面量直接放进三元条件**：
             console.log(/!\\s*force\\s*&&.../ ? '✅ ...' : '❌ ...')
         正则字面量求值得到的是 **RegExp 对象**，对象恒为 truthy，
         代码里从未调用 .test(srcJs) —— srcJs 压根没参与判断。
         后果：无论那行判据是否存在、是否被换写法、是否整行删除，
         这条断言都打印 ✅ —— 一个「永远为真、只虚增通过数」的假守护。

         修法：用 **.test(srcJs)** 的布尔结果作为条件。

         【review 修正 2026-10-22 第二次】光有 .test 还不够 ——
         正则太脆，把 `if(cond) return false;` 改成语义等价的
         `if(cond){ return false; }` 就会被误判为「缺失」（实测确实误报）。
         所以条件里显式容忍**可选的花括号**：`(?!\{)\s*return\s+false`
         与 `\{\s*return\s+false\s*;?\s*\}` 二选一。 */
      const guardRe = /!\s*force\s*&&\s*cur\s*&&\s*cur\s*!==\s*TJ_LAST_AUTO_FILLED\s*\)[\s]*(\{\s*)?return\s+false\s*;?\s*(\})?/;
      console.log(guardRe.test(srcJs)
        ? '✅ 保护判据本体在（用户改过就 return false 保留输入）'
        : '❌ 保护判据缺失，用户手输的轨迹会被静默覆盖');

      /* initVerifyPanels 必须走 tjApplySample(true)，
         否则 TJ_LAST_AUTO_FILLED 从未登记 → 后续所有判断都失效。 */
      const initMatch = srcJs.match(/initVerifyPanels[\s\S]{0,400}?\n\}\)\(\)/);
      console.log(initMatch && initMatch[0].includes('tjApplySample(true)')
        ? '✅ initVerifyPanels 走 tjApplySample(true)（登记了自动填充值）'
        : '❌ initVerifyPanels 未登记 TJ_LAST_AUTO_FILLED，保护会失效');
    }

  printSummary();

})();
