/**
 * 曲线面板 —— 4 条实时曲线 + 2 条历史曲线 + 存储状态
 *
 * 【这个面板对应单文件版的哪几块】
 *  1) 实时曲线区：温度 / 电压 / 电流 / 负载率（4 条，x 轴是最近 60 帧）
 *  2) 历史曲线区：温度 / 电流（2 条，x 轴是时间戳，带报警区间标注）
 *  3) 存储状态区：保留期 / 记录数 / 最早 / 最新 / 频率 / 故障分布 / 丢弃数
 *
 * 【🔴 每条曲线卡片上有一整套元素，不只是 canvas】
 * 单文件版每张曲线卡片是：
 *   标题（含信号名 temp_1）+ 数据性质标签 + 等级徽标
 *   + **当前数值（带单位）** + canvas + 寄存器说明
 * 负载率那张还多一个**进度条**（分档：80% 提示 / 92% 警告）。
 * ⚠️ 我第一版只搬了 canvas —— 结果页面「光有曲线没有数值」，
 *   答辩时评委看到曲线在动却读不出当前值，很不专业。
 * ⇒ 现在把 5 样东西一次搬齐（见 LIVE_CHARTS 的字段定义）。
 *
 * 【阈值口径】
 * 等级徽标的阈值与后端 backend/app/services/diagnostics.py 保持一致，
 * 与单文件版完全相同（温度 70/80/90、电压 240/245/250、电流 -/10/15）。
 * 前端显示的等级与真报警等级不会打架。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Panel, Pill } from "./Panel.jsx";
import { SparkChart } from "./SparkChart.jsx";
import { HistoryChart } from "./HistoryChart.jsx";

/** 每条曲线保留的点数（与单文件版 MAX_POINTS 一致） */
const MAX_POINTS = 60;

/**
 * 4 条实时曲线的完整规格 —— 颜色与单文件版完全一致。
 *
 * 字段含义：
 *   digits   小数位（单文件版：温度/电流 2 位、电压 1 位、负载率 1 位）
 *   source   数据性质标签（官方要求说明实测/建模/推算）
 *   reg      寄存器说明（单文件版卡片底部那行小字）
 *   hint/warn/crit  等级徽标阈值；null 表示该级不存在
 */
const LIVE_CHARTS = [
  {
    key: "temp", label: "温度", signal: "temp_1", field: "temp_1",
    color: "#2563eb", unit: "℃", digits: 2,
    source: "物理建模", reg: "HR 100~101 · REAL · 只读",
    hint: 70, warn: 80, crit: 90,
  },
  {
    key: "volt", label: "电压", signal: "voltage_1", field: "voltage_1",
    color: "#16a34a", unit: "V", digits: 1,
    source: "物理建模", reg: "HR 102~103 · REAL · 只读",
    hint: 240, warn: 245, crit: 250,
  },
  {
    key: "curr", label: "电流", signal: "current_1", field: "current_1",
    color: "#d97706", unit: "A", digits: 2,
    source: "物理建模", reg: "HR 104~105 · REAL · 只读",
    hint: null, warn: 10, crit: 15,
  },
  {
    key: "load", label: "负载率", signal: "load_rate", field: "load_rate",
    color: "#b45309", unit: "%", digits: 1,
    source: "动力学推算",
    reg: "HR 106~107 · REAL · 只读 · 与电流共用一次 FC03 报文，不额外占用带宽",
    // 负载率用进度条**而不是**等级徽标（单文件版就是进度条，没有等级徽标）。
    // ⇒ 不设 hint/warn/crit，且渲染时不画等级徽标。
    progress: true,
  },
];

/**
 * 等级徽标判定 —— 与单文件版 setSensorLevel 完全一致。
 *
 * 分级严格按：正常 < hint → 提示 ≥ hint → 警告 ≥ warn → 紧急 ≥ crit
 * 没有提示级的量（如电流 hint=null），正常级上界退到警告阈值。
 */
function levelOf(value, spec) {
  // 没有阈值规格 ⇒ 该量不设等级徽标（如负载率，只有进度条）
  if (spec.hint == null && spec.warn == null && spec.crit == null) {
    return null;
  }
  if (value == null) return { tone: "plain", text: "--" };
  if (spec.crit != null && value >= spec.crit) {
    return { tone: "bad", text: `紧急 ≥${spec.crit}${spec.unit}` };
  }
  if (spec.warn != null && value >= spec.warn) {
    return { tone: "warn", text: `警告 ≥${spec.warn}${spec.unit}` };
  }
  if (spec.hint != null && value >= spec.hint) {
    return { tone: "hint", text: `提示 ≥${spec.hint}${spec.unit}` };
  }
  const bound = spec.hint != null ? spec.hint : spec.warn;
  return { tone: "ok", text: `正常 <${bound}${spec.unit}` };
}

/** 2 条历史曲线的规格 */
const HIST_CHARTS = [
  { field: "temp", label: "温度", color: "#2563eb", unit: "温度 ℃" },
  { field: "curr", label: "电流", color: "#d97706", unit: "电流 A" },
];

const RANGES = [
  { hours: 1, label: "1 小时" },
  { hours: 24, label: "24 小时" },
  { hours: 168, label: "7 天" },
];

/** 初始空缓冲 */
const emptyBuffers = () => ({ temp: [], volt: [], curr: [], load: [] });

/** 负载率进度条的分档（与后端 diagnostics 过载阈值口径一致） */
function loadBarTone(v) {
  if (v == null) return "";
  if (v >= 92) return "danger";
  if (v >= 80) return "warn";
  return "ok";
}

export function ChartPanel({ latest }) {
  /**
   * 4 条实时曲线的缓冲 —— **放在 state 里，不是 ref**。
   *
   * 【为什么必须是 state 而不是 ref ——踩过的坑】
   * 最初用 useRef 存缓冲 + forceTick 强制重渲染，结果曲线**永远是空的**。
   * 根因：React 的 useEffect 依赖是**引用比较** ——
   * ref 里的数组对象始终是同一个引用，`data` 依赖判定为「没变」，
   * effect 不重跑 ⇒ 画布永远不重绘。
   * （用 forceTick 也没用：它只触发重渲染，不改变 data 的引用。）
   *
   * 正确做法：缓冲放 state，每次 push 都产生**新数组** ⇒ 引用变了 ⇒
   * useEffect 重跑 ⇒ 重绘。代价是每次推送产生 4 个新数组（60 个元素），
   * 10Hz 下完全可接受。
   */
  const [buffers, setBuffers] = useState(emptyBuffers);

  // 历史数据
  const [range, setRange] = useState(1);
  const [hist, setHist] = useState(null);
  const [histStat, setHistStat] = useState(null);
  const [busy, setBusy] = useState(false);

  // 存储统计（已存时长 / 数据库大小等）—— 与历史曲线同属一块
  const [storage, setStorage] = useState(null);

  // ---- 实时曲线：每来一帧 push 进缓冲 ----
  useEffect(() => {
    if (!latest?.sensors) return;
    const s = latest.sensors;
    setBuffers((prev) => {
      const next = { ...prev };
      const push = (key, v) => {
        if (v === null || v === undefined) return;
        const arr = [...next[key], Number(v)];
        if (arr.length > MAX_POINTS) arr.shift();
        next[key] = arr;
      };
      push("temp", s.temp_1);
      push("volt", s.voltage_1);
      push("curr", s.current_1);
      // 负载率不在 sensors 里，在帧的顶层
      push("load", latest.load_rate);
      return next;
    });
  }, [latest]);

  // ---- 历史曲线 ----
  async function loadHistory(hours) {
    setBusy(true);
    try {
      const d = await api.history(hours);
      if (d.error) {
        setHistStat({ error: d.error });
        return;
      }
      setRange(hours);
      setHist(d.points ?? []);
      setHistStat({
        points: d.count ?? (d.points ?? []).length,
        elapsed_ms: d.elapsed_ms,
      });
    } catch (e) {
      setHistStat({ error: e.message });
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => { loadHistory(1); }, []);

  useEffect(() => {
    api.storageStats().then(setStorage).catch(() => {});
  }, []);

  const b = buffers;
  const sensors = latest?.sensors ?? {};

  /** 取某个信号的当前值（负载率在帧顶层，其余在 sensors 里） */
  const currentOf = (spec) => {
    const v = spec.key === "load" ? latest?.load_rate : sensors[spec.field];
    return v == null ? null : Number(v);
  };

  return (
    <>
      {/* ⚠️ 外层是 App.jsx 的 .grid（12 栅格），
          所以每个 Panel 要自己带 col-12 —— 否则会挤成 1/4 宽。 */}
      <div className="col-12">
        <Panel
          title="实时曲线（10Hz 推送 · 最近 60 帧）"
          right={<Pill tone="plain">温度 / 电压 / 电流 / 负载率</Pill>}
        >
          <div className="grid">
            {LIVE_CHARTS.map((c) => {
              const cur = currentOf(c);
              const lv = levelOf(cur, c);
              return (
                <div className="col-6" key={c.key}>
                  {/* 卡片头：标题 + 数据性质 + 等级徽标（单文件版同款） */}
                  <div className="btn-row" style={{ justifyContent: "space-between" }}>
                    <b>{c.label} {c.signal}</b>
                    <span className="btn-row" style={{ gap: 6 }}>
                      <Pill tone="hint">{c.source}</Pill>
                      {lv ? <Pill tone={lv.tone}>{lv.text}</Pill> : null}
                    </span>
                  </div>

                  {/* 当前数值（大字 + 单位）—— 单文件版 id="temp" 那一行 */}
                  <div style={{ margin: "4px 0 6px" }}>
                    <span style={{
                      fontSize: 26, fontWeight: 700, color: "var(--text)",
                      fontVariantNumeric: "tabular-nums",
                    }}>
                      {cur == null ? "--" : cur.toFixed(c.digits)}
                    </span>
                    <span className="muted" style={{ marginLeft: 4, fontSize: 13 }}>
                      {c.unit}
                    </span>
                  </div>

                  {/* 负载率进度条（单文件版 load-bar） */}
                  {c.progress ? (
                    <div
                      role="progressbar"
                      aria-label={`${c.label}负载率`}
                      aria-valuenow={cur == null ? undefined : Number(cur.toFixed(1))}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      style={{
                        height: 8, background: "var(--bg-card-hi)", borderRadius: 4,
                        overflow: "hidden", marginBottom: 6,
                        border: "1px solid var(--border)",
                      }}
                    >
                      <div
                        style={{
                          width: `${Math.min(100, Math.max(0, cur ?? 0))}%`,
                          height: "100%",
                          background: loadBarTone(cur) === "danger"
                            ? "var(--crit)"
                            : loadBarTone(cur) === "warn" ? "var(--warn)" : "var(--ok)",
                        }}
                      />
                    </div>
                  ) : null}

                  <SparkChart
                    data={b[c.key]}
                    color={c.color}
                    unit={c.unit}
                    height={150}
                    maxPoints={MAX_POINTS}
                    label={`${c.label}（${c.signal}）`}
                  />

                  {/* 寄存器说明（单文件版卡片底部那行小字） */}
                  <p className="muted" style={{ margin: "6px 0 0", fontSize: 11.5 }}>
                    {c.reg}
                  </p>
                </div>
              );
            })}
          </div>
        </Panel>
      </div>

      <div className="col-12">
        <Panel
          title="历史曲线（带报警区间标注）"
          right={
            <div className="btn-row">
              {RANGES.map((r) => (
                <button
                  key={r.hours}
                  className={range === r.hours ? "primary" : ""}
                  onClick={() => loadHistory(r.hours)}
                  disabled={busy}
                >
                  {r.label}
                </button>
              ))}
            </div>
          }
        >
          {histStat?.error ? (
            <p className="err" role="alert" style={{ margin: 0 }}>历史查询失败：{histStat.error}</p>
          ) : null}

          {HIST_CHARTS.map((c) => (
            <div key={c.field} style={{ marginTop: 10 }}>
              <b style={{ fontSize: 12.5 }}>{c.label}</b>
              <HistoryChart
                points={hist ?? []}
                field={c.field}
                color={c.color}
                unit={c.unit}
                height={180}
                rangeHours={range}
                label={`${c.label}历史曲线`}
              />
            </div>
          ))}

          <div className="metrics-row" style={{ marginTop: 12 }}>
            <div className="metric">
              <span className="val">{histStat?.points ?? 0}</span>
              <span className="lbl">数据点数</span>
            </div>
            <div className="metric">
              <span className="val">
                {histStat?.elapsed_ms != null ? histStat.elapsed_ms : "--"}
              </span>
              <span className="lbl">查询耗时 (ms)</span>
            </div>
          </div>
        </Panel>
      </div>

      {/* ---- 存储状态（单文件版是独立卡片，8 项全搬）---- */}
      <div className="col-12">
        <Panel
          title="存储状态"
          right={
            storage ? (
              <Pill tone={storage.retention_ok ? "ok" : "warn"}>
                保留 {storage.retention_days} 天
                {storage.retention_ok ? " · 达标" : " · 不足"}
              </Pill>
            ) : (
              <Pill tone="plain">加载中</Pill>
            )
          }
        >
          <div className="metrics-row">
            <div className="metric">
              <span className="val">{storage?.retention_days ?? "--"}</span>
              <span className="lbl">保留期 (天)</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.total_records ?? "--"}</span>
              <span className="lbl">已存记录 (条)</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.oldest_text ?? "--"}</span>
              <span className="lbl">最早数据</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.newest_text ?? "--"}</span>
              <span className="lbl">最新数据</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.sample_rate_hz ?? "--"}</span>
              <span className="lbl">存储频率 (Hz)</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.dropped ?? 0}</span>
              <span className="lbl">丢弃条数</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.actual_span_days ?? "--"}</span>
              <span className="lbl">实际已存 (天)</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.db_size_mb ?? "--"}</span>
              <span className="lbl">数据库 (MB)</span>
            </div>
          </div>

          {/* 故障时段分布（单文件版 stAlarms）：
              「哪些时段出过问题」比「出了多少条」更直观 */}
          <p className="muted" style={{ margin: "10px 0 0", fontSize: 12.5 }}>
            故障时段分布：
            {(() => {
              const dist = storage?.alarm_distribution ?? {};
              const abnormal = Object.entries(dist)
                .filter(([k]) => k !== "NORMAL")
                .map(([k, v]) => `${k} ${v} 条`);
              return abnormal.length ? abnormal.join("，") : "无异常时段";
            })()}
          </p>
        </Panel>
      </div>
    </>
  );
}
