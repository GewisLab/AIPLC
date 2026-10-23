/**
 * React 版新功能的接口契约验证（2026-10-23）
 *
 * 【要验证什么】
 * React 版新接了 7 个后端端点。字段名如果对不上，
 * 页面不会报错，只会**显示 undefined** —— 现场演示时很难发现。
 * 所以这里逐个调真接口，把 React 版组件里**实际用到的字段**
 * 与后端**真实返回的字段**对照。
 *
 * 【怎么做到「用到哪查哪」】
 * 前端源码里出现的 `it.xxx` / `r.xxx` / `d.xxx` 不好自动对齐，
 * 所以这里改成**手工列出每个组件用到的字段**（写在 CHECKS 里），
 * 再用真接口的返回去验证。字段清单与组件代码一一对应，
 * 组件改了字段这里要同步 —— 漏了会在真接口上暴露。
 *
 * 用法：先起后端，再跑
 *   node tools/check_react_api_contract.js
 */

import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..");
const BASE = "http://127.0.0.1:8000";

/**
 * 每个检查项：
 *   { name, path, method, body, expect: [字段路径...], optional: [字段路径...] }
 * 字段路径支持 "a.b.c" 逐层下钻。
 *
 * ⚠️ 【为什么要额外查「形状」】
 * 2026-10-23 踩坑实录：
 *   /api/speech-keywords 返回的是 `{"keywords":[{action, keywords:[...]}]}`
 *   —— **对象包数组**，不是裸数组。
 *   组件写成 `setKeywords(d)` 后，渲染条件 `keywords?.length`
 *   求值为 undefined（对象没有 length）⇒ 整块关键词区静默不渲染，
 *   而页面**不报任何错**。
 *   只查「字段 keywords 存在」的契约检查**照样通过** ——
 *   因为字段确实存在，只是形状用错了。
 * ⇒ 所以每个带数组的端点都要额外声明 expectArray，
 *   断言「它真的是数组」且「长度 > 0」。
 */
const CHECKS = [
  {
    name: "GET /api/trend —— TrendPanel 用到的字段",
    path: "/api/trend?hours=6&predict_minutes=30",
    // TrendPanel 读了 overall_level / items[] / predict_minutes / query.*
    expect: ["ok", "overall_level", "predict_minutes", "items"],
    // data.ok 为 false 时（历史数据不足）这些字段不存在，属正常
    optional: ["query.points", "query.interval_s", "query.hours", "query.cost_ms"],
  },
  {
    name: "GET /api/trend/methods —— TrendPanel 的方法说明表",
    path: "/api/trend/methods",
    expect: ["methods"],
    expectArray: ["methods"],
  },
  {
    name: "GET /api/speech-keywords —— SpeakPanel 的关键词分组",
    path: "/api/speech-keywords",
    expect: ["keywords"],
    // ⚠️ 关键：keywords 是**对象包数组**里的那个数组
    expectArray: ["keywords"],
    // 分组内每项必须有 action + keywords（组件按 grp.keywords 渲染）
    expectItemFields: { path: "keywords", fields: ["action", "keywords"] },
  },
  {
    name: "GET /api/connection/profiles —— CoordinatedPanel 的设备列表",
    path: "/api/connection/profiles",
    expect: ["profiles"],
    expectArray: ["profiles"],
    expectItemFields: { path: "profiles", fields: ["id", "name"] },
  },
  {
    name: "GET /api/agent/parse-result —— AgentPanel 的轮询契约",
    path: "/api/agent/parse-result?q=__契约检查用__",
    expect: ["ready"],
  },
  {
    name: "GET /api/knowledge/ai-result —— KnowledgePanel 的轮询契约",
    path: "/api/knowledge/ai-result?q=__契约检查用__",
    expect: ["ready"],
  },
  {
    name: "POST /api/speak —— SpeakPanel 的识别结果",
    path: "/api/speak",
    method: "POST",
    body: { text: "现在什么情况" },
    expect: ["ok", "action", "reply", "source"],
    optional: ["confidence", "parse_ms", "elapsed_ms"],
  },
  {
    name: "GET /api/export/csv —— CSV 导出（响应头）",
    path: "/api/export/csv?hours=1",
    raw: true,
    expectHeader: "content-disposition",
  },
];

/** 逐层下钻取字段 */
function pick(obj, path) {
  return path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj);
}

let fails = 0;
let passes = 0;
function check(name, ok, detail = "") {
  if (ok) {
    passes++;
    console.log(`  ✅ ${name}`);
  } else {
    fails++;
    console.log(`  ❌ ${name}${detail ? " —— " + detail : ""}`);
  }
}

console.log("=".repeat(66));
console.log("React 版新功能 · 后端接口契约验证");
console.log("=".repeat(66));

for (const c of CHECKS) {
  console.log(`\n【${c.name}】`);
  try {
    const res = await fetch(BASE + c.path, {
      method: c.method ?? "GET",
      headers: c.body ? { "Content-Type": "application/json" } : undefined,
      body: c.body ? JSON.stringify(c.body) : undefined,
    });

    if (c.expectHeader) {
      const v = res.headers.get(c.expectHeader);
      check(`响应头 ${c.expectHeader} 存在`, !!v, `实际 ${v}`);
      check("是 attachment（浏览器直接下载而非内嵌显示）",
        (v ?? "").includes("attachment"), `实际 ${v}`);
      continue;
    }

    const data = await res.json();
    check(`HTTP ${res.status}`, res.ok, `实际 ${res.status}`);

    for (const p of c.expect ?? []) {
      const v = pick(data, p);
      // ready 是布尔，false 也算「字段存在」—— 用 in 判断而不是真值
      const exists = p.split(".").reduce(
        (o, k) => (o != null && typeof o === "object" && k in o ? o[k] : undefined),
        data,
      );
      check(`字段 ${p} 存在`, exists !== undefined,
        `实际 ${JSON.stringify(v)}`);
    }
    for (const p of c.optional ?? []) {
      const exists = p.split(".").reduce(
        (o, k) => (o != null && typeof o === "object" && k in o ? o[k] : undefined),
        data,
      );
      check(`字段 ${p} 存在（可选）`, exists !== undefined,
        `实际 ${JSON.stringify(pick(data, p))}`);
    }

    // items 是数组时，逐项检查每个元素的关键字段
    if (Array.isArray(data.items) && data.items.length) {
      const it = data.items.find((x) => x.ok) ?? data.items[0];
      const itemFields = ["field", "label", "unit", "current", "min", "max",
                          "avg", "rate_per_min", "r2", "r2_reliable",
                          "direction_cn"];
      const lack = itemFields.filter((f) => !(f in it));
      check("items[] 元素的字段齐全", lack.length === 0,
        `缺: ${lack.join(", ")}`);
    }

    // ---- 形状检查：数组必须真的是数组且非空 ----
    // 【为什么必须查形状】见文件头说明 ——
    // 「对象包数组」写成 setKeywords(d) 时，页面静默不渲染但断言全过。
    for (const p of c.expectArray ?? []) {
      const v = pick(data, p);
      check(`${p} 是数组`, Array.isArray(v),
        `实际类型 ${Array.isArray(v) ? "数组" : typeof v} —— `
        + `组件若直接 setState(${p}) 会拿到对象，length 为 undefined`);
      check(`${p} 非空`, Array.isArray(v) && v.length > 0,
        `长度 ${Array.isArray(v) ? v.length : "N/A"}`);
    }

    // ---- 数组元素的字段检查 ----
    if (c.expectItemFields) {
      const arr = pick(data, c.expectItemFields.path);
      if (Array.isArray(arr) && arr.length) {
        const lack = c.expectItemFields.fields.filter((f) => !(f in arr[0]));
        check(`${c.expectItemFields.path}[] 元素字段齐全`, lack.length === 0,
          `缺: ${lack.join(", ")}`);
        // 嵌套数组也要查（如 keywords[].keywords）
        for (const f of c.expectItemFields.fields) {
          if (Array.isArray(arr[0][f])) {
            check(`${c.expectItemFields.path}[].${f} 是非空数组`,
              arr[0][f].length > 0, `长度 ${arr[0][f].length}`);
          }
        }
      }
    }
  } catch (e) {
    check("请求成功", false, e.message);
  }
}

console.log();
console.log("=".repeat(66));
if (fails) {
  console.log(`❌ ${fails} 项失败 / 共 ${passes + fails} 项`);
  process.exit(1);
}
console.log(`✅ 全部 ${passes} 项通过`);
