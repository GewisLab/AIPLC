/**
 * API 客户端 —— 统一封装与后端的 HTTP / WebSocket 交互
 *
 * 【为什么要单独一层】
 * 原单文件页面把 fetch 调用散落在 20 多个函数里，每处各自处理错误与 token。
 * 这里收拢成一处：
 *   1. token 自动携带（写操作必须带，读操作不带，避免浪费）；
 *   2. 统一错误出口（后端返回 {ok:false, error:...} 时直接抛出可读信息）；
 *   3. 开发/交付两种形态零差异 —— 开发时走 Vite proxy，交付时同源访问。
 *   4. **统一超时保护**（2026-10-23 新增，见request()）。
 *   5. **页面可见性调度**（2026-10-23 新增，见pollWhenVisible）。
 */

/**
 * ============================================================
 * 页面可见性调度 —— 页面切到后台时暂停轮询
 * ============================================================
 *
 * 【要解决的问题】
 * 浏览器的后台标签页**不会停止定时器**。页面看不见了，setInterval
 * 照样每 2 秒发一次请求，浏览器还会把这些请求排优先级降低 ——
 * 结果是「你在讲 PPT，浏览器在后台默默刷后端」。
 *
 * 答辩场景下这个代价比想象中大：
 *   1. 后端日志被无意义的轮询刷满，评委翻日志时看到一堆请求；
 *   2. 这些请求挤占连接，真实的指令下发可能被拖慢；
 *   3. 笔记本电量被消耗（现场可能是投屏 + 笔记本供电）。
 *
 * 【浏览器对后台标签页的两种处理，各有坑】
 *   - 定时器节流：Chrome 会把后台 setInterval 压到最快 1 秒一次，
 *     所以「2 秒轮询」在后台其实变成了「1 秒轮询」—— 反而更费。
 *   - 冻结：长时间不用可能被完全冻结，恢复时要等一拍。
 * ⇒ 主动判断可见性，比依赖浏览器的节流可靠。
 *
 * 【实现方式：谁来调用谁决定】
 * 暴露 pollWhenVisible(fn, ms) 替代裸 setInterval：
 *   - 页面可见 → 正常按 ms 轮询
 *   - 页面隐藏 → **完全停掉定时器**（不是空转，是真停）
 *   - 页面重新可见 → 立刻补一次，然后恢复轮询
 *
 * 【⚠️ 补一次很重要】
 * 页面隐藏期间可能有十几秒没刷新数据。切回来的第一秒，
 * 屏幕上还是旧数据 —— 评委一眼就看出「数据是死的」。
 * 补一次拉取 ⇒ 切回来立刻是新数据。
 */

/** 页面当前是否可见（visibilityState 是标准属性，值为 visible / hidden）。 */
export function isPageVisible() {
  return document.visibilityState !== "hidden";
}

/**
 * 一个「页面可见才跑」的轮询器。
 *
 * @param fn      每一轮要做的事（可以是 async）
 * @param ms      轮询间隔（毫秒）
 * @param maxRuns 最多跑几轮；跑满自动停（null = 不限）。
 *                页面隐藏时**不计入**轮次 —— 隐藏不是「试了一次没成功」，
 *                把它算进预算会白白消耗掉等待大模型的次数。
 * @returns 停止函数（组件卸载时调用）
 */
export function pollWhenVisible(fn, ms, maxRuns = null) {
  let timer = null;
  let runs = 0;

  const tick = async () => {
    // 隐藏时直接不跑本轮 —— 顺带避免慢网络下请求重叠堆积
    if (!isPageVisible()) return;
    if (maxRuns != null && runs >= maxRuns) {
      stop();
      return;
    }
    runs += 1;
    try {
      await fn();
    } catch {
      /* 单轮失败不终止轮询 */
    }
  };

  function start() {
    if (timer) return;
    // 刚恢复可见 ⇒ 立刻补一次，别让用户盯着旧数据
    tick();
    timer = setInterval(tick, ms);
  }

  function stop() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  const onVisibility = () => {
    if (isPageVisible()) {
      start();
    } else {
      stop();
    }
  };

  // 初始状态：可见就开跑，隐藏就别开
  if (isPageVisible()) {
    start();
  }

  document.addEventListener("visibilitychange", onVisibility);

  // 组件卸载时：停定时器 + 摘监听，避免泄漏
  return () => {
    stop();
    document.removeEventListener("visibilitychange", onVisibility);
  };
}

// 后端把本次启动的 token 注入到 window.__AUTH_TOKEN__。
// 鉴权关闭时该值为 null，此时不带 token 也完全可用。
const AUTH_TOKEN = window.__AUTH_TOKEN__ ?? null;

/** 当前是否处于「鉴权已注入」状态（供页面提示用）。 */
export const authRequired = window.__AUTH_REQUIRED__ === true;

/**
 * 读接口的默认超时（毫秒）。
 *
 * 【为什么需要 —— 没有超时的fetch 会怎样】
 * fetch 本身**没有内置超时**：后端只要不返回、也不断连，这个Promise
 * 就永远挂着。表现是「按钮点了没反应、面板一直空着」，而且
 * **控制台里连个错都没有** —— 因为请求根本没失败，它只是在等。
 *
 * 现场会遇到的场景：
 *   - 后端正在处理大模型请求（/api/agent/run），单次可能好几秒；
 *   - 从站模拟器掉线时后端在等 Modbus 超时，接口被拖住；
 *   -答辩时网络抖动或后端卡一下。
 * 这些情况下没有超时保护，页面就是「静默死掉」，评委看到的是一片空白。
 */
const DEFAULT_TIMEOUT_MS = 10000;

/**
 * 单个请求的超时可覆盖。
 * 大模型接口（/api/agent/run、/api/agent/optimize-trajectory、
 * /api/knowledge/*）本身就要等模型返回，10 秒偏紧 ⇒ 60 秒。
 */
const LONG_TIMEOUT_MS = 60000;

/** 这些路径天然慢，给更长的预算，避免误杀正常的大模型调用。 */
function timeoutFor(path) {
  if (
    path.startsWith("/api/agent/run") ||
    path.startsWith("/api/agent/optimize-") ||
    path.startsWith("/api/knowledge/ai-")
  ) {
    return LONG_TIMEOUT_MS;
  }
  return DEFAULT_TIMEOUT_MS;
}

function withAuth(url, method) {
  // 只给写操作加 token；读接口加了也是浪费。
  const needsToken =
    AUTH_TOKEN && method !== "GET" && method !== "HEAD" && url.startsWith("/api/");
  if (!needsToken) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(AUTH_TOKEN)}`;
}

/**
 * 带超时与中文错误出口的 fetch。
 *
 * 【AbortController 是干什么的】
 * 它相当于给请求装一个「闹钟」。到点自动 abort，fetch 立刻以
 * AbortError 失败 —— 而不是继续等下去。
 *
 * 【⚠️ 一定要在finally 里 clearTimeout】
 * 成功返回后定时器仍在跑，若不清理会成为定时器泄漏
 * （10Hz 轮询下就是每秒攒 10 个孤儿定时器）。
 */
async function request(path, options = {}) {
  const method = options.method ?? "GET";
  const controller = new AbortController();
  const ms = options.timeout ?? timeoutFor(path);
  const timer = setTimeout(() => controller.abort(), ms);

  let res;
  try {
    res = await fetch(withAuth(path, method), {
      method,
      headers: options.body ? { "Content-Type": "application/json" } : undefined,
      body: options.body ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });
  } catch (e) {
    // abort 与网络故障要区分开 —— 报错文案不同，排查方向也不同
    if (e.name === "AbortError") {
      throw new Error(`请求超时（${Math.round(ms / 1000)} 秒无响应）：${path}`);
    }
    throw new Error(`无法连接后端：${e.message}`);
  } finally {
    // 无论成功失败都清理闹钟
    clearTimeout(timer);
  }

  const text = await res.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    throw new Error(`响应不是合法 JSON（HTTP ${res.status}）`);
  }

  if (!res.ok) {
    throw new Error(data?.error ?? data?.detail ?? `HTTP ${res.status}`);
  }
  // 后端业务层失败：统一抛成带中文说明的异常
  if (data && typeof data === "object" && data.ok === false) {
    throw new Error(data.error ?? "后端返回失败");
  }
  return data;
}

export const api = {
  get: (path) => request(path),
  post: (path, body) => request(path, { method: "POST", body }),

  // ---- 只读类 ----
  status: () => request("/api/status"),
  latest: () => request("/api/data/latest"),
  addressMap: () => request("/api/address-map"),
  health: () => request("/api/health"),
  aiStatus: () => request("/api/ai-status"),
  knowledge: () => request("/api/knowledge"),
  knowledgeStats: () => request("/api/knowledge/stats"),
  agentCapabilities: () => request("/api/agent/capabilities"),
  agentStats: () => request("/api/agent/stats"),
  alarmHistory: () => request("/api/alarms/history?limit=20"),
  diagnosticRules: () => request("/api/diagnostics/rules"),
  storageStats: () => request("/api/storage/stats"),
  profiles: () => request("/api/connection/profiles"),
  devices: () => request("/api/devices"),
  history: (hours) => request(`/api/history?hours=${hours}&limit=3000`),

  // ---- 趋势分析与导出（2026-10-23 从单文件版移植）----
  // 官方 2.2.4 之2②：支持历史数据的趋势分析。
  // 和报警的区别：报警是「已经出事了」，趋势分析是「快出事了」。
  trend: (hours = 6, predictMinutes = 30) =>
    request(`/api/trend?hours=${hours}&predict_minutes=${predictMinutes}`),
  trendMethods: () => request("/api/trend/methods"),
  // CSV 导出是「浏览器直接下载」，不是 fetch 拿 JSON ——
  // 所以不走 request()，而是把 URL 交给浏览器去下载。
  // ⚠️ 鉴权：/api/export/csv 是 GET 且**不在**后端写端点白名单里
  // （只算不写），本机请求直接放行 ⇒ 不需要带 token。
  exportCsvUrl: (hours = 1) => `/api/export/csv?hours=${hours}`,

  // ---- 异步结果轮询（大模型后台生成，前端拿回结果）----
  // /api/agent/parse-result    智能体的后台语义解析结果
  // /api/knowledge/ai-result   知识问答的后台 AI 润色答案
  // 两者都返回 {ready:false} 表示还没好，前端继续轮询。
  agentParseResult: (q) =>
    request(`/api/agent/parse-result?q=${encodeURIComponent(q)}`),
  knowledgeAiResult: (q) =>
    request(`/api/knowledge/ai-result?q=${encodeURIComponent(q)}`),

  // ---- 运动学与轨迹优化 ----
  kinematicsModels: () => request("/api/kinematics/models"),
  kinematicsModel: (key) => request(`/api/kinematics/model?model_key=${key}`),
  setSceneRanges: (modelKey, ranges) =>
    request("/api/kinematics/scene-ranges", {
      method: "POST",
      body: { model_key: modelKey, ranges },
    }),
  optimizeMethods: () => request("/api/agent/optimize-methods"),
  optimizeTrajectory: (points, modelKey, intervalS = 1.0) =>
    request("/api/agent/optimize-trajectory", {
      method: "POST",
      body: { points, model_key: modelKey, interval_s: intervalS },
    }),

  // ---- 一致性验证 ----
  consistencyMethods: () => request("/api/consistency/methods"),
  consistencyVerify: () => request("/api/consistency/verify", { method: "POST" }),
  consistencyReport: () => request("/api/consistency/report"),

  // ---- 孪生软件安装位置 ----
  installLocation: () => request("/api/integration/install"),

  // ---- 写操作 ----
  command: (action, value = true) =>
    request("/api/command", { method: "POST", body: { action, value } }),
  peripheral: (device, on) =>
    request("/api/connection/peripheral", {
      method: "POST",
      body: { device, on },
    }),
  agentRun: (text, plc, robot) =>
    request("/api/agent/run", {
      method: "POST",
      body: { text, plc, robot, use_llm: "auto" },
    }),
  connect: (body) => request("/api/connection/connect", { method: "POST", body }),
  disconnect: (all = false) =>
    request(`/api/connection/disconnect?all_devices=${all}`, { method: "POST" }),
  connectAll: () => request("/api/connection/connect-all", { method: "POST" }),
  switchToTwin: () => request("/api/connection/twin", { method: "POST" }),
};

/**
 * WebSocket 重连的退避参数。
 *
 * 【为什么要退避 —— 固定间隔重连的问题】
 * 原来 onclose 里写死 setTimeout(connect, 3000)：后端没启动时，
 * 页面每 3 秒敲一次门，直到天荒地老。这有两个真实代价：
 *   1. **无意义地刷日志**——后端每 3 秒多一行连接失败记录；
 *   2. **浏览器排队**——反复失败的握手会占着资源，
 *      反而可能让「后端刚起来时的那次连接」也失败。
 *
 * 【退避曲线】
 * 3s → 6s → 12s → 24s → 30s(封顶)，**成功连上就重置回3s**。
 * 于是行为变成：后端一启动就秒连（首轮只等 3 秒），
 * 但后端长时间不开时不会被打扰。
 *
 * 30 秒封顶的含义：后端最迟 30 秒内会被发现，
 * 现场演示等 30 秒是可接受的，不会让人以为页面死了。
 */
const RETRY_BASE_MS = 3000;
const RETRY_MAX_MS = 30000;

/** 第 n 次失败后该等多久（n 从 0 开始）。 */
function retryDelay(n) {
  return Math.min(RETRY_BASE_MS * 2 ** n, RETRY_MAX_MS);
}

/**
 * 建立 WebSocket 实时推送连接，token 走查询参数（握手是 GET，无法带头）。
 *
 * 【⚠️ closed 标志的作用 —— 一个真实的泄漏 bug】
 * 组件卸载时我们调ws.close()，这会**触发 onclose**，
 * 而 onclose 里原本无条件排下一个重连定时器。
 * 结果：组件已经卸载了，却还留下一个「3 秒后重连」的定时器，
 * 它会真的去建一个新连接 —— 而这个连接没人接收，白耗资源。
 * 所以用一个 closed 标志区分「意外断开（该重连）」和
 * 「主动关闭（别重连）」。
 */
export function openSocket(onMessage, onStatus) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const token = AUTH_TOKEN ? `?token=${encodeURIComponent(AUTH_TOKEN)}` : "";
  let ws;
  let retry;
  let closed = false;   // 主动关闭 ⇒不再重连
  let fails = 0;        // 连续失败次数 ⇒ 决定退避时长

  const connect = () => {
    ws = new WebSocket(`${proto}://${location.host}/ws${token}`);

    ws.onopen = () => {
      // 连上了就把退避重置，否则「一次小抖动」会被算进失败次数里
      fails = 0;
      onStatus?.(true);
    };

    ws.onmessage = (e) => {
      try {
        onMessage?.(JSON.parse(e.data));
      } catch {
        /* 忽略非 JSON 帧 */
      }
    };

    ws.onclose = () => {
      onStatus?.(false);
      // 主动关闭的不重连（否则卸载后会留下孤儿连接）
      if (closed) return;
      const delay = retryDelay(fails);
      fails += 1;
      retry = setTimeout(connect, delay);
    };

    ws.onerror = () => ws.close();
  };

  connect();

  // 返回清理函数：组件卸载时调用，避免重连定时器泄漏
  return () => {
    closed = true;              // 先置标志，再关连接
    clearTimeout(retry);
    ws?.close();
  };
}
