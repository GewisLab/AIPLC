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

import { useState } from "react";
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";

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

  const plcModels = caps?.plc_models ?? [];
  const robotModels = caps?.robot_models ?? [];

  async function run() {
    if (!text.trim()) return;
    setBusy(true);
    setError("");
    try {
      setResult(await api.agentRun(text.trim(), plc, robot));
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
        <div className="field" style={{ flex: 2, minWidth: 260 }}>
          <label>自然语言工序描述</label>
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && run()}
            placeholder="例如：沿直径 100mm 圆形轨迹涂胶，速度 50mm/s"
          />
        </div>
        <div className="field">
          <label>PLC 型号</label>
          <select value={plc} onChange={(e) => setPlc(e.target.value)}>
            {plcModels.map((m) => (
              <option key={m.key} value={m.key}>{m.name}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label>机器人型号</label>
          <select value={robot} onChange={(e) => setRobot(e.target.value)}>
            {robotModels.map((m) => (
              <option key={m.key} value={m.key}>{m.name}</option>
            ))}
          </select>
        </div>
        <button className="primary" onClick={run} disabled={busy}>
          {busy ? "生成中…" : "生成程序"}
        </button>
      </div>

      {error ? <p className="err" style={{ marginTop: 10 }}>生成失败：{error}</p> : null}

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
    </Panel>
  );
}
