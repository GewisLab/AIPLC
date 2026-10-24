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

import { useEffect, useRef, useState } from "react";
import { api, pollWhenVisible } from "../api.js";
import { Empty, Field, Panel, Pill } from "./Panel.jsx";

export function KnowledgePanel() {
  const [kb, setKb] = useState(null);
  const [q, setQ] = useState("");
  const [answer, setAnswer] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // AI 后台润色结果（先返回知识库答案，LLM 好了再替换正文）
  const [aiAnswer, setAiAnswer] = useState(null);
  const pollRef = useRef(null);

  useEffect(() => {
    api.knowledge().then(setKb).catch(() => {});
  }, []);

  // 组件卸载时停掉轮询
  // 【⚠️ pollRef 存的是「停止函数」不是 timer id】
  // 调用它才能同时清掉定时器和 visibilitychange 监听。
  useEffect(() => () => {
    if (pollRef.current) {
      pollRef.current();
      pollRef.current = null;
    }
  }, []);

  /**
   * 轮询后台生成的 AI 答案。
   *
   * 【为什么需要轮询】
   * 知识问答接口**同步只返回知识库答案**（实测 0.1ms，远优于 ≤3 秒指标），
   * 大模型润色是异步的 —— 实测 GLM-4 网络调用波动 0.4~7.9 秒，
   * 若同步等待就无法保证 ≤3 秒指标。
   * 前端用 GET /api/knowledge/ai-result?q=<原问题> 取回润色后的答案。
   *
   * 【为什么要用原问题做 key】
   * 后端比对 last["question"] != question —— 只有原文一致才算命中。
   *
   * 【用 pollWhenVisible 而不是裸 setInterval】
   * 页面切到后台时不再空转请求（答辩切 PPT 的真实场景），
   * 切回来立刻补一次；隐藏期间不消耗 30 次预算。
   */
  function startAiPoll(question) {
    if (pollRef.current) {
      pollRef.current();
      pollRef.current = null;
    }
    pollRef.current = pollWhenVisible(async () => {
      try {
        const d = await api.knowledgeAiResult(question);
        if (d.ready) {
          pollRef.current?.();
          pollRef.current = null;
          setAiAnswer(d);
        }
      } catch {
        /* 轮询失败忽略 —— 知识库答案已经可用了 */
      }
    }, 500, 30);
  }

  async function ask() {
    if (!q.trim()) return;
    setBusy(true);
    setError("");
    setAnswer(null);
    setAiAnswer(null);
    try {
      const question = q.trim();
      const r = await api.post("/api/knowledge/ask", { text: question, use_llm: true });
      setAnswer(r);
      // use_llm=true 才会触发后台润色
      startAiPoll(question);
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
          {kb?.total ?? 0} 条 · 官方 ≥{kb?.requirement ?? 20}
        </Pill>
      }
    >
      <div className="btn-row" style={{ alignItems: "flex-end" }}>
        <Field label="自然语言提问" style={{ flex: 1, minWidth: 240 }}>
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && ask()}
            placeholder="例如：电机过载报警怎么排查？"
          />
        </Field>
        <button className="primary" onClick={ask} disabled={busy}>
          {busy ? "检索中…" : "提问"}
        </button>
      </div>

      {error ? <p className="err" role="alert" style={{ marginTop: 10 }}>检索失败：{error}</p> : null}

      {answer ? (
        <div className="card" style={{ marginTop: 12, background: "var(--bg-card-hi)" }}>
          <div className="btn-row" style={{ justifyContent: "space-between" }}>
            <b>{answer.title ?? "匹配结果"}</b>
            <Pill tone={answer.source === "llm" ? "ok" : "hint"}>
              {answer.source === "llm" ? "AI 增强" : "本地命中"}
            </Pill>
          </div>
          {/* 正文：AI 润色结果优先（aiAnswer.answer），
              没有就用知识库原答案。两者都是纯文本，
              React 默认转义，不会被当 HTML 执行。 */}
          <p style={{ whiteSpace: "pre-wrap", marginBottom: 0 }}>
            {aiAnswer?.answer ?? answer.answer ?? answer.content ?? ""}
          </p>
          {aiAnswer ? (
            <p className="muted" style={{ margin: "8px 0 0", fontSize: 12 }}>
              AI 润色完成（后台 {aiAnswer.elapsed_ms}ms）
            </p>
          ) : (
            <p className="muted" style={{ margin: "8px 0 0", fontSize: 12 }}>
              大模型正在后台润色（最长约 15 秒）…
            </p>
          )}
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
              <tr><th scope="col">#</th><th scope="col">分类</th><th scope="col">条目标题</th></tr>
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
