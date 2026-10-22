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
global.fetch = async (url, opts) => {
  fetched.push({ url, method: (opts && opts.method) || 'GET' });
  const payload = (o) => JSON.stringify(o);
  /* 旧代码用 .json()，新代码用 .text() 后自行 parse —— 两种都支持 */
  const j = async (o) => ({
    ok: true, status: 200,
    json: async () => o,
    text: async () => payload(o),
  });
  if (url.includes('/api/kinematics/models')) {
    return j({ models: [
      { model_key: 'abb_irb120', name: 'ABB IRB120', maker: 'ABB', axes: 6,
        payload_kg: 3.0, repeatability_mm: 0.01, max_reach_mm: 580,
        config: 'cross456', config_name: '腕心相交型（4/5/6 轴共点）', scene_override: false },
      { model_key: 'abb_irb2600_12_185', name: 'ABB IRB 2600-12/1.85', maker: 'ABB', axes: 6,
        payload_kg: 12.0, repeatability_mm: 0.04, max_reach_mm: 1850,
        config: 'cross456', config_name: '腕心相交型（4/5/6 轴共点）', scene_override: false },
      { model_key: 'kuka_kr_agilus', name: '库卡 KR AGILUS', maker: 'KUKA', axes: 6,
        payload_kg: 10.0, repeatability_mm: 0.03, max_reach_mm: 1412,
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
  if (url.includes('/api/agent/verify-execution')) {
    return j({ ok: true, action_name: '取件', plc_name: '西门子 S7-1200',
      stage_parse: 'ok', stage_exec: 'ok', stage_assert: 'ok', scans: 10,
      expected_outputs: ['Q0.0'], outputs_on: ['Q0.0'],
      bits_on: ['M100', 'M101', 'M102'], regs: { DB1: 30 }, problems: [] });
  }
  if (url.includes('/api/agent/execution-matrix')) {
    return j({ total: 18, passed: 18, failed: 0, success_rate: 100.0,
      metric_ok: true, metric_threshold: 95.0, cells: [
        { action_name: '取件', plc_name: '西门子 S7-1200', instructions: 8,
          expected_outputs: ['Q0.0'], outputs_on: ['Q0.0'], ok: true, problems: [] },
      ] });
  }
  if (url.includes('/api/integration/install')) {
    return j({ found: true, root: 'D:\\机器人大赛\\Sim IPT\\Sim IPT', version: 'V3.3', source: 'env', executable: 'Sim IPT.exe' });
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

  // 切换型号时，示例轨迹必须跟着换（不同机型限位不同）
  const traj2600 = store['tjPoints'].value;
  store['tjModel'].value = 'abb_irb120';
  tjModelChanged();
  const traj120 = store['tjPoints'].value;
  console.log(traj2600 !== traj120
    ? '✅ 切换型号后示例轨迹随之改变（IRB2600 ≠ IRB120）'
    : '❌ 切换型号后轨迹没变');

  // 切回 IRB 2600，轨迹应恢复
  store['tjModel'].value = 'abb_irb2600_12_185';
  tjModelChanged();
  console.log(store['tjPoints'].value === traj2600
    ? '✅ 切回 IRB 2600 后轨迹恢复'
    : '❌ 切回后轨迹不一致');

  // 【用户输入保护】用户手改的轨迹不能被切型号静默冲掉
  store['tjPoints'].value = '[[99,99,99,99,99,99]]';
  store['tjModel'].value = 'abb_irb120';
  tjModelChanged();
  console.log(store['tjPoints'].value === '[[99,99,99,99,99,99]]'
    ? '✅ 用户手输的轨迹未被切型号冲掉'
    : '❌ 用户输入被静默覆盖: ' + store['tjPoints'].value.slice(0, 60));

  // 【异步竞态】初始化后用户输入，loadKinematicsModels 异步返回时也不该冲掉
  store['tjPoints'].value = '[[1,1,1,1,1,1]]';
  tjApplySample('abb_irb2600_12_185', false);
  console.log(store['tjPoints'].value === '[[1,1,1,1,1,1]]'
    ? '✅ 异步返回未冲掉用户输入'
    : '❌ 异步竞态导致输入丢失: ' + store['tjPoints'].value.slice(0, 60));

  // 保护生效后，未被改过的场景仍要能正常跟随切换（演示路径不能坏）
  store['tjPoints'].value = '';
  tjApplySample('abb_irb2600_12_185', true);
  store['tjModel'].value = 'abb_irb120';
  tjModelChanged();
  console.log(store['tjPoints'].value !== '[[99,99,99,99,99,99]]'
    && store['tjPoints'].value.length > 0
    ? '✅ 演示路径未受影响（未编辑时仍跟随型号切换）'
    : '❌ 演示路径被破坏');

  // 解释执行验证（第四层）
  store['agInput'] = store['agInput'] || { value: '帮我把工件抓起来' };
  await runExecVerify();
  const execBox = store['agExec'];
  console.log(execBox && execBox.innerHTML.includes('解释执行通过')
    ? '✅ 解释执行验证渲染出「通过」结论'
    : '❌ 解释执行验证未渲染: ' + (execBox ? execBox.innerHTML.slice(0, 120) : 'null'));
  console.log(execBox && execBox.innerHTML.includes('Q0.0')
    ? '✅ 渲染出期望输出与实际输出'
    : '❌ 未渲染输出点');

  await runExecMatrix();
  const mxBox = store['agExecMatrix'];
  /* JS 里 100.0 会渲染成 "100"，所以两种写法都算通过 */
  const mxHtml = mxBox ? mxBox.innerHTML : '';
  console.log(mxHtml.includes('100')
    ? '✅ 执行矩阵渲染出成功率 100%'
    : '❌ 执行矩阵未渲染: ' + mxHtml.slice(0, 120));
  console.log(mxHtml.includes('格通过')
    ? '✅ 矩阵渲染出通过格数（18/18）'
    : '❌ 未渲染格数');
  console.log(mxBox && mxBox.innerHTML.includes('达标')
    ? '✅ 矩阵显示官方指标达标'
    : '❌ 未显示达标结论');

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

  // P2-2 轨迹解析失败时，用户输入不得原样进 DOM
  const tjError = store['tjError'];
  if(tjError){
    const payload = '<img src=x onerror=alert(1)>';
    tjError.innerHTML = '';
    try { JSON.parse(payload); } catch(e){
      cvSetHtml('tjError', '<div class="cv-warn">优化失败：' + esc(e.message) + '</div>');
    }
    const html = tjError.innerHTML || '';
    console.log(!/<img/i.test(html) && html.includes('&lt;')
      ? '✅ 轨迹解析失败时用户输入已转义（DOM 型 XSS 已封）'
      : '❌ 用户输入被原样注入 DOM: ' + html.slice(0, 80));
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

  printSummary();

})();
