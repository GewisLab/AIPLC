/**
 * 性能指标面板 —— 官方三项硬指标的现场自证
 *
 * 数据来源：GET /api/status
 *
 * 【为什么这张面板不可省】
 * 官方三条硬指标：指令下发 ≤100ms、状态回传 ≤200ms、采集 ≥10Hz。
 * 这三个数字**必须当场能看到**，而不是写在 PPT 里让评委相信。
 * 后端每 2 秒推一次 status，这里照单显示，评委问一句就能指着屏幕答。
 *
 * 【口径说明 —— 必须准确】
 *   指令下发耗时：最近一次 /api/command 的 elapsed_ms（后端实测值）
 *   状态回传耗时：采集读回的平均/最大时延（latency.avg_ms / max_ms）
 *   采集频率：sample_hz（实测采样率）
 * 「达标」判定用的是后端给的 sample_hz_ok / latency_ok，
 * 前端不自己另算一套 —— 免得两边口径打架。
 *
 * 【⚠️ 第一版移植时漏了整张卡片】
 * 只搬了「指令日志」没搬「性能指标」+「报警指标」——
 * 官方三大指标的自证入口没了，等于把最硬的证据丢了。
 */

import { Panel, Pill } from "./Panel.jsx";

export function PerfPanel({ status }) {
  const lat = status?.latency ?? {};
  const metrics = status?.metrics ?? {};
  const alarmStats = status?.alarm?.stats ?? {};

  // 指令下发耗时：后端最近一次 command 的耗时（不在 status 里，
  // 由调用方通过 prop 传入；没有就显示 --）
  const cmdMs = status?.last_cmd_ms;

  const latOk = status?.latency_ok;
  const hzOk = status?.sample_hz_ok;

  return (
    <Panel
      title="性能指标"
      right={
        <span className="btn-row" style={{ gap: 6 }}>
          {/* label 里写清「达标的是哪条指标」——
              光念「回传 ≤200ms 达标」，读屏用户不知道说的是哪个数。 */}
          <Pill
            tone={latOk ? "ok" : "bad"}
            live
            label={`状态回传耗时 ${latOk ? "达标" : "超标"}`}
          >
            回传 ≤{metrics.status_max_ms ?? 200}ms {latOk ? "达标" : "超标"}
          </Pill>
          <Pill
            tone={hzOk ? "ok" : "bad"}
            live
            label={`采集频率 ${hzOk ? "达标" : "未达标"}`}
          >
            采集 ≥{metrics.sample_min_hz ?? 10}Hz {hzOk ? "达标" : "未达标"}
          </Pill>
        </span>
      }
    >
      <div className="metrics-row">
        <div className="metric">
          <span className="val" style={{ color: cmdMs != null && cmdMs <= (metrics.cmd_max_ms ?? 100) ? "var(--ok)" : undefined }}>
            {cmdMs != null ? `${cmdMs} ms` : "--"}
          </span>
          <span className="lbl">指令下发耗时</span>
        </div>
        <div className="metric">
          <span className="val" style={{ color: latOk ? "var(--ok)" : "var(--crit)" }}>
            {lat.count > 0 ? `${lat.avg_ms} ms` : "--"}
          </span>
          <span className="lbl">
            状态回传耗时 均值
            {lat.count > 0 ? `（max ${lat.max_ms} ms）` : ""}
          </span>
        </div>
        <div className="metric">
          <span className="val" style={{ color: hzOk ? "var(--ok)" : "var(--crit)" }}>
            {status?.sample_hz ?? "--"} Hz
          </span>
          <span className="lbl">采集频率</span>
        </div>
        <div className="metric">
          <span className="val">{status?.total_samples ?? 0}</span>
          <span className="lbl">总采样数</span>
        </div>
        <div className="metric">
          <span className="val" style={{ color: status?.errors ? "var(--crit)" : undefined }}>
            {status?.errors ?? 0}
          </span>
          <span className="lbl">错误数</span>
        </div>
      </div>

      <h2 style={{ marginTop: 16 }}>报警指标</h2>
      <div className="metrics-row">
        <div className="metric">
          <span className="val">
            {alarmStats.diagnosis_ms_last != null ? `${alarmStats.diagnosis_ms_last} ms` : "--"}
          </span>
          <span className="lbl">异常识别耗时</span>
        </div>
        <div className="metric">
          <span className="val">{alarmStats.alarms_total ?? 0}</span>
          <span className="lbl">报警总数</span>
        </div>
        <div className="metric">
          <span className="val">{alarmStats.auto_stops ?? 0}</span>
          <span className="lbl">自动停机（次）</span>
        </div>
      </div>
    </Panel>
  );
}
