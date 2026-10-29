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
import { MicButton } from "./MicButton.jsx";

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
      // 【未识别 ≠ 发送失败】
      // 后端对「没听懂」返回 ok:false + action:"unknown"，
      // 而 api.js 会把 ok:false 统一抛成异常。
      // 原来这里直接显示「口令发送失败：没听懂。可说：…」——
      // 把「语义没认出」说成「接口/网络故障」，现场会误导排查方向
      // （评委看到会以为通讯有问题，实际设备根本没被碰）。
      // 这里把它还原成一条正常的识别结果，由下面的「未识别」分支如实展示。
      if (e.payload?.action === "unknown") {
        setReply(e.payload);
      } else {
        setError(e.message);
      }
    } finally {
      setBusy(false);
    }
  }

  const isLlm = reply?.source === "llm";
  // 【未识别要说成未识别】后端对没听懂返回 action:"unknown"、ok:false。
  // 原先前端无论识别成败都按 source 显示「AI 识别 / 关键词兜底」，
  // 于是「没听懂」被贴上「关键词兜底」的徽章，还放出「识别动作：unknown」——
  // 看起来像系统识别成功、只是名字奇怪。这里单独立一个未识别口径。
  // ⚠️ 只认 action==="unknown"，不能拿 ok===false 当判据：
  //    设备执行失败（Modbus 超时等）也会返回 ok:false 但 action 是真实动作名，
  //    那种情况该显示「识别对了、执行失败」，不是「没听懂」。
  const notUnderstood = reply?.action === "unknown";

  return (
    <Panel
      title="中文口令解析"
      right={
        reply ? (
          notUnderstood ? (
            <Pill tone="warn">未识别</Pill>
          ) : (
            <Pill tone={isLlm ? "ok" : "hint"}>
              {isLlm ? "AI 识别" : "关键词兜底"}
            </Pill>
          )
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
            placeholder="例如：把机器人停下来 / 夹爪夹紧 / 打开指示灯 / 现在什么情况"
          />
        </div>
        {/* 语音输入：识别结果直接填进左边输入框，**不自动执行**。
            现场误识别（把「关风扇」听成「开风扇」）的代价是真实设备动作，
            所以走"先填后确认"—— 由人看一眼再按「解析并执行」。
            这是有意不图省事的设计，不要改成识别完立即调接口。 */}
        <MicButton onText={(t) => setText(t)} />
        <button className="primary" onClick={send} disabled={busy || !text.trim()}>
          {busy ? "解析中…" : "解析并执行"}
        </button>
      </div>

      {error ? <p className="err" style={{ margin: "10px 0 0" }}>口令发送失败：{error}</p> : null}

      {reply ? (
        <div className="card" style={{ marginTop: 12, background: "var(--bg-card-hi)" }}>
          <div className="btn-row" style={{ justifyContent: "space-between" }}>
            <b>{notUnderstood ? "未识别到可执行动作" : `识别动作：${reply.action ?? "—"}`}</b>
            <span className="muted" style={{ fontSize: 12 }}>
              {notUnderstood
                ? "未执行任何设备操作"
                : isLlm
                  ? `AI 识别　置信度 ${reply.confidence ?? "—"}　解析 ${reply.parse_ms ?? "—"}ms`
                  : "关键词兜底（大模型未响应）"}
            </span>
          </div>
          {/* 用 textContent 语义（React 默认转义）——
              GLM-4 的输出再恶意也只是纯文本，不会被当 HTML 执行 */}
          <p style={{ whiteSpace: "pre-wrap", margin: "8px 0 0" }}>
            {reply.reply ?? ""}
          </p>
          {/* 未识别时把「实际走的是哪条解析路径」也说清楚：
              否则断网走关键词、和联网但语义没撞上词表，两种情况的处置完全不同。 */}
          {notUnderstood ? (
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 12 }}>
              解析路径：{isLlm ? "大模型（已调用，返回未识别）" : "关键词表（未命中，未调用大模型或调用失败）"}
            </p>
          ) : null}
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
