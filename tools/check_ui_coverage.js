/**
 * 单文件版 ↔ React 版「用户可见元素」全量对照（2026-10-23）
 *
 * 【为什么需要这个工具】
 * 我已经连犯两次「只查端点不查产出」：
 *   1. React 版一条曲线都没画（端点覆盖全绿）
 *   2. 曲线卡片上的**当前数值 / 等级徽标 / 寄存器说明 / 负载率进度条**
 *      全都只有单文件版有，我搬了 canvas 却漏了这四样。
 * ⇒ 光靠"逐个卡片看"会漏。必须**机器化对照**：
 *   把单文件版模板里所有 `id` 与所有 `<h2>` 标题列出来，
 *   逐个问「React 版有没有对应的东西」。
 *
 * 【判定方式】
 * 单文件版每个 id 都在 JS 里被写值（getElementById(...).textContent = ...），
 * 所以 id 列表 ≈ 「页面上会变的元素」清单。
 * 对照规则（按 id 的语义分类）：
 *   - 画布相关（c*）→ React 版要有对应数量的 canvas
 *   - 数值/徽标（temp/volt/curr/loadRate/lv*）→ React 版源码里要出现该 id 或其字段
 *   - 其它 → 只统计数量差，人工确认
 *
 * 【输出】
 * 分三类列出：✅ 有对应 / ❌ 缺失（需处理）/ ❓ 需人工确认
 * 退出码 0 = 没有「明确缺失」，1 = 有缺失。
 */

import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { readdirSync, existsSync } from "node:fs";
import { homedir } from "node:os";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..");
const WEB_SRC = join(ROOT, "web", "src");

// ---- 读单文件版模板：抽出所有 id 与 h2 标题 ----
const tpl = readFileSync(join(ROOT, "web", "templates", "index.html"), "utf8");
const ids = [...tpl.matchAll(/id="([a-zA-Z0-9_]+)"/g)].map((m) => m[1]);
const titles = [...tpl.matchAll(/<h2[^>]*>([^<]*)<\/h2>/g)].map((m) => m[1].trim());
console.log("=".repeat(70));
console.log("单文件版 ↔ React 版 · 用户可见元素全量对照");
console.log("=".repeat(70));
console.log(`单文件版：${ids.length} 个 id，${titles.length} 个卡片标题`);

// ---- 读 React 版全部源码（剥注释后）----
const { transform } = await import(
  pathToFileURL(join(ROOT, "web", "node_modules", "esbuild", "lib", "main.js")).href
);

function listFiles(dir, exts) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    let st;
    try { st = readFileSync(p); } catch { out.push(...listFiles(p, exts)); continue; }
    if (exts.some((e) => name.endsWith(e))) out.push(p);
  }
  return out;
}

const reactFiles = [
  join(WEB_SRC, "App.jsx"),
  join(WEB_SRC, "api.js"),
  join(WEB_SRC, "styles.css"),   // ⚠️ CSS 也要查 —— 样式类名（alarm-bar 等）
                                  //    也是「用户能看到的东西」，
                                  //    只查 JSX 会误报成缺失。
  ...listFiles(join(WEB_SRC, "components"), [".jsx", ".js"]),
];

const reactStrings = new Set();
const reactRaw = [];
for (const f of reactFiles) {
  const src = readFileSync(f, "utf8");
  reactRaw.push(src);
  // CSS 不是 JS，跳过 esbuild 解析
  if (f.endsWith(".css")) {
    reactStrings.add(src);
    continue;
  }
  try {
    const { code } = await transform(src, {
      loader: f.endsWith(".jsx") ? "jsx" : "js",
      format: "esm",
      legalComments: "none",
    });
    for (const m of code.matchAll(/["'`]([^"'`\\]*)["'`]/g)) reactStrings.add(m[1]);
  } catch { /* 解析不了就只用原文 */ }
}
const reactAll = [...reactStrings].join("\n") + "\n" + reactRaw.join("\n");

// ---- 分类判定 ----
/**
 * 每个 id → React 版里的「等价元素关键字」列表。
 * 空数组表示「无法机械判定」⇒ 归入需人工确认。
 */
const EQUIV = {
  // ---- 曲线画布 ----
  cTemp: ["SparkChart", "temp_1"],
  cVolt: ["SparkChart", "voltage_1"],
  cCurr: ["SparkChart", "current_1"],
  cLoad: ["SparkChart", "load_rate"],
  cHistTemp: ["HistoryChart", "temp"],
  cHistCurr: ["HistoryChart", "curr"],
  // ---- 传感器当前数值（← 第一版漏的）----
  temp: ["temp_1"], volt: ["voltage_1"], curr: ["current_1"],
  loadRate: ["load_rate"],
  // ---- 传感器等级徽标（← 第一版漏的）----
  lvTemp: ["temp_1"], lvVolt: ["voltage_1"], lvCurr: ["current_1"],
  // ---- 负载率进度条（← 第一版漏的）----
  loadBar: ["load_rate"],
  // ---- 寄存器说明（← 第一版漏的）----
  //  React 版 ChartPanel 的 reg 字段里有 HR 100~101 之类的文字
  // ---- 数据性质说明卡片（← 第二版漏的）----
  coreGroups: ["CoreDataPanel", "core_data_groups"],
  // ---- 存储状态 8 项（← 第二版漏的）----
  stRetention: ["retention_days"], stRecords: ["total_records"],
  stOldest: ["oldest_text"], stNewest: ["newest_text"],
  stRate: ["sample_rate_hz"], stAlarms: ["alarm_distribution"], stDropped: ["dropped"],
  // ---- 性能指标卡片（← 第二版漏的）----
  cmdMs: ["指令下发耗时"], cmdMsOk: ["指令下发耗时"],
  latMs: ["状态回传耗时"], latMsOk: ["状态回传耗时"],
  hz2: ["采集频率"], hz2Ok: ["采集频率"],
  total: ["total_samples"], errs: ["errors"],
  diagMs: ["异常识别耗时"], alarmTotal: ["alarms_total"], autoStop: ["auto_stops"],
  // ---- 物料信号（← 第二版漏的）----
  mat: ["material_arrived"],
  // ---- 其它已知有对应的 ----
  j1: ["joints"], jointRow: ["JointMotion"], jointMeta: ["JointMotion"],
  vs1: ["JointMotion"], vb1: ["JointMotion"], motionMeta: ["JointMotion"],
  spMax: ["JointMotion"], spSum: ["JointMotion"], acMax: ["JointMotion"],
  alarmBar: ["alarm-bar"], alarmIcon: ["AlarmPanel"], alarmTitle: ["AlarmPanel"],
  alarmSub: ["AlarmPanel"], alarmCount: ["AlarmPanel"], alarmList: ["AlarmPanel"],
  agPlc: ["plcModels"], agRobot: ["robotModels"], agInput: ["AgentPanel"],
  agParse: ["AgentPanel"], agStat: ["agentStats"], agCaps: ["AgentPanel"],
  askInput: ["KnowledgePanel"], ansBox: ["KnowledgePanel"], kbStat: ["knowledgeStats"],
  kbList: ["knowledge"], rb1: ["RANGES"], rb24: ["RANGES"], rb168: ["RANGES"],
  hPoints: ["数据点数", "histStat"], hMs: ["elapsed", "查询耗时"], hSpan: ["actual_span_days"],
  hSize: ["db_size_mb"],
  trendLevel: ["overall_level"], trendGrid: ["items"], trendStat: ["query"],
  trendAlerts: ["alerts"],
  aiBadge: ["aiStatus"],
  speech: ["SpeakPanel"], speechReply: ["SpeakPanel"],
  devList: ["profiles"], devStat: ["count"], devMsg: ["msg"],
  pfName: ["form.name"], pfHost: ["form.host"], pfPort: ["form.port"],
  pfSlave: ["form.slave_id"], pfRole: ["form.role"], pfNote: ["note"],
  swLight: ["indicator_light"], swFan: ["风扇"], periStat: ["peripheral"],
  addrBody: ["AddressTable"],
  histBody: ["history"],
  log: ["log"], ruleList: ["algorithms"],
};

const missing = [];
const ok = [];
const manual = [];

for (const id of ids) {
  const equiv = EQUIV[id];
  if (equiv === undefined) {
    manual.push(id);
    continue;
  }
  const hit = equiv.some((k) => reactAll.includes(k));
  if (hit) ok.push(id);
  else missing.push({ id, equiv });
}

console.log("\n【A】有明确对应（机械判定）");
console.log(`  ✅ ${ok.length} 项`);

console.log("\n【B】❌ 明确缺失");
if (!missing.length) {
  console.log("  （无）");
} else {
  for (const m of missing) {
    console.log(`  ❌ ${m.id}  → 期望 React 版出现: ${m.equiv.join(" / ")}`);
  }
}

console.log("\n【C】❓ 无法机械判定（需人工确认）");
console.log(`  ${manual.length} 个: ${manual.join(", ")}`);

// ---- 卡片标题对照 ----
console.log("\n【D】卡片标题对照");
const missingTitles = [];
for (const t of titles) {
  // 标题里的关键中文词，用于在 React 版里找
  const key = t.replace(/\s*[a-z_0-9]+\s*$/, "").trim();
  if (!key) continue;
  const hit = reactAll.includes(key) || reactAll.includes(t);
  if (!hit) missingTitles.push(t);
}
console.log(`  单文件版 ${titles.length} 个卡片标题，其中 React 版未找到对应文字的 ${missingTitles.length} 个：`);
for (const t of missingTitles) console.log(`    · ${t}`);

console.log();
console.log("=".repeat(70));
if (missing.length) {
  console.log(`❌ ${missing.length} 个明确缺失 + ${missingTitles.length} 个标题待确认`);
  process.exit(1);
}
console.log(`✅ 无明确缺失（但有 ${missingTitles.length} 个标题需人工确认）`);
