/**
 * 曲线面板 —— 4 条实时曲线 + 2 条历史曲线
 *
 * 【这个面板对应单文件版的哪两块】
 *  1) 实时曲线区：温度 / 电压 / 电流 / 负载率（4 条，x 轴是最近 60 帧）
 *  2) 历史曲线区：温度 / 电流（2 条，x 轴是时间戳，带报警区间标注）
 *
 * 【为什么合到一个面板里】
 * 单文件版里它们是页面上的两块独立卡片。React 版按页签组织，
 * 「运行监控」页签就是给实时数据看的，两块放一起正好一屏看全。
 *
 * 【实时曲线的数据从哪来】
 * WebSocket 每秒推 10 帧（/api/data/latest 同源数据）。
 * 这里在组件内维护 4 个环形缓冲（各 60 点），
 * 每收到一帧就 push 进去 —— 与单文件版的 history.temp 等数组一致。
 * 换组件时**清空缓冲**：切页签重挂载时缓冲是新的，
 * 若不清会出现「新旧数据连成一条线」的假象。
 *
 * 【为什么缓冲放组件内而不是全局】
 * 全局可变数组在 React 里是反模式：多实例互相踩、卸载不干净。
 * 单文件版能这么写是因为它是单页面全局脚本。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Panel, Pill } from "./Panel.jsx";
import { SparkChart } from "./SparkChart.jsx";
import { HistoryChart } from "./HistoryChart.jsx";

/** 每条曲线保留的点数（与单文件版 MAX_POINTS 一致） */
const MAX_POINTS = 60;

/** 4 条实时曲线的规格 —— 颜色与单文件版完全一致 */
const LIVE_CHARTS = [
  { key: "temp", label: "温度", field: "temp_1", color: "#2563eb", unit: "℃" },
  { key: "volt", label: "电压", field: "voltage_1", color: "#16a34a", unit: "V" },
  { key: "curr", label: "电流", field: "current_1", color: "#d97706", unit: "A" },
  { key: "load", label: "负载率", field: "load_rate", color: "#b45309", unit: "%" },
];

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

  // 存储统计（已存时长 / 数据库大小）—— 与历史曲线同属一块
  const [storage, setStorage] = useState(null);
  useEffect(() => {
    api.storageStats().then(setStorage).catch(() => {});
  }, []);

  const b = buffers;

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
            {LIVE_CHARTS.map((c) => (
              <div className="col-6" key={c.key}>
                <div className="btn-row" style={{ justifyContent: "space-between" }}>
                  <b>{c.label}</b>
                  <span className="muted" style={{ fontSize: 12 }}>{c.unit}</span>
                </div>
                <SparkChart
                  data={b[c.key]}
                  color={c.color}
                  unit={c.unit}
                  height={150}
                  maxPoints={MAX_POINTS}
                />
              </div>
            ))}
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
            <p className="err" style={{ margin: 0 }}>历史查询失败：{histStat.error}</p>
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
            <div className="metric">
              <span className="val">{storage?.actual_span_days ?? "--"}</span>
              <span className="lbl">已存时长 (天)</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.db_size_mb ?? "--"}</span>
              <span className="lbl">数据库 (MB)</span>
            </div>
            <div className="metric">
              <span className="val">{storage?.total_records ?? "--"}</span>
              <span className="lbl">总记录数</span>
            </div>
          </div>
        </Panel>
      </div>
    </>
  );
}
