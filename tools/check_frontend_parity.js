/**
 * 前端功能对等性检查工具（2026-10-23）
 *
 * 【为什么需要这个工具】
 * React 版与单文件版共用同一套后端。此前 React 版缺 7 个真实功能
 * （协同下发 / 趋势分析 / CSV 导出 / 语音解析 / 报警重置 /
 *   两个异步轮询）⇒ 切到 React 版就少这些功能。
 * 本工具用 **esbuild 的 parser** 精确提取「代码里真正用到的字符串」，
 * 给出单文件版与 React 版的端点覆盖对比。
 *
 * 【为什么不能用正则扫源码】
 * 正则会扫到注释 —— 注释里写「原来这里调 /api/xxx」也会被匹配上，
 * 断言就假绿了（与「正则字面量恒 truthy」同类错误）。
 * esbuild 的 transform 会真正解析 AST，注释会被丢弃。
 *
 * 用法：
 *   node tools/check_frontend_parity.js
 * 退出码 0 = 对等，1 = 有缺口。
 */

import { readFileSync, readdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..");
const WEB_SRC = join(ROOT, "web", "src");

// esbuild 装在 web/node_modules 下（Vite 的依赖），工具在 tools/ 下
// 直接 import 解析不到 —— 用绝对 file:// URL 动态导入。
const { transform } = await import(
  pathToFileURL(join(ROOT, "web", "node_modules", "esbuild", "lib", "main.js")).href
);

/** React 版必须覆盖的端点（此前缺失的 7 个 + 2 个辅助端点）。 */
const REQUIRED = [
  "/api/devices/coordinated",
  "/api/trend",
  "/api/export/csv",
  "/api/speak",
  "/api/alarms/reset",
  "/api/agent/parse-result",
  "/api/knowledge/ai-result",
  "/api/speech-keywords",
  "/api/trend/methods",
];

/**
 * 🔴 可视化覆盖维度（2026-10-23 补上）
 *
 * 【为什么必须加这个维度】
 * 上一轮做完 7 个功能移植后我说「端点覆盖：React 版缺失：无」——
 * 但**端点覆盖 ≠ 功能覆盖**！
 * React 版当时把 /api/history 端点接了（api.history 存在），
 * 却**一条曲线都没画**（grep canvas/chart 在 web/src 下零命中）。
 * 端点检查全绿、接口全 200、页面不报错 ——
 * 但单文件版的 6 条曲线（4 实时 + 2 历史）**全部没有对应实现**。
 * 答辩时评委点开「运行监控」看到的是一堆数字，没有曲线。
 *
 * ⇒ 教训：对等性检查必须覆盖**「用户能看到的产出」**，
 *   不只是「代码里有没有调这个接口」。
 */

/** React 版必须有画图能力的证据（组件名 / 关键 API） */
const REQUIRED_VIZ_MARKERS = [
  { marker: "SparkChart", desc: "实时曲线组件" },
  { marker: "HistoryChart", desc: "历史曲线组件" },
  { marker: "canvas", desc: "canvas 元素" },
  { marker: "getContext", desc: "2D 上下文" },
  { marker: "alarm_worst", desc: "历史曲线的报警区间标注" },
];

/** React 版必须画的 4 条实时曲线（与单文件版一一对应） */
const REQUIRED_LIVE_CHARTS = [
  { label: "温度", field: "temp_1" },
  { label: "电压", field: "voltage_1" },
  { label: "电流", field: "current_1" },
  { label: "负载率", field: "load_rate" },
];

/** 收集一个 JS/JSX 文件里出现的所有字符串字面量（注释已被 esbuild 丢掉）。 */
async function collectLiterals(file) {
  const src = readFileSync(file, "utf8");
  // loader 按扩展名选：.jsx 用 jsx，其余用 js
  const loader = file.endsWith(".jsx") ? "jsx" : "js";
  const { code } = await transform(src, {
    loader,
    format: "esm",
    minify: false,
    legalComments: "none",   // 注释不保留 → 不会误匹配
  });
  const strings = new Set();
  // esbuild 转换后仍是合法 JS，用 Function 构造器取出字符串字面量
  // 不 eval 代码，只扫字面量 —— 这里用正则扫「转换后的代码」是安全的，
  // 因为注释已经被剥掉了。
  const re = /(["'`])([^"'`\\]|\\.)*?\1/g;
  let m;
  while ((m = re.exec(code)) !== null) {
    strings.add(m[0].slice(1, -1));
  }
  return strings;
}

/**
 * 收集所有标识符 —— 包括 import 的绑定名与「点号后的属性名」。
 *
 * 【为什么要分开两种匹配】
 * `import { CoordinatedPanel } from "./components/CoordinatedPanel.jsx"`
 * 里的名字**前面没有点**，用 `\.(\w+)` 抓不到；
 * 而 `api.trend(...)` 里的 `trend` 前面有点。
 * 两种都要收，否则会误报「组件没被引入」。
 */
async function collectIdentifiers(file) {
  const src = readFileSync(file, "utf8");
  const loader = file.endsWith(".jsx") ? "jsx" : "js";
  const { code } = await transform(src, {
    loader,
    format: "esm",
    minify: false,
    legalComments: "none",
  });
  const ids = new Set();
  // 1) 点号后的属性名：api.trend / x.foo
  const reAttr = /\.([A-Za-z_$][A-Za-z0-9_$]*)/g;
  let m;
  while ((m = reAttr.exec(code)) !== null) ids.add(m[1]);
  // 2) import 的绑定名：import { XxxPanel } from "..."
  const reImp = /import\s*\{([^}]*)\}\s*from/g;
  while ((m = reImp.exec(code)) !== null) {
    for (const part of m[1].split(",")) {
      const name = part.trim().split(/\s+as\s+/).pop().trim();
      if (name) ids.add(name);
    }
  }
  // 3) JSX 标签名：<SparkChart /> / <canvas>
  //    ⚠️ 必须收 —— 组件是「用」出来的，不是「点号调用」出来的。
  //    漏了这条会把「组件建了但没挂到页签上」误判成通过。
  //    ⚠️ esbuild 转换后 JSX 变成 React.createElement("canvas", ...)，
  //    标签名成了**字符串字面量**，所以 <xxx 语法已经抓不到了 ——
  //    真正的标签名要从下面的字面量集合里取。
  const reTag = /<\s*([A-Za-z_$][A-Za-z0-9_$]*)/g;
  while ((m = reTag.exec(code)) !== null) ids.add(m[1]);
  // 3b) createElement 的第一个参数（JSX 标签名的真实来源）
  const reCreate = /createElement\(\s*["']([A-Za-z_$][A-Za-z0-9_$-]*)["']/g;
  while ((m = reCreate.exec(code)) !== null) ids.add(m[1]);
  return ids;
}

function listFiles(dir, exts) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    let stat;
    try {
      stat = readFileSync(p); // 目录会抛错
    } catch {
      // 是目录 —— 递归
      out.push(...listFiles(p, exts));
      continue;
    }
    if (exts.some((e) => name.endsWith(e))) out.push(p);
  }
  return out;
}

/**
 * 从源码里抽出某个「规格表数组」的每条目的字段值。
 *
 * 【为什么要单独抽】
 * 曲线规格表是 `const LIVE_CHARTS = [ {key:"temp", field:"temp_1", ...}, ... ]`。
 * 直接查「字段名在文件里出现过」是不行的 ——
 * 注释掉一整条后，字段名仍可能在别处（如 push() 调用里）出现，
 * 检查就会假绿（实测踩过）。
 * ⇒ 必须把**数组本身的条目**抽出来：
 *    注释掉一条 ⇒ 该条目从数组里消失 ⇒ 会被抓到。
 *
 * 【实现：用 esbuild 把数组转成 JSON，而不是用正则扒字面量】
 * 踩过的坑：esbuild 转换后对象字面量被**压成单行**，
 * 正则 `/["']([^"'`\\]*)["']/g` 会把 `", field: "` 这种
 * **跨属性的碎片**也当成字面量 ⇒ 计数完全错乱。
 * ⇒ 正确做法：让 esbuild 把它当 JSON 序列化（`minify` + JSON 形态），
 *   再 JSON.parse 拿结构化数据。
 */
async function extractSpecEntries(src, constName) {
  // ⚠️ 数组结尾是 `];`（不是换行缩进的 `]`）——
  //    正则写成 `\n\]` 会匹配不到 ⇒ 静默返回空 ⇒ 检查假失败。
  //    用「[ 到第一个 ]」的宽松匹配更稳。
  const m = src.match(
    new RegExp(`const\\s+${constName}\\s*=\\s*(\\[[\\s\\S]*?\\])\\s*;`));
  if (!m) return { entries: [], values: [] };
  const arrayText = m[1];
  try {
    /**
     * 【为什么不走 JSON.parse】
     * 试过三条路都踩坑：
     *  1. esbuild minify 后输出 `{key:"temp"}`（**属性名没引号**）
     *     ⇒ 不是合法 JSON，JSON.parse 直接抛错。
     *  2. esbuild transform 的 `format` 不支持 "json"。
     *  3. 用正则扒字面量 ⇒ 会把 `", field: "` 这种
     *     **跨属性的碎片**当成字面量（对象被压成单行），计数全错。
     *
     * ⇒ 最终用「esbuild 剥注释 + 运行时求值」：
     *   esbuild 负责把注释真正去掉（这是关键 —— 注释里的假条目
     *   求值时不存在），然后用 Function 求值这个**字面量数组**。
     *   安全性：数组文本来自我们自己的源码，且只含对象字面量；
     *   用 `new Function("return " + text)` 求值，不执行任何外部代码。
     */
    // 先用 esbuild 剥掉注释（保留结构，不压缩成单行）
    const { code } = await transform(`export default ${arrayText}`, {
      loader: "js",
      format: "esm",
      legalComments: "none",
    });
    // 从转换结果里取出数组文本（var x = [...] 形式）
    const s = code.indexOf("[");
    const e = code.lastIndexOf("]");
    if (s < 0 || e < s) return { entries: [], values: [] };
    const clean = code.slice(s, e + 1);
    // 运行时求值：拿到真正的结构化数据
    const parsed = new Function(`return ${clean}`)();
    if (!Array.isArray(parsed)) return { entries: [], values: [] };
    // 摊平成所有字符串字段值（一条目有多个字段）
    const out = [];
    for (const entry of parsed) {
      for (const v of Object.values(entry)) {
        if (typeof v === "string") out.push(v);
      }
    }
    return { entries: parsed, values: out };
  } catch {
    return { entries: [], values: [] };
  }
}

const fails = [];
let passes = 0;
function check(name, ok, detail = "") {
  if (ok) {
    passes++;
    console.log(`  ✅ ${name}`);
  } else {
    fails.push(name);
    console.log(`  ❌ ${name}${detail ? " —— " + detail : ""}`);
  }
}

const apiFile = join(WEB_SRC, "api.js");
const compDir = join(WEB_SRC, "components");
const appFile = join(WEB_SRC, "App.jsx");

console.log("=".repeat(66));
console.log("前端功能对等性检查（单文件版 vs React 版）");
console.log("=".repeat(66));

// ---- A. React 版必须声明/调用这些端点 ----
// 【注意查哪些文件】
// 端点可以写在 api.js 里（封装成方法），也可以直接写在组件里
// （api.post("/api/speak", ...)）。只查 api.js 会误报 ——
// 比如 /api/speak 我是直接在 SpeakPanel 里调的。
// 所以这里查「api.js + 全部组件」的合并结果。
console.log("\n【A】React 版覆盖的端点（api.js + 组件）");
const apiStrings = await collectLiterals(apiFile);
const compFiles = listFiles(compDir, [".jsx", ".js"]);
const compStrings = new Set();
for (const f of compFiles) {
  for (const s of await collectLiterals(f)) compStrings.add(s);
}
const reactAll = new Set([...apiStrings, ...compStrings]);
/**
 * 判断端点是否被覆盖。
 *
 * ⚠️ 【为什么要精确匹配而不是 includes】
 * 故障注入实测：把 "/api/speak" 改成 "/api/speak-disabled" 后，
 * 用 `s.includes(ep)` 判定**依然通过** ——
 * 因为 "/api/speak-disabled" 里也含 "/api/speak" 子串！
 * ⇒ 这是「子串匹配冒充端点匹配」，与之前踩过的
 *   「文本存在性冒充结构断言」是同一类错误。
 *
 * 正确做法：从字符串里**提取出完整的端点**再比对集合，
 * 而不是拿端点去字符串里 find。
 */
function endpointsIn(strings) {
  const out = new Set();
  for (const s of strings) {
    for (const m of s.matchAll(/\/api\/[a-z0-9\-_]+(?:\/[a-z0-9\-_]+)*/gi)) {
      out.add(m[0].replace(/\/+$/, ""));
    }
  }
  return out;
}

// 端点全集：从 api.js + 组件里提取出「完整的端点路径」
const allReactEps = endpointsIn(reactAll);
for (const ep of REQUIRED) {
  check(`React 版覆盖了 ${ep}`, allReactEps.has(ep),
    `React 版未接这个后端端点 —— 切到 React 版会少该功能`
      + `（实际提取到的相近端点：${[...allReactEps].filter((e) => e.includes(ep.slice(6, 12)) || ep.includes(e.slice(6))).join(", ") || "无"}）`);
}

// ---- B. 组件真的用到了（不是只在 api.js 里声明） ----
console.log("\n【B】组件实际调用（属性名法）");
const allIds = new Set();
for (const f of compFiles) {
  const ids = await collectIdentifiers(f);
  for (const i of ids) allIds.add(i);
}
const CALL_METHODS = {
  "/api/devices/coordinated": "post",
  "/api/trend": "trend",
  "/api/export/csv": "exportCsvUrl",
  "/api/speak": "post",
  "/api/alarms/reset": "post",
  "/api/agent/parse-result": "agentParseResult",
  "/api/knowledge/ai-result": "knowledgeAiResult",
};
for (const [ep, method] of Object.entries(CALL_METHODS)) {
  check(`组件调用了 api.${method}（${ep}）`, allIds.has(method),
    "api.js 里声明了但没有组件真正用它");
}

// ---- C. 新组件存在且被 App.jsx 引入 ----
console.log("\n【C】新组件已挂到页签");
const appIds = await collectIdentifiers(appFile);
for (const comp of ["CoordinatedPanel", "TrendPanel", "SpeakPanel"]) {
  const exists = readdirSync(compDir).some((n) => n === `${comp}.jsx`);
  check(`${comp}.jsx 存在`, exists);
  check(`App.jsx 引入了 ${comp}`, appIds.has(comp),
    "组件建了但没挂到页签上 —— 访问不到");
}

// ---- F. 可视化覆盖（🔴 端点覆盖 ≠ 功能覆盖）----
console.log("\n【F】可视化覆盖（曲线 / 画图能力）");
// 曲线组件的标识符要从**组件目录**里收（不是 App.jsx）：
// App.jsx 只引 ChartPanel，Spark/HistoryChart 是它的子组件。
const chartPanelIds = await collectIdentifiers(join(compDir, "ChartPanel.jsx"));
const chartPanelSrc = readFileSync(join(compDir, "ChartPanel.jsx"), "utf8");
// 规格表的结构化数据单独抽出来（理由见 extractSpecEntries 的注释）
const liveSpec = await extractSpecEntries(chartPanelSrc, "LIVE_CHARTS");
const histSpec = await extractSpecEntries(chartPanelSrc, "HIST_CHARTS");
for (const m of REQUIRED_VIZ_MARKERS) {
  // canvas 标签在 SparkChart/HistoryChart 里，其余标记在各组件里
  const inAny = allIds.has(m.marker) || chartPanelIds.has(m.marker);
  check(`React 版有 ${m.desc}（${m.marker}）`, inAny,
    "React 版没有任何画图实现 —— 端点覆盖全绿但曲线全无");
}
// 4 条实时曲线：字段名必须出现在**曲线规格表**里
// ⚠️ 【为什么不能查「全局有没有这个字段名」】
// 故障注入实测：把规格表里「负载率」那一行**注释掉**，
// 检查却仍判通过 —— 因为 `load_rate` 这个字符串在别处也出现
// （ChartPanel 里的 `push("load", latest.load_rate)`）。
// ⇒ 判定必须落在**规格表条目**上，不能落在「字段名在文件里出现过」。
//   做法：把规格表数组的字面量单独提出来再逐条比对 ——
//   注释掉整个条目 ⇒ 该条目从数组里消失 ⇒ 会被抓到。
for (const c of REQUIRED_LIVE_CHARTS) {
  const inSpec = liveSpec.entries.some((e) => e.field === c.field);
  check(`实时曲线规格含 ${c.label}（${c.field}）`, inSpec,
    `React 版没有画 ${c.label} 的实时曲线（规格表里缺这一条）`);
}
// 历史曲线要画的是 temp / curr 两个字段（后端 /api/history 的点结构）
for (const f of ["temp", "curr"]) {
  const inSpec = histSpec.entries.some((e) => e.field === f);
  check(`历史曲线规格含 ${f}`, inSpec,
    `React 版历史曲线没画 ${f}`);
}
// 曲线面板必须挂到页签上
// ⚠️ 【查哪些文件】
// App.jsx 只引 ChartPanel —— SparkChart / HistoryChart 是
// ChartPanel 的子组件，**不会**出现在 App.jsx 里。
// 查错文件会误报「组件建了但没挂到页签上」。
// ⇒ 曲线组件的正确链路是：App.jsx → ChartPanel → Spark/HistoryChart。
check("App.jsx 引入了 ChartPanel", appIds.has("ChartPanel"),
  "曲线面板没挂到页签上 —— 访问不到");
for (const comp of ["SparkChart", "HistoryChart"]) {
  check(`ChartPanel 引入了 ${comp}`, chartPanelIds.has(comp),
    `${comp} 没被 ChartPanel 使用 —— 画不出曲线`);
}

// ---- D. React 版不能引用单文件版的全局函数 ----
console.log("\n【D】没有引用单文件版的全局函数");
const offenders = [];
for (const f of compFiles) {
  const src = readFileSync(f, "utf8");
  for (const bad of ["window.addLog", "window.loadDevices", "window.devMsg",
                     "window.renderAlarms", "window.paintHistChart",
                     "window.loadTrend", "window.exportCsv"]) {
    if (src.includes(bad)) offenders.push(`${f.split("\\").pop()}: ${bad}`);
  }
}
check("没有引用单文件版的全局函数", offenders.length === 0, offenders.join("；"));

// ---- E. 对比：单文件版覆盖 vs React 版覆盖 ----
console.log("\n【E】覆盖对比（单文件版 vs React 版）");
const singleFile = readFileSync(join(ROOT, "web", "static", "js", "app.js"), "utf8");
const singleStrings = new Set();
{
  const re = /(["'`])((?:[^"'`\\]|\\.)*?)\1/g;
  let m;
  while ((m = re.exec(singleFile)) !== null) singleStrings.add(m[2]);
}
const reactStrings = new Set([...apiStrings, ...compStrings]);
const endpointsOf = (set) => {
  const out = new Set();
  for (const s of set) {
    // 【为什么要去掉尾部斜杠再比】
    // 单文件版里有 `'/api/consistency/' + x` 这种**前缀拼接**写法 ——
    // 提取出来是 "/api/consistency/"（带尾斜杠），
    // 而 React 版写的是完整路径 "/api/consistency/verify"。
    // 不归一化就会误报「React 版缺失 /api/consistency/」，
    // 实际上 React 版覆盖得更细（三个子端点都有）。
    for (const m of s.matchAll(/\/api\/[a-z0-9\-/_]+/gi)) {
      out.add(m[0].replace(/\/+$/, ""));
    }
  }
  return out;
};
const singleEps = endpointsOf(singleStrings);
const reactEps = endpointsOf(reactStrings);
// 归一化后再比：前缀式的 "/api/consistency" 若 React 版有任一子端点
// 且以它开头，则视为覆盖（拼接写法不算缺失）。
const isCovered = (ep) =>
  reactEps.has(ep) ||
  [...reactEps].some((r) => ep !== "/" && r.startsWith(ep + "/")) ||
  [...reactEps].some((r) => r.startsWith(ep));
const missing = [...singleEps].filter((e) => !isCovered(e)).sort();
const extra = [...reactEps].filter((e) => !singleEps.has(e)).sort();
console.log(`  单文件版端点数：${singleEps.size}　React 版端点数：${reactEps.size}`);
console.log(`  React 版缺失：${missing.length ? missing.join(", ") : "（无）"}`);
console.log(`  React 版独有：${extra.length ? extra.join(", ") : "（无）"}`);

// ---- F2. 曲线数量对比 ----
// 单文件版：数模板里的 <canvas> 元素（6 个 = 4 实时 + 2 历史）
const tpl = readFileSync(join(ROOT, "web", "templates", "index.html"), "utf8");
const singleCanvasCount = (tpl.match(/<canvas\b/gi) || []).length;
// React 版：数**实际渲染出的曲线条数**，不是 <canvas> 标签数 ——
// SparkChart / HistoryChart 是**通用组件**，一个组件渲染多条曲线
// （ChartPanel 里 4 条实时 + 2 条历史都复用同一对组件）。
// 数标签只会得到 3（两个组件文件各 1 个 + 没用 canvas 的其它文件），
// 与真实的 6 条曲线不符。
// ⇒ 改成数「ChartPanel 的规格表条目数」：
//   LIVE_CHARTS（4 条）+ HIST_CHARTS（2 条）。
// 计数用 esbuild 解析后的**字面量数** ——
// 用正则数 `{` 会把对象里的嵌套结构算错。
// （liveSpec / histSpec 已在 F 组里提取好。）
const reactCurveCount = liveSpec.entries.length + histSpec.entries.length;
console.log(`  曲线画布：单文件版 ${singleCanvasCount} 个（模板里的 <canvas>）`
  + `　React 版 ${reactCurveCount} 条（ChartPanel 规格表：`
  + `${liveSpec.entries.length} 实时 + ${histSpec.entries.length} 历史）`);
check("React 版曲线条数 ≥ 单文件版", reactCurveCount >= singleCanvasCount,
  `单文件版 ${singleCanvasCount}，React 版 ${reactCurveCount}`
  + " —— 曲线是答辩现场最直观的展示，缺一条就是缺一个说服点");

console.log();
console.log("=".repeat(66));
if (fails.length) {
  console.log(`❌ ${fails.length} 项失败 / 共 ${passes + fails.length} 项`);
  for (const f of fails) console.log(`   · ${f}`);
  process.exit(1);
}
console.log(`✅ 全部 ${passes} 项通过`);
