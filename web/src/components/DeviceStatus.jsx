/**
 * 设备状态面板 —— 连接状态、链路时延、采集频率
 *
 * 数据来源：/api/status（由 data_service 聚合）
 * 展示重点：官方 2.2.3 的三个硬指标（下发 ≤100ms、回传 ≤200ms、采集 ≥10Hz）
 */

import { Metric, Panel, Pill } from "./Panel.jsx";

function toneOf(ok) {
  return ok ? "ok" : "bad";
}

export function DeviceStatus({ status }) {
  if (!status) return <Panel title="设备状态"><p className="muted">加载中…</p></Panel>;

  const lat = status.latency ?? {};
  const alarm = status.alarm ?? {};

  return (
    <Panel
      title="设备状态"
      right={
        <Pill tone={status.connected ? "ok" : "bad"}>
          <i className="dot" />
          {status.connected ? "已连接" : "未连接"}
        </Pill>
      }
    >
      <div className="metrics-row">
        <Metric label="当前设备" value={status.device_name ?? "—"} />
        <Metric label="链路目标" value={status.target ?? "—"} />
        <Metric
          label="采集频率"
          value={status.sample_hz?.toFixed?.(1) ?? "—"}
          unit="Hz"
          tone={toneOf(status.sample_hz_ok)}
          speak={`采集频率 ${status.sample_hz?.toFixed?.(1) ?? "未知"} 赫兹`}
        />
        <Metric
          label="平均时延"
          value={lat.avg_ms?.toFixed?.(2) ?? "—"}
          unit="ms"
          tone={toneOf(status.latency_ok)}
          speak={`平均时延 ${lat.avg_ms?.toFixed?.(2) ?? "未知"} 毫秒`}
        />
        <Metric label="累计采样" value={status.total_samples ?? 0} unit="帧" />
        <Metric label="错误数" value={status.errors ?? 0} tone={status.errors ? "warn" : undefined} />
      </div>

      {/*
        【第一列是行标题，用 th scope="row"】
        这张表是「指标名 | 数值 | 补充 | 结论」结构，
        左边一列在语义上是行标题而不是普通数据格。
        用 th scope="row" 后，读屏在念某一行时会先念出指标名，
        用户才知道「这个 0.38 毫秒说的是哪一项」。
      */}
      <table style={{ marginTop: 12 }}>
        <tbody>
          <tr>
            <th scope="row" className="muted" style={{ textAlign: "left", fontWeight: 400 }}>
              指令下发时延
            </th>
            <td className="num mono">{lat.avg_ms?.toFixed?.(2) ?? "—"} ms</td>
            <td className="muted">峰值 {lat.max_ms?.toFixed?.(2) ?? "—"} ms</td>
            <td>
              <Pill
                tone={status.latency_ok ? "ok" : "bad"}
                label={`指令下发时延${status.latency_ok ? "达标" : "超标"}`}
              >
                {status.latency_ok ? "≤100ms 达标" : "超 100ms"}
              </Pill>
            </td>
          </tr>
          <tr>
            <th scope="row" className="muted" style={{ textAlign: "left", fontWeight: 400 }}>
              数据采集频率
            </th>
            <td className="num mono">{status.sample_hz?.toFixed?.(2) ?? "—"} Hz</td>
            <td className="muted">设备档案 {status.profile_count ?? 0} 个</td>
            <td>
              <Pill
                tone={status.sample_hz_ok ? "ok" : "warn"}
                label={`数据采集频率${status.sample_hz_ok ? "达标" : "低于要求"}`}
              >
                {status.sample_hz_ok ? "≥10Hz 达标" : "低于 10Hz"}
              </Pill>
            </td>
          </tr>
          <tr>
            <th scope="row" className="muted" style={{ textAlign: "left", fontWeight: 400 }}>
              当前报警级别
            </th>
            <td className="num mono">{alarm.worst_level ?? "正常"}</td>
            <td className="muted">活动报警 {alarm.active_count ?? 0} 条</td>
            <td>
              <Pill
                tone={alarm.worst === "NORMAL" ? "ok" : (alarm.worst === "CRITICAL" ? "bad" : "warn")}
                label={`当前报警级别 ${alarm.worst ?? "正常"}`}
              >
                {alarm.worst ?? "NORMAL"}
              </Pill>
            </td>
          </tr>
        </tbody>
      </table>
    </Panel>
  );
}
