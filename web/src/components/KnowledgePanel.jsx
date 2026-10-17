/**
 * 工业知识库面板 —— 22 条专业知识问答
 *
 * 数据来源：
 *   GET  /api/knowledge        全部条目与分类
 *   POST /api/knowledge/ask    自然语言提问
 *
 * 【为什么要本地知识库 + LLM 兜底】
 * 工业现场的痛点不是「答不上来」，而是「断网时什么都答不上来」。
 * 所以知识条目本地内置（0.1ms 命中），LLM 只在联网时增强表述。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";

export function KnowledgePanel() {
  const [kb, setKb] = useState(null);
  const [q, setQ] = useState("");
  const [answer, setAnswer] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api.knowledge().then(setKb).catch(() => {});
  }, []);

  async function ask() {
    if (!q.trim()) return;
    setBusy(true);
    setError("");
    setAnswer(null);
    try {
      setAnswer(await api.post("/api/knowledge/ask", { text: q.trim(), use_llm: true }));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const entries = kb?.entries ?? [];

  return (
    <Panel
      title="工业知识智能服务"
      right={
        <Pill tone={kb?.meets_requirement ? "ok" : "warn"}>
          {kb?.total ?? 0} 条（要求 ≥{kb?.requirement ?? 20}）
        </Pill>
      }
    >
      <div className="btn-row" style={{ alignItems: "flex-end" }}>
        <div className="field" style={{ flex: 1, minWidth: 240 }}>
          <label>自然语言提问</label>
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && ask()}
            placeholder="例如：电机过载报警怎么排查？"
          />
        </div>
        <button className="primary" onClick={ask} disabled={busy}>
          {busy ? "检索中…" : "提问"}
        </button>
      </div>

      {error ? <p className="err" style={{ marginTop: 10 }}>检索失败：{error}</p> : null}

      {answer ? (
        <div className="card" style={{ marginTop: 12, background: "var(--bg-card-hi)" }}>
          <div className="btn-row" style={{ justifyContent: "space-between" }}>
            <b>{answer.title ?? "匹配结果"}</b>
            <Pill tone={answer.source === "llm" ? "ok" : "hint"}>
              {answer.source === "llm" ? "AI 增强" : "本地命中"}
            </Pill>
          </div>
          <p style={{ whiteSpace: "pre-wrap", marginBottom: 0 }}>{answer.answer ?? answer.content ?? ""}</p>
          {answer.steps?.length ? (
            <ol style={{ margin: "10px 0 0", paddingLeft: 20 }}>
              {answer.steps.map((s, i) => <li key={i}>{s}</li>)}
            </ol>
          ) : null}
        </div>
      ) : null}

      <h2 style={{ marginTop: 18 }}>知识条目分类</h2>
      {kb?.by_category ? (
        <div className="btn-row" style={{ marginBottom: 12 }}>
          {Object.entries(kb.by_category).map(([cat, n]) => (
            <span className="tag" key={cat}>{cat} · {n}</span>
          ))}
        </div>
      ) : null}

      {entries.length ? (
        <div className="scroll">
          <table>
            <thead>
              <tr><th>#</th><th>分类</th><th>条目标题</th></tr>
            </thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.id}>
                  <td className="num mono">{e.id}</td>
                  <td><span className="tag">{e.category}</span></td>
                  <td>{e.title}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty text="知识库加载中…" />
      )}
    </Panel>
  );
}
