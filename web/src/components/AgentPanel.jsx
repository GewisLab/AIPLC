/**
 * 工业智能体面板 —— 自然语言生成 PLC 程序 + 机器人指令
 *
 * 数据来源：
 *   GET  /api/agent/capabilities   支持的 PLC / 机器人 / 工序型号
 *   POST /api/agent/run            自然语言 → 参数 → 校验 → 生成
 *
 * 【为什么保留 use_llm=auto】
 * auto = 关键词立即返回 + 大模型后台增强。现场网络不稳时页面仍能秒回，
 * AI 结果稍后通过轮询补上。工业现场不能因为断网就瘫痪。
 */

import { useEffect, useRef, useState } from "react";
import { api, pollWhenVisible } from "../api.js";
import { Empty, Field, Panel, Pill } from "./Panel.jsx";

function CodeBlock({ title, lines = [] }) {
  if (!lines.length) return null;
  return (
    <div style={{ marginTop: 12 }}>
      <p className="muted" style={{ margin: "0 0 6px", fontSize: 12 }}>{title}</p>
      <pre className="code">
        {lines.map((l, i) => (
          <div key={i}>
            <span className="ln">{String(i + 1).padStart(3, " ")}  </span>
            {l}
          </div>
        ))}
      </pre>
    </div>
  );
}

export function AgentPanel({ caps }) {
  const [text, setText] = useState("搬运500g物料从工位A到工位B，高度提升15mm");
  const [plc, setPlc] = useState("siemens_s7_1200");
  const [robot, setRobot] = useState("abb_irb2600_12_185");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  // AI 后台解析结果（关键词先返回，大模型好了再补上）
  const [aiParse, setAiParse] = useState(null);
  const pollRef = useRef(null);

  const plcModels = caps?.plc_models ?? [];
  const robotModels = caps?.robot_models ?? [];
  // 工艺动作与安全范围（2026-10-23 补 —— 单文件版有，React 版第一版漏了）
  const actions = caps?.actions ?? [];
  const safetyRules = caps?.safety_rules ?? [];

  // 组件卸载时停掉轮询 —— 否则切页签后定时器还在跑，白白打后端
  // 【⚠️ pollRef 存的是「停止函数」不是 timer id】
  // pollWhenVisible 返回的清理函数同时做了两件事：
  //   1. clearInterval 停掉定时器
  //   2. removeEventListener 摘掉 visibilitychange 监听
  // 所以必须调用它本身，不能用 clearInterval —— 否则监听会残留。
  useEffect(() => () => {
    if (pollRef.current) {
      pollRef.current();
      pollRef.current = null;
    }
  }, []);

  /**
   * 轮询后台大模型解析结果。
   *
   * 【为什么需要轮询】
   * use_llm=auto 的语义是「关键词立即返回 + 大模型后台增强」。
   * 后端把后台结果暂存在 _last_parse，前端用
   * GET /api/agent/parse-result?q=<原文> 取回。
   *
   * 【为什么要用原文做 key】
   * 后端比对的是 last["input"] != text —— 只有原文完全一致才算命中。
   * 所以必须传**未经修改的原始输入**，trim 之后也要一致
   * （后端 parse() 里也做了 strip()，这里同样 strip 一次保持对齐）。
   *
   * 【30 次 × 500ms = 15 秒上限】
   * 实测 GLM-4 网络调用波动 0.4~7.9 秒，15 秒足够覆盖；
   * 超时就放弃 —— 不能无限轮询。
   *
   * 【用 pollWhenVisible 而不是裸 setInterval】
   * 页面切到后台时不再空转请求（答辩切 PPT 的真实场景）；
   * 切回来立刻补一次。而且**隐藏期间不消耗 30 次预算** ——
   * 隐藏不是「试了一次没成功」，不该白白吃掉等待大模型的次数。
   */
  function startParsePoll(q) {
    if (pollRef.current) {
      pollRef.current();
      pollRef.current = null;
    }
    pollRef.current = pollWhenVisible(async () => {
      try {
        const d = await api.agentParseResult(q);
        if (d.ready) {
          pollRef.current?.();
          pollRef.current = null;
          setAiParse(d);
        }
      } catch {
        /* 轮询失败忽略 —— 后台结果拿不到不影响关键词结果可用 */
      }
    }, 500, 30);
  }

  async function run() {
    if (!text.trim()) return;
    setBusy(true);
    setError("");
    setResult(null);
    setAiParse(null);
    try {
      const t = text.trim();
      const r = await api.agentRun(t, plc, robot);
      setResult(r);
      // 只有走「关键词先行 + AI 后台」这条路才需要轮询。
      // 后端 source=keyword 且 ai_pending=true 才是这种情况。
      if (r?.parsed?.source === "keyword" && r?.parsed?.ai_pending) {
        startParsePoll(t);
      }
    } catch (e) {
      setError(e.message);
      setResult(null);
    } finally {
      setBusy(false);
    }
  }

  const prog = result?.program ?? {};

  return (
    <Panel
      title="工业控制 AI 智能体"
      right={
        <Pill tone="ok">
          {plcModels.length} PLC · {robotModels.length} 机器人
        </Pill>
      }
    >
      <div className="btn-row" style={{ alignItems: "flex-end" }}>
        <Field label="自然语言工序描述" style={{ flex: 2, minWidth: 260 }}>
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && run()}
            placeholder="例如：沿直径 100mm 圆形轨迹涂胶，速度 50mm/s"
          />
        </Field>
        <Field label="PLC 型号">
          <select value={plc} onChange={(e) => setPlc(e.target.value)}>
            {plcModels.map((m) => (
              <option key={m.key} value={m.key}>{m.name}</option>
            ))}
          </select>
        </Field>
        <Field label="机器人型号">
          <select value={robot} onChange={(e) => setRobot(e.target.value)}>
            {robotModels.map((m) => (
              <option key={m.key} value={m.key}>{m.name}</option>
            ))}
          </select>
        </Field>
        <button className="primary" onClick={run} disabled={busy}>
          {busy ? "生成中…" : "生成程序"}
        </button>
      </div>

      {error ? <p className="err" role="alert" style={{ marginTop: 10 }}>生成失败：{error}</p> : null}

      {result ? (
        <>
          <div className="metrics-row" style={{ marginTop: 14 }}>
            <div className="metric">
              <span className="val">{result.parsed?.action_name ?? "—"}</span>
              <span className="lbl">识别工序</span>
            </div>
            <div className="metric">
              <span className="val" style={{ color: result.validation?.passed ? "var(--ok)" : "var(--crit)" }}>
                {result.validation?.passed ? "通过" : "拦截"}
              </span>
              <span className="lbl">安全校验</span>
            </div>
            <div className="metric">
              <span className="val">{prog.lines ?? 0}</span>
              <span className="lbl">梯形图行数</span>
            </div>
            <div className="metric">
              <span className="val">{(prog.robot_program ?? []).length}</span>
              <span className="lbl">机器人指令数</span>
            </div>
            <div className="metric">
              <span className="val">{result.parsed?.source === "llm" ? "GLM-4" : "关键词"}</span>
              <span className="lbl">解析来源</span>
            </div>
          </div>

          {/* AI 后台解析结果 —— 关键词先返回，这个框稍后被补上 */}
          {aiParse?.result ? (
            <div className="card" style={{ marginTop: 12, background: "var(--bg-card-hi)" }}>
              <div className="btn-row" style={{ justifyContent: "space-between" }}>
                <b>AI 语义理解：{aiParse.result.action_name ?? "—"}</b>
                <span className="muted" style={{ fontSize: 12 }}>
                  后台 {aiParse.elapsed_ms}ms　置信度 {aiParse.result.confidence ?? "—"}
                </span>
              </div>
              <div className="btn-row" style={{ marginTop: 8 }}>
                {Object.entries(aiParse.result.params ?? {}).map(([k, v]) => (
                  <span key={k} className="tag">{k} = {String(v)}</span>
                ))}
              </div>
            </div>
          ) : result?.parsed?.source === "keyword" && result?.parsed?.ai_pending ? (
            <p className="muted" style={{ margin: "10px 0 0", fontSize: 12.5 }}>
              关键词已给出结果，大模型正在后台增强（最长约 15 秒）…
            </p>
          ) : null}

          {result.validation?.violations?.length ? (
            <div style={{ marginTop: 10 }}>
              {result.validation.violations.map((v, i) => (
                <p key={i} className="err" style={{ margin: "2px 0" }}>· {v.message ?? v.code}</p>
              ))}
            </div>
          ) : null}

          <CodeBlock title={`PLC 梯形图 / 指令表（${prog.plc_name ?? plc}）`} lines={prog.ladder} />
          <CodeBlock title={`机器人程序（${prog.robot_name ?? robot} · ${prog.robot_lang ?? ""}）`} lines={prog.robot_program} />
        </>
      ) : (
        !error && <Empty text="输入工序描述后点击「生成程序」。支持机械手更换、物料搬运、直线/圆弧涂胶、焊接等工序。" />
      )}

      {/*
        【🔴 2026-10-23 补 —— 单文件版有，React 版第一版漏了】
        单文件版这个面板底部还有两块：
          「支持型号」      —— PLC / 机器人型号卡（官方指标 1、2 的自证）
          「工艺动作与安全范围」—— 6 个工艺动作 + 每个动作的参数区间 + 安全规则
        漏了的后果：页面只有两个下拉框，看不出「支持几款、每款什么规格、
        支持哪些工序、参数允许多少」—— 官方要求的「≥1款PLC+≥1款机器人指令集」
        就没有可视化的自证材料了。
      */}
      <h2 style={{ marginTop: 18 }}>支持型号</h2>
      <div className="grid">
        {plcModels.map((m) => (
          <div className="col-4" key={m.key}>
            <div className="card" style={{ background: "var(--bg-card-hi)" }}>
              <b>{m.name}</b>
              <p className="muted" style={{ margin: "4px 0 0", fontSize: 12 }}>
                {m.maker} · {m.instructions} 条指令
              </p>
            </div>
          </div>
        ))}
        {robotModels.map((m) => (
          <div className="col-4" key={m.key}>
            <div className="card" style={{ background: "var(--bg-card-hi)" }}>
              <b>{m.name}</b>
              <p className="muted" style={{ margin: "4px 0 0", fontSize: 12 }}>
                {m.axes} 轴 · 负载 {m.payload_kg}kg
                <br />
                重复定位 ±{m.repeatability_mm}mm
              </p>
            </div>
          </div>
        ))}
      </div>

      <h2 style={{ marginTop: 18 }}>工艺动作与安全范围</h2>
      {actions.length ? (
        <div className="scroll" style={{ maxHeight: 260 }}>
          <table>
            <thead>
              <tr><th scope="col">动作</th><th scope="col">说明</th><th scope="col">参数区间</th></tr>
            </thead>
            <tbody>
              {actions.map((a) => (
                <tr key={a.key}>
                  <td><b>{a.name}</b></td>
                  <td className="muted" style={{ fontSize: 12 }}>{a.desc}</td>
                  <td className="muted" style={{ fontSize: 12 }}>
                    {(a.params ?? []).map((p) => (
                      <span key={p.name} style={{ marginRight: 10 }}>
                        {p.label} {p.min}~{p.max}{p.unit}（默认 {p.default}）
                      </span>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>工艺动作加载中…</p>
      )}

      {safetyRules.length ? (
        <>
          <h2 style={{ marginTop: 18 }}>安全规则（越界自动拦截）</h2>
          <div className="scroll" style={{ maxHeight: 200 }}>
            <table>
              <thead>
                <tr><th scope="col">规则</th><th scope="col">说明</th><th scope="col">级别</th></tr>
              </thead>
              <tbody>
                {safetyRules.map((r, i) => (
                  <tr key={r.code ?? i}>
                    <td className="mono" style={{ fontSize: 12 }}>{r.code ?? "—"}</td>
                    <td>{r.desc ?? "—"}</td>
                    <td>
                      <Pill tone={r.level === "CRITICAL" ? "bad"
                        : r.level === "HIGH" ? "warn" : "hint"}>
                        {r.level ?? "—"}
                      </Pill>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
    </Panel>
  );
}
