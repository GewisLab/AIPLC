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
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";
import { MicButton } from "./MicButton.jsx";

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

function VerificationBadge({ overall }) {
  const map = {
    passed: { tone: "ok", text: "校验通过" },
    warning: { tone: "warn", text: "存在警告" },
    failed: { tone: "bad", text: "校验未通过" },
  };
  const m = map[overall] ?? map.failed;
  return <Pill tone={m.tone}>{m.text}</Pill>;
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

  // ---- 多品牌程序生成 + 证据化校验（validator 包）----
  const [models, setModels] = useState({ plc: [], robot: [] });
  const [rvPlc, setRvPlc] = useState("mitsubishi_fx5u");
  const [rvRobot, setRvRobot] = useState("abb_irb2600");
  const [rv, setRv] = useState(null);
  const [rvBusy, setRvBusy] = useState(false);
  const [rvError, setRvError] = useState("");
  // 影响校验结果的工艺参数（默认 500g / 15mm / 200mm/s）
  const [rvPayload, setRvPayload] = useState(500);
  const [rvLift, setRvLift] = useState(15);
  const [rvSpeed, setRvSpeed] = useState(200);

  const plcModels = caps?.plc_models ?? [];
  const robotModels = caps?.robot_models ?? [];
  // 工艺动作与安全范围（2026-10-23 补 —— 单文件版有，React 版第一版漏了）
  const actions = caps?.actions ?? [];
  const safetyRules = caps?.safety_rules ?? [];

  // 组件卸载时停掉轮询 —— 否则切页签后定时器还在跑，白白打后端
  useEffect(() => () => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  // 拉取品牌矩阵：下拉框与后端 validator 注册表自动同步
  useEffect(() => {
    api.models().then(setModels).catch(() => {});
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
   */
  function startParsePoll(q) {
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
        const d = await api.agentParseResult(q);
        if (d.ready) {
          clearInterval(pollRef.current);
          pollRef.current = null;
          setAiParse(d);
        }
      } catch {
        /* 轮询失败忽略 —— 后台结果拿不到不影响关键词结果可用 */
      }
    }, 500);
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

  /**
   * 多品牌程序生成 + 证据化校验。
   * 调用 /api/agent/render-validate 一次拿到 (PLC, 机器人) 两端程序 + 结构化报告，
   * 不再只显示「通过」两字，而是逐项明细表。
   */
  async function runValidation() {
    if (!text.trim()) return;
    setRvBusy(true);
    setRvError("");
    setRv(null);
    try {
      const r = await api.agentRenderValidate(
        rvPlc, rvRobot, text.trim(), rvPayload, rvLift, rvSpeed
      );
      if (!r.ok) throw new Error(r.error || "生成失败");
      setRv(r);
    } catch (e) {
      // 【识别不到 ≠ 生成失败】
      // 后端返回 recognized:false 表示「没认出工艺动作」，此时它没有渲染任何程序。
      // 原先一律显示「校验失败」，会让人以为是校验器出问题（以为程序生成了但没过检）。
      // 现在分开口径：认不出就直说认不出，且明确指出没有生成程序。
      if (e.payload?.recognized === false) {
        // 后端 error 已含完整说明（含支持动作列表），直接用，不重复拼接
        setRvError(e.payload?.error ?? "未能识别到工艺动作，未生成任何程序。");
      } else {
        setRvError(`校验失败：${e.message}`);
      }
    } finally {
      setRvBusy(false);
    }
  }

  const prog = result?.program ?? {};
  // 关键词、大模型都没认出来 → 诚实展示「识别不到」，不渲染空程序
  const isUnknown = result?.parsed?.action === "unknown";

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
        {/* 语音填写工序描述：识别结果只填入输入框，不自动生成。
            工序描述里带数字（直径 100mm、速度 50mm/s），
            语音最容易把「100」听成「一百」或漏掉单位，
            所以必须先让人看一眼再按「生成程序」。 */}
        <MicButton onText={(t) => setText(t)} />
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
              <span className="val" style={{ color: isUnknown ? "var(--crit)" : (result.validation?.passed ? "var(--ok)" : "var(--crit)") }}>
                {isUnknown ? "未生成" : (result.validation?.passed ? "通过" : "拦截")}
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

          {/* 识别不到：诚实说明，绝不硬塞「移动」假动作；auto 模式下大模型可能后台纠正 */}
          {isUnknown ? (
            <div className="card" style={{ marginTop: 12, borderColor: "var(--crit)", background: "var(--bg-card-hi)" }}>
              <p style={{ margin: 0, fontWeight: 600, color: "var(--crit)" }}>
                未能识别到工艺动作
              </p>
              <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
                {result.parsed?.hint ?? "请使用更明确的工序描述。"}
              </p>
              {result.parsed?.ai_pending ? (
                <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
                  关键词未匹配，大模型正在后台尝试理解（最长约 15 秒）…
                </p>
              ) : (
                <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
                  未生成任何程序，也不会自动执行。
                </p>
              )}
            </div>
          ) : (
            <>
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
          )}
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
              <tr><th>动作</th><th>说明</th><th>参数区间</th></tr>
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
                <tr><th>规则</th><th>说明</th><th>级别</th></tr>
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

      {/* ===== 多品牌程序生成 + 证据化校验（validator 包）===== */}
      <h2 style={{ marginTop: 18 }}>多品牌程序生成 + 证据化校验</h2>
      <p className="muted" style={{ margin: "0 0 10px", fontSize: 12.5 }}>
        选定 PLC 与机器人型号，一键生成两端程序并做证据化结构校验——每条检查项都给出
        通过/未通过、细节与修复建议，而非仅「通过」两字。下拉框与后端 validator 注册表自动同步。
      </p>

      <div className="btn-row" style={{ alignItems: "flex-end" }}>
        <div className="field">
          <label>PLC 型号（{models.plc.length} 款）</label>
          <select value={rvPlc} onChange={(e) => setRvPlc(e.target.value)}>
            {models.plc.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}（覆盖 {m.coverage} 条指令）
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label>机器人型号（{models.robot.length} 款）</label>
          <select value={rvRobot} onChange={(e) => setRvRobot(e.target.value)}>
            {models.robot.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}（覆盖 {m.coverage} 条指令）
              </option>
            ))}
          </select>
        </div>
        <div className="field" style={{ width: 96 }}>
          <label>负载 g</label>
          <input
            type="number"
            value={rvPayload}
            onChange={(e) => setRvPayload(Number(e.target.value) || 0)}
          />
        </div>
        <div className="field" style={{ width: 96 }}>
          <label>提升 mm</label>
          <input
            type="number"
            value={rvLift}
            onChange={(e) => setRvLift(Number(e.target.value) || 0)}
          />
        </div>
        <div className="field" style={{ width: 96 }}>
          <label>速度 mm/s</label>
          <input
            type="number"
            value={rvSpeed}
            onChange={(e) => setRvSpeed(Number(e.target.value) || 0)}
          />
        </div>
        <button className="primary" onClick={runValidation} disabled={rvBusy}>
          {rvBusy ? "生成并校验中…" : "生成并校验"}
        </button>
      </div>

      {rvError ? (
        <p className="err" style={{ marginTop: 10 }}>{rvError}</p>
      ) : null}

      {rv ? (
        <div style={{ marginTop: 14 }}>
          {/* 本次解析出的工艺 —— 直接摆在最上面。
              没有这一行，用户看不出「换了命令到底是换了工艺，还是又生成了一遍搬运」。 */}
          <div className="card" style={{ background: "var(--bg-card-hi)" }}>
            <div className="btn-row" style={{ justifyContent: "space-between" }}>
              <b>
                本次工艺：{rv.action_name ?? "—"}
                <span className="muted" style={{ fontSize: 12, marginLeft: 8 }}>
                  {rv.action ?? ""}
                </span>
              </b>
              {rv.recipe ? (
                <span className="tag">工艺号 {rv.recipe.code}　{rv.recipe.name}</span>
              ) : null}
            </div>
            {rv.recipe?.words?.length ? (
              <div className="btn-row" style={{ marginTop: 8, flexWrap: "wrap" }}>
                {(rv.recipe.words ?? []).map((w) => (
                  <span key={w.name} className="tag">
                    {w.label} = {String(w.value)}
                    {w.unit && w.unit !== "号" ? ` ${w.unit}` : ""}
                  </span>
                ))}
              </div>
            ) : null}
          </div>

          {[["plc", rv.plc], ["robot", rv.robot]].map(([cat, side]) => (
            <div key={cat} className="card" style={{ marginTop: 12, background: "var(--bg-card-hi)" }}>
              <div className="btn-row" style={{ justifyContent: "space-between" }}>
                <b>{side.name}</b>
                <VerificationBadge overall={side.report.overall} />
              </div>
              <p className="muted" style={{ margin: "4px 0 0", fontSize: 12 }}>
                {cat === "plc" ? "PLC" : "机器人"}程序 · 校验
                {" "}{side.report.passed_count}/
                {side.report.passed_count + side.report.failed_count} 项通过
              </p>

              <div className="scroll" style={{ maxHeight: 280, marginTop: 10 }}>
                <table>
                  <thead>
                    <tr>
                      <th>校验项</th>
                      <th>结果</th>
                      <th>细节</th>
                      <th>修复建议</th>
                    </tr>
                  </thead>
                  <tbody>
                    {side.report.items.map((it, i) => (
                      <tr key={i}>
                        <td><b>{it.item}</b></td>
                        <td>
                          <Pill tone={it.passed ? "ok" : (it.severity === "warn" ? "warn" : "bad")}>
                            {it.passed ? "通过" : (it.severity === "warn" ? "警告" : "未通过")}
                          </Pill>
                        </td>
                        <td className="muted" style={{ fontSize: 12 }}>{it.detail}</td>
                        <td className="muted" style={{ fontSize: 12 }}>{it.suggestion ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <CodeBlock
                title={`程序代码（${side.name}）`}
                lines={side.code ? side.code.split("\n") : []}
              />
              {side.dat ? (
                <CodeBlock title={`数据表（${side.name} · .DAT）`} lines={side.dat.split("\n")} />
              ) : null}
            </div>
          ))}
        </div>
      ) : null}
    </Panel>
  );
}
