/**
 * 前端读取字段 ↔ 后端实际返回字段 的对账（2026-10-23 新增）
 *
 * 【为什么需要这个】
 * 我把单文件版移植到 React 版时，**凭想象给后端字段编了名字**：
 *   前端读 motion.vel_a1 / motion.acc_a1 / motion.bound
 *   后端实际是 motion.speeds[] / motion.accels[] / （没有 bound）
 * ⇒ 接口 200、数据齐全、页面不报错，但速度与加速度整列显示 `--`。
 * ⇒ **用户是在页面上看出来的，不是任何检查报出来的。**
 * 这是「只查代码不查产出」的第五次变种，但这次更隐蔽：
 * 前面几次是「功能没做」，这次是「**做了但接错了线**」。
 *
 * 【为什么能机器化】
 * 后端 `/api/data/latest` 返回固定结构（见 data_service._empty_frame），
 * 只要把它抓下来当「权威字段表」，就能扫前端源码里所有
 * `latest?.X` / `latest.X` / `data.X` 形式的读取，逐个核对。
 *
 * 【判定规则】
 * ① 顶层字段：`latest.<name>` 必须在顶层白名单里
 * ② 嵌套字段：`motion.<name>` / `sensors.<name>` 必须在对应子表里
 * ③ 动态键（模板字符串拼出来的，如 obj[`k${i}`]）**跳过**——
 *    静态分析判不了，但会打印出来提醒人工确认
 *
 * 用法：先起后端，再跑
 *   node tools/check_field_contract.js
 */

import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { readFileSync, readdirSync, existsSync } from "node:fs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..");
const WEB_SRC = join(ROOT, "web", "src");
const BASE = process.env.AIPLPC_BASE || "http://127.0.0.1:8000";

let fails = 0;
let passes = 0;
function check(name, ok, detail = "") {
  if (ok) { passes++; console.log(`  ✅ ${name}`); }
  else { fails++; console.log(`  ❌ ${name}${detail ? "\n      " + detail : ""}`); }
}

// ---- 抓后端权威结构 ----
console.log("=".repeat(68));
console.log("前端字段 ↔ 后端返回 · 对账");
console.log("=".repeat(68));

let frame;
try {
  const r = await fetch(`${BASE}/api/data/latest`);
  frame = await r.json();
} catch (e) {
  console.error(`\n❌ 连不上后端（${BASE}）：${e.message}`);
  console.error("   请先启动后端再跑本工具。");
  process.exit(2);
}
const TOP = new Set(Object.keys(frame));
const SUB = {
  motion: new Set(Object.keys(frame.motion ?? {})),
  sensors: new Set(Object.keys(frame.sensors ?? {})),
  joints: new Set(Object.keys(frame.joints ?? {})),
  alarm: new Set(Object.keys(frame.alarm ?? {})),
};
console.log(`\n后端顶层字段（${TOP.size}）：${[...TOP].join(", ")}`);
for (const [k, v] of Object.entries(SUB)) {
  if (v.size) console.log(`  ${k} 子字段（${v.size}）：${[...v].join(", ")}`);
}

// ---- 读前端源码（esbuild 剥注释）----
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
  ...listFiles(join(WEB_SRC, "components"), [".jsx", ".js"]),
];

const sources = [];
for (const f of files) {
  const src = readFileSync(f, "utf8");
  if (f.endsWith(".css")) continue;
  try {
    const { code } = await transform(src, {
      loader: f.endsWith(".jsx") ? "jsx" : "js",
      format: "esm",
      legalComments: "none",
      charset: "utf8",
      jsx: "preserve",
    });
    sources.push({ f, code });
  } catch {
    // ⚠️ 剥不掉注释时不能做「字段存在性」断言（注释里的字段名会污染），
    //    所以宁可报错也不要给不可信的结论。
    console.error(`\n❌ esbuild 转换失败：${f}`);
    process.exit(2);
  }
}

// ---- 扫「latest.<field>」形式的读取 ----
console.log("\n【A】latest.<字段> 读取是否都在后端返回里");
/** @type {Map<string,string[]>} 字段 → 出现位置 */
const bad = new Map();
for (const { f, code } of sources) {
  const rel = f.replace(ROOT + "\\", "").replace(ROOT + "/", "");
  // latest?.x / latest.x  —— 注意排除 latest?.x?.y（那算 x 的子字段）
  for (const m of code.matchAll(/\blatest\s*\??\.\s*([A-Za-z_$][A-Za-z0-9_$]*)/g)) {
    const name = m[1];
    // 常见 JS 内置/无关名，排除
    if (["length", "map", "filter", "join", "slice", "toFixed", "reduce"].includes(name)) continue;
    if (TOP.has(name)) continue;
    const line = code.slice(0, m.index).split("\n").length;
    if (!bad.has(name)) bad.set(name, []);
    bad.get(name).push(`${rel}:${line}`);
  }
}

if (bad.size === 0) {
  check("所有 latest.<字段> 读取都存在于后端返回", true);
} else {
  check("所有 latest.<字段> 读取都存在于后端返回", false,
    [...bad.entries()].map(([k, v]) => `${k}  ← ${v.slice(0, 2).join(", ")}`).join("\n      "));
}

// ---- 扫嵌套读取 motion.<field> / sensors.<field> ----
console.log("\n【B】嵌套对象字段读取核对");
for (const [objName, allowed] of Object.entries(SUB)) {
  if (!allowed.size) continue;
  const wrong = new Map();
  // 只在该组件里确实拿到了 motion/sensors 变量时才查
  for (const { f, code } of sources) {
    const rel = f.replace(ROOT + "\\", "").replace(ROOT + "/", "");
    const declaresVar = new RegExp(`\\b(?:const|let|var)\\s+${objName}\\s*=`).test(code)
      || new RegExp(`\\b${objName}\\s*=\\s*\\w+`).test(code)
      || new RegExp(`\\{[^}]*\\b${objName}\\b[^}]*\\}\\s*=`).test(code);
    if (!declaresVar) continue;
    for (const m of code.matchAll(
      new RegExp(`\\b${objName}\\s*\\??\\.\\s*([A-Za-z_$][A-Za-z0-9_$]*)`, "g"))) {
      const name = m[1];
      if (["length", "map", "filter", "join", "slice", "toFixed", "reduce", "some", "includes"].includes(name)) continue;
      if (allowed.has(name)) continue;
      const line = code.slice(0, m.index).split("\n").length;
      if (!wrong.has(name)) wrong.set(name, []);
      wrong.get(name).push(`${rel}:${line}`);
    }
  }
  const label = `${objName}.<字段>`;
  if (wrong.size === 0) {
    check(`${label} 读取都存在于后端返回`, true);
  } else {
    check(`${label} 读取都存在于后端返回`, false,
      [...wrong.entries()].map(([k, v]) => `${k}  ← ${v.slice(0, 2).join(", ")}`).join("\n      "));
  }
}

// ---- 列出动态键读取（静态判不了，提醒人工确认）----
console.log("\n【C】动态键读取（静态判不了，需人工确认）");
const dyn = [];
for (const { f, code } of sources) {
  const rel = f.replace(ROOT + "\\", "").replace(ROOT + "/", "");
  for (const m of code.matchAll(/\b(\w+)\s*\??\.\s*\[`([^`]+)`\]/g)) {
    const line = code.slice(0, m.index).split("\n").length;
    dyn.push(`${rel}:${line}  ${m[1]}[\\\`${m[2]}\\\`]`);
  }
}
if (dyn.length === 0) console.log("  （无）");
else {
  console.log(`  ${dyn.length} 处（逐一确认拼出来的键在后端返回里）：`);
  for (const d of dyn) console.log(`    ${d}`);
}

console.log();
console.log("=".repeat(68));
if (fails) {
  console.log(`❌ ${fails} 项失败 / 共 ${passes + fails} 项`);
  console.log("   修法：把字段名改成后端实际返回的那个（见上方对照）。");
  process.exit(1);
}
console.log(`✅ 全部 ${passes} 项通过`);