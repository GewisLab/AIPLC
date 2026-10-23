/**
 * React 版新功能的浏览器渲染验证（2026-10-23）
 *
 * 【为什么需要这个】
 * 静态检查（构建产物里有关键字、接口能返回 200）都**不能**证明
 * 页面真的渲染对了 —— 组件可能报 JS 错误整页白屏，
 * 或者渲染出「undefined」。现场演示白屏是最致命的。
 *
 * 所以这里用真实浏览器（playwright chromium）打开页面，
 * 逐个点开新页签，断言：
 *   1. 页面**没有 JS 错误**（console error / pageerror）
 *   2. 新页签的**关键内容真的渲染出来了**（不是空面板）
 *   3. 交互真的能触发（点按钮 → 出结果）
 *
 * 用法：先起后端，再跑
 *   node tools/check_react_render.js
 */

import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { mkdirSync, readdirSync, existsSync } from "node:fs";
import { homedir } from "node:os";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..");
const BASE = "http://127.0.0.1:8000";
const SHOT_DIR = join(ROOT, "docs", "screenshots", "react-parity");
mkdirSync(SHOT_DIR, { recursive: true });

/**
 * playwright 是 npx 临时装的（不在项目 node_modules 里），
 * ESM 的 import 也认不了 NODE_PATH ⇒ 扫 npx 缓存找到它的绝对路径再动态导入。
 * 找不到就明确报错，而不是让 import 崩在看不懂的 ERR_MODULE_NOT_FOUND 上。
 */
async function loadPlaywright() {
  const candidates = [];
  // 1) npx 缓存
  const npxRoot = join(homedir(), "AppData", "Local", "npm-cache", "_npx");
  if (existsSync(npxRoot)) {
    for (const d of readdirSync(npxRoot)) {
      const p = join(npxRoot, d, "node_modules", "playwright");
      if (existsSync(p)) candidates.push(p);
    }
  }
  // 2) 项目 node_modules（若以后正式安装了）
  candidates.push(join(ROOT, "web", "node_modules", "playwright"));
  candidates.push(join(ROOT, "node_modules", "playwright"));

  for (const p of candidates) {
    for (const entry of ["index.mjs", "index.js"]) {
      try {
        const mod = await import(pathToFileURL(join(p, entry)).href);
        if (mod.chromium) return mod;
      } catch { /* 试下一个 */ }
    }
  }
  throw new Error(
    "找不到 playwright。请先执行：npx playwright install chromium\n" +
    "候选路径：\n  " + candidates.join("\n  "));
}

const { chromium } = await loadPlaywright();

let fails = 0;
let passes = 0;
function check(name, ok, detail = "") {
  if (ok) {
    passes++;
    console.log(`  ✅ ${name}`);
  } else {
    fails++;
    console.log(`  ❌ {name}${detail ? " —— " + detail : ""}`.replace("{name}", name));
  }
}

console.log("=".repeat(66));
console.log("React 版新功能 · 浏览器渲染验证");
console.log("=".repeat(66));

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });

/** 收集页面里的 JS 错误 —— 白屏/报错都靠这个抓 */
const jsErrors = [];
page.on("pageerror", (e) => jsErrors.push(`pageerror: ${e.message}`));
page.on("console", (m) => {
  if (m.type() === "error") jsErrors.push(`console.error: ${m.text()}`);
});

console.log("\n【A】打开首页");
await page.goto(BASE + "/", { waitUntil: "networkidle" });
await page.waitForTimeout(1200);
check("页面标题正确",
  (await page.title()).includes("AIPLC"),
  await page.title());
check("没有 JS 错误（首屏）", jsErrors.length === 0, jsErrors.join(" | "));
check("页签渲染出来了（11 个）",
  (await page.locator("nav button").count()) === 11,
  `实际 ${await page.locator("nav button").count()} 个`);

/** 点一个页签并等它渲染完 */
async function openTab(label) {
  await page.getByRole("button", { name: label, exact: true }).click();
  await page.waitForTimeout(1500);
}

console.log("\n【B】多设备协同页签");
await openTab("多设备协同");
check("标题渲染出来了",
  (await page.locator("h2").first().innerText()).includes("多设备协同"),
  await page.locator("h2").first().innerText());
check("有「并行下发」按钮",
  (await page.getByRole("button", { name: /并行下发/ }).count()) > 0);
check("没有 JS 错误", jsErrors.length === 0, jsErrors.join(" | "));
await page.screenshot({ path: join(SHOT_DIR, "01-coordinated.png") });

console.log("\n【C】趋势与导出页签");
await openTab("趋势与导出");
const trendBody = await page.locator("section.card").first().innerText();
check("标题渲染出来了", trendBody.includes("历史数据趋势分析"), trendBody.slice(0, 80));
check("有 CSV 导出链接",
  (await page.locator('a[href*="/api/export/csv"]').count()) > 0);
check("有分析方法说明表（后端 /api/trend/methods 拉到了）",
  trendBody.includes("线性回归") || trendBody.includes("分析方法"));
check("没有 JS 错误", jsErrors.length === 0, jsErrors.join(" | "));
await page.screenshot({ path: join(SHOT_DIR, "02-trend.png") });

console.log("\n【D】中文口令页签");
await openTab("中文口令");
const speakBody = await page.locator("section.card").first().innerText();
check("标题渲染出来了", speakBody.includes("中文口令"), speakBody.slice(0, 80));
check("关键词分组渲染出来了（/api/speech-keywords 拉到了）",
  speakBody.includes("系统能听懂的说法"));
check("有口令输入框", (await page.locator('input[placeholder*="例如"]').count()) > 0);
check("没有 JS 错误", jsErrors.length === 0, jsErrors.join(" | "));
await page.screenshot({ path: join(SHOT_DIR, "03-speak.png") });

console.log("\n【E】交互实测：中文口令解析");
await page.locator('input[placeholder*="例如"]').first().fill("现在什么情况");
await page.getByRole("button", { name: /解析并执行/ }).click();
await page.waitForTimeout(4000);
const afterSpeak = await page.locator("section.card").first().innerText();
check("识别结果渲染出来了（有 action 或回复正文）",
  afterSpeak.includes("识别动作") || afterSpeak.includes("当前温度"),
  afterSpeak.slice(0, 120));
check("显示了识别来源（AI 识别 / 关键词兜底）",
  afterSpeak.includes("AI 识别") || afterSpeak.includes("关键词兜底"));
check("没有 JS 错误", jsErrors.length === 0, jsErrors.join(" | "));
await page.screenshot({ path: join(SHOT_DIR, "04-speak-result.png") });

console.log("\n【F】原有页签没被破坏");
for (const label of ["运行监控", "工业智能体", "诊断与报警", "设备联调", "知识服务"]) {
  const before = jsErrors.length;
  await openTab(label);
  const body = await page.locator("section.card").first().innerText();
  check(`${label} 页签有内容`, body.trim().length > 20, `长度 ${body.trim().length}`);
  check(`${label} 无新增 JS 错误`, jsErrors.length === before,
    jsErrors.slice(before).join(" | "));
}

console.log("\n【G】清空报警历史按钮（演示前重置）");
await openTab("诊断与报警");
check("有「清空报警历史」按钮",
  (await page.getByRole("button", { name: "清空报警历史" }).count()) > 0);

console.log("\n【H】全流程结束后的 JS 错误总检查");
check("全程无 JS 错误", jsErrors.length === 0, jsErrors.join(" | "));

await browser.close();

console.log();
console.log("=".repeat(66));
if (fails) {
  console.log(`❌ ${fails} 项失败 / 共 ${passes + fails} 项`);
  process.exit(1);
}
console.log(`✅ 全部 ${passes} 项通过`);
console.log(`截图目录：${SHOT_DIR}`);
