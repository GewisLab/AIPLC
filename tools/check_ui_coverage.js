/**
 * React 前端必备产出清单检查（2026-10-23）
 *
 * 【为什么改造】
 * 原版是「单文件版 ↔ React 版」逐个 id 对照，基准是 `web/templates/index.html`
 * 里的 130+ 个 id。单文件版已删除 ⇒ 基准不存在 ⇒ 工具失去意义。
 * 但它里面的**清单本身**有价值 —— 那是我用「端点覆盖 ≠ 功能覆盖」
 * 换来的教训固化下来的：光有接口不代表页面上有东西。
 * ⇒ 改造：基准从「单文件版有什么」换成「**答辩必须有的东西**」。
 *
 * 【基准的来源：官方要求 + 已确认的口径】
 * 不是「单文件版有的」这种被动对照，而是「答辩现场评委要看」的主动清单。
 * 少一条就是现场少一个说服点：
 *   · 三类核心数据的数据性质（官方要求说明实测/建模/推算）
 *   · 6 条曲线（实测波动必须看得见）
 *   · 官方三大硬指标（≤100ms / ≤200ms / ≥10Hz）的现场自证
 *   · 官方「存储 ≥7 天」的自证
 *
 * 【与另一工具的分工】
 * 这里管「**有没有实现**」（源码里有标记）；
 * `check_react_visible.js` 管「**有没有显示出来**」（真实浏览器读页面文字）。
 * 两层都要有 —— 源码有标记不等于页面上看得到。
 */

import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..");
const WEB_SRC = join(ROOT, "web", "src");

let fails = 0;
let passes = 0;
function check(name, ok, detail = "") {
  if (ok) { passes++; console.log(`  ✅ ${name}`); }
  else { fails++; console.log(`  ❌ ${name}${detail ? " —— " + detail : ""}`); }
}

console.log("=".repeat(68));
console.log("React 前端必备产出清单检查");
console.log("=".repeat(68));

// ---- 读全部 React 源码（esbuild 剥注释）----
const { transform } = await import(
  pathToFileURL(join(ROOT, "web", "node_modules", "esbuild", "lib", "main.js")).href
);

function listFiles(dir, exts) {
  const out = [];
  if (!existsSync(dir)) return out;
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    let st;
    try { st = readFileSync(p); } catch { out.push(...listFiles(p, exts)); continue; }
    if (exts.some((e) => name.endsWith(e))) out.push(p);
  }
  return out;
}

const files = [
  join(WEB_SRC, "App.jsx"),
  join(WEB_SRC, "api.js"),
  join(WEB_SRC, "styles.css"),
  ...listFiles(join(WEB_SRC, "components"), [".jsx", ".js"]),
];

const sources = [];
for (const f of files) {
  const src = readFileSync(f, "utf8");
  if (f.endsWith(".css")) { sources.push({ f, code: src }); continue; }
  try {
    const { code } = await transform(src, {
      loader: f.endsWith(".jsx") ? "jsx" : "js",
      format: "esm",
      legalComments: "none",   // 注释不保留 → 注释里的名字骗不过断言
      // ⚠️ 这两个参数都必须显式给，否则行为不是我们以为的那样：
      //   charset:"utf8" —— 默认是 ascii，中文被转成 \uXXXX 转义，
      //     于是 `code.includes("支持型号")` 恒为 false
      //     （我在这个坑上栽了第四次：以为"文件里有"就等于"产物里有"）。
      //   jsx:"preserve" —— 默认就是 preserve，JSX **原样保留**，
      //     不会变成 createElement("X")。所以提 JSX 标签名时
      //     必须扫 `<Xxx />` 语法本身，别去找 createElement。
      charset: "utf8",
      jsx: "preserve",
    });
    sources.push({ f, code });
  } catch { sources.push({ f, code: src }); }
}
const all = sources.map((s) => s.code).join("\n");

/** 在源码里找同时含这些标记的文件 */
function find(...markers) {
  return sources.filter((s) => markers.every((m) => s.code.includes(m))).map((s) => s.f);
}

/**
 * App.jsx 里「用到了哪些组件」。
 *
 * 【踩过的坑 —— 与之前「画布数量」那个同源】
 * 我最初用 `/<\s*([A-Z]\w*)/` 扫 JSX 标签，结果 16 个组件全报「未挂载」。
 * 根因：esbuild 的 `transform()` **默认 `jsx: "preserve"`** ——
 * 它只剥注释，**不改写 JSX**，所以 `<ChartPanel />` 在输出里仍是原样，
 * 而 `transform` 不会把它变成 `createElement("ChartPanel")`。
 * （我以为会变，于是去 createElement 里找，自然找不到。）
 * ⇒ 解法：**两处都认** ——
 *   ① import 的绑定名（`import { ChartPanel } from ...`）
 *   ② JSX 标签名（`<ChartPanel />`）
 */
function componentsUsedInApp() {
  const app = sources.find((s) => s.f.endsWith("App.jsx"));
  if (!app) return new Set();
  const used = new Set();
  // ① import { X } from "..." —— 抓绑定名
  const reImp = /import\s*\{([^}]*)\}\s*from/g;
  let m;
  while ((m = reImp.exec(app.code)) !== null) {
    for (const part of m[1].split(",")) {
      const name = part.trim().split(/\s+as\s+/).pop().trim();
      if (name) used.add(name);
    }
  }
  // ② <Xxx /> —— 抓 JSX 标签名（首字母大写 = 组件）
  const reTag = /<\s*([A-Z][A-Za-z0-9_]*)/g;
  while ((m = reTag.exec(app.code)) !== null) used.add(m[1]);
  return used;
}

// ============================================================
console.log("\n【A】六条曲线（实测数据波动必须看得见）");
check("实时曲线组件存在", find("SparkChart").length > 0,
  "React 版没有任何画图实现");
check("历史曲线组件存在", find("HistoryChart").length > 0);
check("canvas 元素在用", all.includes("canvas"));
check("2D 绘图上下文", all.includes("getContext"));
check("历史曲线有报警区间标注", all.includes("alarm_worst"),
  "评委问「能识别故障吗」时要能指着曲线上那段红底回答");

// 曲线规格表：4 实时 + 2 历史
// ⚠️ 必须从**条目**判定，不能查「字段名在文件里出现过」——
//    注释掉规格表里一行后，字段名在 push() 调用里仍出现 ⇒ 假绿。
//    （本项目已经吃过一次这个亏，见长期记忆。）
async function specEntries(file, constName) {
  const src = readFileSync(file, "utf8");
  const m = src.match(new RegExp(
    `const\\s+${constName}\\s*=\\s*(\\[[\\s\\S]*?\\])\\s*;`));
  if (!m) return [];
  try {
    const { code } = await transform(`export default ${m[1]}`, {
      loader: "js", format: "esm", legalComments: "none",
      charset: "utf8",   // 同上：默认 ascii 会把中文转成 \uXXXX
    });
    const s = code.indexOf("["), e = code.lastIndexOf("]");
    if (s < 0 || e < s) return [];
    const parsed = new Function(`return ${code.slice(s, e + 1)}`)();
    return Array.isArray(parsed) ? parsed : [];
  } catch { return []; }
}

const chartPanel = join(WEB_SRC, "components", "ChartPanel.jsx");
const live = existsSync(chartPanel) ? await specEntries(chartPanel, "LIVE_CHARTS") : [];
const hist = existsSync(chartPanel) ? await specEntries(chartPanel, "HIST_CHARTS") : [];
check("实时曲线 4 条", live.length === 4, `实际 ${live.length} 条`);
check("历史曲线 2 条", hist.length === 2, `实际 ${hist.length} 条`);
for (const f of ["temp_1", "voltage_1", "current_1", "load_rate"]) {
  check(`  实时曲线含 ${f}`, live.some((e) => e.field === f),
    "规格表缺这一条 ⇒ 该信号没有曲线");
}
for (const f of ["temp", "curr"]) {
  check(`  历史曲线含 ${f}`, hist.some((e) => e.field === f));
}

// ---- 每条曲线卡片上的数值/徽标/说明/进度条 ----
// 【为什么单独查这四项】曲线卡片不止 canvas —— 我第一版只搬了 canvas，
// 结果页面「光有曲线没有数值」，是用户发现的。
check("曲线卡片显示当前数值", all.includes("toFixed(c.digits)"),
  "只画曲线没有数值 —— 评委读不出当前值");
check("曲线卡片有等级徽标", all.includes("紧急 ≥"),
  "单文件版有等级徽标，缺了就看不出是否越限");
check("曲线卡片有寄存器说明", all.includes("HR 100~101"),
  "单文件版有「HR 100~101 · REAL · 只读」，缺了评委不知道数据从哪来");
check("负载率有进度条", all.includes("loadBarTone"),
  "单文件版有进度条分档（80%/92%）");

// ============================================================
console.log("\n【B】官方要求的数据自证");
check("数据性质说明卡片", find("CoreDataPanel").length > 0,
  "官方要求说明哪部分实测、哪部分建模 —— 答辩要命的一张表");
check("  三类性质都有",
  ["实测回传", "物理建模", "动力学推算"].every((k) => all.includes(k)));
check("  官方要求原文展示", all.includes("官方要求"));
check("性能指标卡片", find("PerfPanel").length > 0,
  "官方三大硬指标（≤100ms/≤200ms/≥10Hz）的现场自证入口");
check("  指令下发耗时", all.includes("指令下发耗时"));
check("  状态回传耗时", all.includes("状态回传耗时"));
check("  采集频率", all.includes("采集频率"));
check("存储状态卡片", all.includes("存储状态"),
  "官方「存储时长 ≥7 天」的自证");
for (const k of ["retention_days", "total_records", "oldest_text",
                 "newest_text", "sample_rate_hz", "dropped",
                 "alarm_distribution", "actual_span_days"]) {
  check(`  存储状态含 ${k}`, all.includes(k),
    "官方要求 ≥7 天，这些字段是自证材料");
}

// ============================================================
console.log("\n【C】其他官方指标自证");
check("物料信号显示", all.includes("material_arrived"),
  "料流工艺链条的一环（物料到位 → 夹爪 → 搬运）");
check("Agent 支持型号展示", all.includes("支持型号"),
  "官方「≥1款PLC+≥1款机器人指令集」的可视化自证");
check("  工艺动作与安全范围", all.includes("工艺动作与安全范围"));
check("  安全规则表", all.includes("安全规则"));
check("知识条目数展示", all.includes("requirement"),
  "官方「≥20 条工业知识条目」");
check("设备档案数展示", all.includes("min_required"),
  "官方「并发设备 ≥3 台」");

// ============================================================
console.log("\n【D】全部面板都挂在页签上（组件存在 ≠ 用户能访问）");
const appIds = componentsUsedInApp();
console.log(`  App.jsx 用到的组件：${[...appIds].filter((n) => n.endsWith("Panel") || n.endsWith("Table") || n === "JointMotion").join(", ")}`);
for (const comp of ["DeviceStatus", "JointMotion", "SensorPanel", "ChartPanel",
                    "CoreDataPanel", "AddressTable", "AgentPanel", "KnowledgePanel",
                    "AlarmPanel", "ConsistencyPanel", "DevicePanel", "ControlPanel",
                    "PerfPanel", "CoordinatedPanel", "TrendPanel", "SpeakPanel"]) {
  check(`App.jsx 挂载 ${comp}`, appIds.has(comp),
    "组件建了但没挂到页签上 —— 访问不到");
}

// ============================================================
console.log("\n【E】没有残留的单文件版引用");
const pagePy = readFileSync(join(ROOT, "backend", "app", "api", "page.py"), "utf8");
check("page.py 不再有 single_file_page", !pagePy.includes("single_file_page"));
check("page.py 不再有 /static 挂载", !pagePy.includes("STATIC_DIR"),
  "React 版从 /assets 取构建产物，没有 /static 需求");
check("单文件版文件确已删除",
  !existsSync(join(ROOT, "web", "templates")) &&
  !existsSync(join(ROOT, "web", "static")),
  "web/templates 或 web/static 还残留");

console.log();
console.log("=".repeat(68));
if (fails) {
  console.log(`❌ ${fails} 项失败 / 共 ${passes + fails} 项`);
  process.exit(1);
}
console.log(`✅ 全部 ${passes} 项通过`);
console.log("（页面上「真的能看到」由 tools/check_react_visible.js 用真实浏览器负责）");