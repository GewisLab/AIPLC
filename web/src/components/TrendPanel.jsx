/**
 * 历史趋势分析面板 —— 官方 2.2.4 之2②「支持历史数据的趋势分析」
 *
 * 数据来源：
 *   GET /api/trend           趋势分析结果（含预测值与预警）
 *   GET /api/trend/methods   分析方法说明（答辩用）
 *
 * 【和报警的区别 —— 答辩时要讲清】
 * 报警是「已经出事了」，趋势分析是「快出事了」。
 * 温度 60℃ 不报警，但若每小时升 5℃，再 1 小时就到 65℃——
 * 不预测就只能等设备真过热才反应。
 *
 * 【为什么如实展示「数据异常」而不是隐藏】
 * 后端对「样本全相同（设备停机/传感器冻结）」这种数据返回 ok:false，
 * 因为那不是「趋势稳定」，而是**采集异常**。
 * 把这种结果显示成「稳定」是危险的误导 —— 答辩时如实显示更可信。
 *
 * 【R² 低于 0.6 不报速率预警】
 * 后端只在 R²≥0.6（拟合可信）时才报速率预警，
 * 否则拿一个乱抖的信号算斜率报警只会制造误报。
 * 面板上把这个「不报」的理由明写出来，避免评委误以为漏报。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";

const LEVEL_TONE = { OK: "ok", WARNING: "warn", ERROR: "bad" };
const LEVEL_TEXT = { OK: "正常", WARNING: "有趋势预警", ERROR: "预测值越限" };

const RANGES = [
  { hours: 1, label: "近 1 小时" },
  { hours: 6, label: "近 6 小时" },
  { hours: 24, label: "近 24 小时" },
  { hours: 168, label: "近 7 天" },
];

export function TrendPanel() {
  const [hours, setHours] = useState(6);
  const [predictMinutes, setPredictMinutes] = useState(30);
  const [data, setData] = useState(null);
  const [methods, setMethods] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api.trendMethods().then(setMethods).catch(() => {});
  }, []);

  async function load() {
    setBusy(true);
    setError("");
    try {
      setData(await api.trend(hours, predictMinutes));
    } catch (e) {
      setError(e.message);
      setData(null);
    } finally {
      setBusy(false);
    }
  }

  // 首次进入自动拉一次，别让评委对着空面板
  useEffect(() => { load(); }, []);

  const items = data?.items ?? [];
  const q = data?.query ?? {};
  const overall = data?.overall_level ?? "OK";

  return (
    <Panel
      title="历史数据趋势分析（官方 2.2.4 · 预测未来值）"
      right={
        data ? (
          <Pill tone={LEVEL_TONE[overall] ?? "plain"}>
            {LEVEL_TEXT[overall] ?? overall}
          </Pill>
        ) : (
          <Pill tone="plain">未加载</Pill>
        )
      }
    >
      <div className="btn-row" style={{ alignItems: "flex-end", marginBottom: 12 }}>
        <div className="field">
          <label>时间范围</label>
          <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
            {RANGES.map((r) => (
              <option key={r.hours} value={r.hours}>{r.label}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label>预测未来（分钟）</label>
          <select
            value={predictMinutes}
            onChange={(e) => setPredictMinutes(Number(e.target.value))}
          >
            {[10, 30, 60, 120].map((m) => (
              <option key={m} value={m}>{m} 分钟</option>
            ))}
          </select>
        </div>
        <button className="primary" onClick={load} disabled={busy}>
          {busy ? "分析中…" : "开始分析"}
        </button>
        {/* CSV 导出：直接让浏览器去下载当前时间窗的原始数据。
            用 <a download> 而不是 fetch —— 响应是 attachment，
            走 fetch 只会拿到一段文本，还得自己造 Blob，麻烦且容易漏 BOM。 */}
        <a
          className="btn"
          href={api.exportCsvUrl(hours)}
          download={`samples_${hours}h.csv`}
          title="导出当前时间窗的原始采样数据为 CSV（带 UTF-8 BOM，Excel 直接打开不乱码）"
        >
          导出 CSV（{hours} 小时）
        </a>
      </div>

      {error ? <p className="err" style={{ margin: "0 0 10px" }}>趋势分析失败：{error}</p> : null}

      {data && !data.ok ? (
        <Empty text={data.error ?? "暂无足够历史数据做趋势分析"} />
      ) : null}

      {data?.ok ? (
        <>
          <div className="metrics-row">
            <div className="metric">
              <span className="val">{q.points ?? 0}</span>
              <span className="lbl">分析样本（点）</span>
            </div>
            <div className="metric">
              <span className="val">{q.interval_s ?? "--"} s</span>
              <span className="lbl">采样间隔</span>
            </div>
            <div className="metric">
              <span className="val">{q.hours ?? "--"} h</span>
              <span className="lbl">数据窗口</span>
            </div>
            <div className="metric">
              <span className="val">{q.cost_ms != null ? q.cost_ms : "--"} ms</span>
              <span className="lbl">查询耗时</span>
            </div>
            <div className="metric">
              <span className="val">{data.predict_minutes}</span>
              <span className="lbl">预测未来（分钟）</span>
            </div>
          </div>

          <div className="grid" style={{ marginTop: 14 }}>
            {items.map((it) => (
              <TrendItem key={it.field} it={it} />
            ))}
          </div>
        </>
      ) : null}

      {methods?.methods?.length ? (
        <>
          <h2 style={{ marginTop: 18 }}>分析方法（答辩说明）</h2>
          <table>
            <thead>
              <tr><th>方法</th><th>做法</th><th>为什么用</th></tr>
            </thead>
            <tbody>
              {methods.methods.map((m, i) => (
                <tr key={i}>
                  <td><b>{m.name}</b></td>
                  <td className="muted" style={{ fontSize: 12 }}>{m.detail}</td>
                  <td className="muted" style={{ fontSize: 12 }}>{m.why}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted" style={{ margin: "8px 0 0", fontSize: 12.5 }}>
            纯 Python 实现，未引入 numpy/sklearn —— 答辩环境少一个依赖就少一份风险。
          </p>
        </>
      ) : null}
    </Panel>
  );
}

function TrendItem({ it }) {
  // 数据异常（设备停机/传感器冻结）—— 如实说出来，不当成「稳定」
  if (!it.ok) {
    return (
      <div className="col-4">
        <div className="card" style={{ borderLeft: "3px solid var(--warn)" }}>
          <div className="btn-row" style={{ justifyContent: "space-between" }}>
            <b>{it.field}</b>
            <Pill tone="warn">数据异常</Pill>
          </div>
          <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
            {it.reason ?? "数据不足，无法做趋势判定"}
          </p>
        </div>
      </div>
    );
  }

  const tone = it.alert_level === "ERROR" ? "bad" : it.alert_level === "WARNING" ? "warn" : "ok";
  const pred = it.predict?.length ? it.predict[it.predict.length - 1] : null;

  return (
    <div className="col-4">
      <div className="card" style={{ borderLeft: `3px solid var(--${tone === "bad" ? "crit" : tone === "warn" ? "warn" : "ok"})` }}>
        <div className="btn-row" style={{ justifyContent: "space-between" }}>
          <b>{it.label}</b>
          <Pill tone={tone}>{it.direction_cn}</Pill>
        </div>
        <div className="metrics-row" style={{ marginTop: 8 }}>
          <div className="metric">
            <span className="val">{it.current}</span>
            <span className="lbl">当前（{it.unit}）</span>
          </div>
          <div className="metric">
            <span className="val">{it.avg}</span>
            <span className="lbl">平均</span>
          </div>
          <div className="metric">
            <span className="val">
              {it.rate_per_min > 0 ? "+" : ""}{it.rate_per_min}
            </span>
            <span className="lbl">速率 /min</span>
          </div>
          <div className="metric">
            <span className="val">{it.r2}</span>
            <span className="lbl">拟合 R²</span>
          </div>
        </div>
        <p className="muted" style={{ margin: "6px 0 0", fontSize: 12 }}>
          范围 {it.min} ~ {it.max}
          {it.turning_points?.length ? `　拐点 ${it.turning_points.length} 个` : ""}
        </p>
        {!it.r2_reliable ? (
          <p className="muted" style={{ margin: "4px 0 0", fontSize: 12, color: "var(--warn)" }}>
            R² &lt; 0.6 —— 拟合不可信，噪声大，不报速率预警
          </p>
        ) : null}
        {pred ? (
          <p style={{ margin: "6px 0 0", fontSize: 12.5 }}>
            预测 <b>{pred.minutes}</b> 分钟后：<b>{pred.value}</b> {it.unit}
          </p>
        ) : null}
        {it.alerts?.map((a, i) => (
          <p
            key={i}
            className={a.level === "ERROR" ? "err" : "muted"}
            style={{ margin: "6px 0 0", fontSize: 12.5 }}
          >
            {a.level === "ERROR" ? "⛔" : "⚠️"} {a.message}
          </p>
        ))}
      </div>
    </div>
  );
}
