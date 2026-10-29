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
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";
import { MicButton } from "./MicButton.jsx";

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
  useEffect(() => () => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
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
   */
  function startAiPoll(question) {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
    let n = 0;
    pollRef.current = setInterval(async () => {
      if (++n > 30) {
        clearInterval(pollRef.current);
        pollRef.current = null;
        return;
      }
      try {
        const d = await api.knowledgeAiResult(question);
        if (d.ready) {
          clearInterval(pollRef.current);
          pollRef.current = null;
          setAiAnswer(d);
        }
      } catch {
        /* 轮询失败忽略 —— 知识库答案已经可用了 */
      }
    }, 500);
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
      // use_llm=true 才会触发后台润色；
      // 但**没检索到条目时后端根本不会启动 AI 任务**（ai_pending=False），
      // 此时再轮询是空转 —— 既浪费 30 次请求，又会让界面显示
      // 「大模型正在后台润色」这句假话。所以按后端 ai_pending 决定是否轮询。
      if (r?.ai_pending) startAiPoll(question);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const entries = kb?.entries ?? [];
  // 【未命中 ≠ 本地命中】后端在没检索到条目时返回 source:"none"、grounded:false。
  // 原先前端把这个也标成「本地命中」，并提示「大模型正在后台润色」——
  // 事实上那时既没有命中条目、也没有启动任何 AI 任务，两句都是假的。
  const notFound = answer?.source === "none" || answer?.grounded === false;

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
        <div className="field" style={{ flex: 1, minWidth: 240 }}>
          <label>自然语言提问</label>
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && ask()}
            placeholder="例如：电机过载报警怎么排查？"
          />
        </div>
        {/* 语音提问：识别结果填进输入框，不自动提交（与口令面板同策略——
            语音识别可能把"过载"听成"过路"，先让人看一眼再检索） */}
        <MicButton onText={(t) => setQ(t)} />
        <button className="primary" onClick={ask} disabled={busy}>
          {busy ? "检索中…" : "提问"}
        </button>
      </div>

      {error ? <p className="err" style={{ marginTop: 10 }}>检索失败：{error}</p> : null}

      {answer ? (
        <div className="card" style={{ marginTop: 12, background: "var(--bg-card-hi)" }}>
          <div className="btn-row" style={{ justifyContent: "space-between" }}>
            <b>{notFound ? "未检索到相关知识条目" : (answer.title ?? "匹配结果")}</b>
            <Pill tone={notFound ? "warn" : answer.source === "llm" ? "ok" : "hint"}>
              {notFound ? "无命中" : answer.source === "llm" ? "AI 增强" : "本地命中"}
            </Pill>
          </div>
          {/* 正文：AI 润色结果优先（aiAnswer.answer），
              没有就用知识库原答案。两者都是纯文本，
              React 默认转义，不会被当 HTML 执行。 */}
          <p style={{ whiteSpace: "pre-wrap", marginBottom: 0 }}>
            {aiAnswer?.answer ?? answer.answer ?? answer.content ?? ""}
          </p>
          {/* 【状态提示要如实】未命中时既无 AI 任务在跑、也不该暗示会变好，
              只提示换说法 / 看下方条目列表。命中且未润色完成才说在润色。 */}
          {notFound ? (
            <p className="muted" style={{ margin: "8px 0 0", fontSize: 12 }}>
              知识库未命中，未调用大模型改写。可换个说法再问，或直接查看下方条目表。
            </p>
          ) : aiAnswer ? (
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
