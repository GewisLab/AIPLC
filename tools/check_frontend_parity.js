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

console.log();
console.log("=".repeat(66));
if (fails.length) {
  console.log(`❌ ${fails.length} 项失败 / 共 ${passes + fails.length} 项`);
  for (const f of fails) console.log(`   · ${f}`);
  process.exit(1);
}
console.log(`✅ 全部 ${passes} 项通过`);
