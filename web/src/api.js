/**
 * API 客户端 —— 统一封装与后端的 HTTP / WebSocket 交互
 *
 * 【为什么要单独一层】
 * 原单文件页面把 fetch 调用散落在 20 多个函数里，每处各自处理错误与 token。
 * 这里收拢成一处：
 *   1. token 自动携带（写操作必须带，读操作不带，避免浪费）；
 *   2. 统一错误出口（后端返回 {ok:false, error:...} 时直接抛出可读信息）；
 *   3. 开发/交付两种形态零差异 —— 开发时走 Vite proxy，交付时同源访问。
 */

// 后端把本次启动的 token 注入到 window.__AUTH_TOKEN__。
// 鉴权关闭时该值为 null，此时不带 token 也完全可用。
const AUTH_TOKEN = window.__AUTH_TOKEN__ ?? null;

/** 当前是否处于「鉴权已注入」状态（供页面提示用）。 */
export const authRequired = window.__AUTH_REQUIRED__ === true;

function withAuth(url, method) {
  // 只给写操作加 token；读接口加了也是浪费。
  const needsToken =
    AUTH_TOKEN && method !== "GET" && method !== "HEAD" && url.startsWith("/api/");
  if (!needsToken) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(AUTH_TOKEN)}`;
}

async function request(path, options = {}) {
  const method = options.method ?? "GET";
  const res = await fetch(withAuth(path, method), {
    method,
    headers: options.body ? { "Content-Type": "application/json" } : undefined,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });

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
    const err = new Error(data.error ?? "后端返回失败");
    // 把原始响应挂到异常上 —— 调用方需要区分「识别不到」与「真失败」，
    // 例如 render-validate 返回 recognized:false 时判语应是「识别不到」
    // 而不是「生成失败」。只挂数据，不改变原有的抛错行为。
    err.payload = data;
    throw err;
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

  // ---- 多品牌程序生成 + 证据化校验 ----
  // /api/models            品牌矩阵（下拉框自动同步 + 各品牌指令覆盖数）
  // /api/agent/render-validate  渲染某 (PLC, 机器人) 组合并做结构化校验
  models: () => request("/api/models"),
  agentRenderValidate: (plcBrand, robotBrand, text, payloadG = 500, liftMm = 15, speed = 200) =>
    request("/api/agent/render-validate", {
      method: "POST",
      body: {
        plc_brand: plcBrand,
        robot_brand: robotBrand,
        text,
        payload_g: payloadG,
        lift_mm: liftMm,
        speed,
      },
    }),
  connect: (body) => request("/api/connection/connect", { method: "POST", body }),
  disconnect: (all = false) =>
    request(`/api/connection/disconnect?all_devices=${all}`, { method: "POST" }),
  connectAll: () => request("/api/connection/connect-all", { method: "POST" }),
  switchToTwin: () => request("/api/connection/twin", { method: "POST" }),
};

/** 建立 WebSocket 实时推送连接，token 走查询参数（握手是 GET，无法带头）。 */
export function openSocket(onMessage, onStatus) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const token = AUTH_TOKEN ? `?token=${encodeURIComponent(AUTH_TOKEN)}` : "";
  let ws;
  let retry;
  let retryCount = 0;
  let closed = false;

  /* 【2026-10-22 修订 —— 重连风暴】
     原来固定 3 秒重连、且不识别服务端信号：
       ① 撞上服务端订阅者上限（32）后**永远失败** —— 每 3 秒撞一次，
          形成重连风暴；
       ② 服务端短暂抖动也会被放大成高频重试。

     现在改成指数退避 3s → 6s → 12s → 24s → 30s（封顶），
     连接成功即重置；并识别 close code 1013（Try Again Later），
     服务端说「稍后重试」时按退避间隔重连。 */
  const RETRY_BASE_MS = 3000;
  const RETRY_MAX_MS = 30000;

  const scheduleReconnect = (reason) => {
    if (closed) return;
    if (retry) clearTimeout(retry);
    const delay = Math.min(RETRY_BASE_MS * 2 ** retryCount, RETRY_MAX_MS);
    retryCount += 1;
    console.warn(
      `WebSocket 断开（${reason}），${Math.round(delay / 1000)} 秒后重连（第 ${retryCount} 次）`
    );
    retry = setTimeout(connect, delay);
  };

  const connect = () => {
    ws = new WebSocket(`${proto}://${location.host}/ws${token}`);
    ws.onopen = () => {
      retryCount = 0; // 连上了就重置退避
      onStatus?.(true);
    };
    ws.onmessage = (e) => {
      try {
        onMessage?.(JSON.parse(e.data));
      } catch {
        /* 忽略非 JSON 帧 */
      }
    };
    ws.onclose = (ev) => {
      onStatus?.(false);
      if (closed) return; // 组件卸载导致的关闭，不再重连
      // 1013 = Try Again Later —— 服务端说「稍后重试」，属正常背压
      const reason =
        ev && ev.code === 1013 ? "服务端忙（1013，稍后重试）" : `code=${ev ? ev.code : "未知"}`;
      scheduleReconnect(reason);
    };
    ws.onerror = () => ws.close();
  };

  connect();
  // 返回清理函数：组件卸载时调用，避免重连定时器泄漏
  return () => {
    closed = true;
    if (retry) clearTimeout(retry);
    ws?.close(1000);
  };
}
