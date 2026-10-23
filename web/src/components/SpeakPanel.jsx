/**
 * 中文语音口令面板 —— 自然语言交互入口
 *
 * 数据来源：
 *   POST /api/speak            口令 → 解析 → 执行
 *   GET  /api/speech-keywords  系统能听懂的中文说法（给操作员提示）
 *
 * 【为什么这个功能在 React 版里也必须有】
 * 官方 2.2.2 要求「支持语音交互」。虽然本机没有话筒，
 * 但「自然语言 → 设备动作」这条链路本身是可演示的：
 * 说「把机器人停下来」等价于点击「停止机器人」。
 * 现场评委敲一句话就能看到语义理解生效 —— 比看代码有说服力得多。
 *
 * 【安全设计 —— 不能省】
 * 后端识别不出来时**不猜着执行**，直接返回可用说法。
 * 现场误操作的代价是真实的（真机动作），所以前端也原样展示
 * 后端给的「可用说法」，不要自己猜。
 *
 * 【AI 降级要如实显示】
 * source 字段标明这次是 llm（真走了大模型）还是 keyword（关键词兜底）。
 * 答辩时若网络不通会走兜底 —— 面板上明确标注，不假装每次都是 AI。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";

export function SpeakPanel() {
  const [text, setText] = useState("");
  const [reply, setReply] = useState(null);
  const [keywords, setKeywords] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    // ⚠️ 返回结构是 {keywords:[{action, keywords:[...]}]} —— **对象包数组**，
    // 不是裸数组。写 `setKeywords(d)` 会把整个对象塞进 state，
    // 后面 `keywords.length` 就是 undefined（对象没有 length）⇒ 整块不渲染。
    api.get("/api/speech-keywords")
      .then((d) => setKeywords(d?.keywords ?? []))
      .catch(() => {});
  }, []);

  async function send() {
    const t = text.trim();
    if (!t) return;
    setBusy(true);
    setError("");
    setReply(null);
    try {
      setReply(await api.post("/api/speak", { text: t }));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const isLlm = reply?.source === "llm";

  return (
    <Panel
      title="中文口令解析（官方 2.2.2 · 自然语言交互）"
      right={
        reply ? (
          <Pill tone={isLlm ? "ok" : "hint"}>
            {isLlm ? "AI 识别" : "关键词兜底"}
          </Pill>
        ) : (
          <Pill tone="plain">待输入</Pill>
        )
      }
    >
      <div className="btn-row" style={{ alignItems: "flex-end" }}>
        <div className="field" style={{ flex: 1, minWidth: 260 }}>
          <label>说一句话（等价于点按钮）</label>
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && send()}
            placeholder="例如：把机器人停下来 / 夹爪夹紧 / 现在什么情况"
          />
        </div>
        <button className="primary" onClick={send} disabled={busy || !text.trim()}>
          {busy ? "解析中…" : "解析并执行"}
        </button>
      </div>

      {error ? <p className="err" style={{ margin: "10px 0 0" }}>口令发送失败：{error}</p> : null}

      {reply ? (
        <div className="card" style={{ marginTop: 12, background: "var(--bg-card-hi)" }}>
          <div className="btn-row" style={{ justifyContent: "space-between" }}>
            <b>识别动作：{reply.action ?? "—"}</b>
            <span className="muted" style={{ fontSize: 12 }}>
              {isLlm
                ? `AI 识别　置信度 ${reply.confidence ?? "—"}　解析 ${reply.parse_ms ?? "—"}ms`
                : "关键词兜底（大模型未响应）"}
            </span>
          </div>
          {/* 用 textContent 语义（React 默认转义）——
              GLM-4 的输出再恶意也只是纯文本，不会被当 HTML 执行 */}
          <p style={{ whiteSpace: "pre-wrap", margin: "8px 0 0" }}>
            {reply.reply ?? ""}
          </p>
          {reply.elapsed_ms != null ? (
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 12 }}>
              执行耗时 {reply.elapsed_ms} ms
            </p>
          ) : null}
        </div>
      ) : (
        !error && <Empty text="输入一句中文口令并回车，后端会解析成语义动作并执行。" />
      )}

      {keywords?.length ? (
        <>
          <h2 style={{ marginTop: 18 }}>系统能听懂的说法</h2>
          {keywords.map((grp) => (
            <div key={grp.action} style={{ marginBottom: 10 }}>
              <p className="muted" style={{ margin: "0 0 4px", fontSize: 12 }}>
                动作 <b>{grp.action}</b>
              </p>
              <div className="btn-row">
                {(grp.keywords ?? []).map((k, i) => (
                  <span
                    key={i}
                    className="tag"
                    style={{ cursor: "pointer" }}
                    onClick={() => setText(k)}
                    title="点击填入"
                  >
                    {k}
                  </span>
                ))}
              </div>
            </div>
          ))}
          <p className="muted" style={{ margin: 0, fontSize: 12 }}>
            点一下就能填进输入框。识别不出来时后端不会瞎猜执行，
            而是返回这些可用说法 —— 现场误操作代价高，这条不能省。
          </p>
        </>
      ) : null}
    </Panel>
  );
}
