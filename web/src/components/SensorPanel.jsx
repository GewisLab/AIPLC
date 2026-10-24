/**
 * 传感器面板 —— 温度 / 电压 / 电流
 *
 * 数据来源：/api/data/latest（WebSocket 实时推送驱动）
 *
 * 【为什么传感器在 HR 100 而不是 HR 0】
 * 孪生软件每个 read 模式信号会把该地址的值当作关节角下发。
 * 早期传感器放在 HR 0~5，结果「电压 220.0」被当成 A2 关节角，
 * 机械臂被甩到异常姿态。现传感器统一让位到 HR 100/102/104，
 * HR 0~11 由孪生软件独占写六关节角。
 */

import { Metric, Panel, Pill } from "./Panel.jsx";

/** 工程阈值：超出即视为异常，用于面板提示（正式判定在后端诊断算法内）。 */
const LIMITS = {
  temp_1: { warn: 60, crit: 75, unit: "℃", label: "温度" },
  voltage_1: { warn: 250, crit: 280, unit: "V", label: "电压" },
  current_1: { warn: 12, crit: 20, unit: "A", label: "电流" },
};

function levelOf(value, lim) {
  if (value >= lim.crit) return { tone: "bad", text: "紧急" };
  if (value >= lim.warn) return { tone: "warn", text: "警告" };
  return { tone: "ok", text: "正常" };
}

export function SensorPanel({ latest }) {
  const sensors = latest?.sensors ?? {};

  return (
    <Panel
      title="驱动系统参数"
      right={<Pill tone="ok">10Hz 实时</Pill>}
    >
      <div className="metrics-row">
        {Object.entries(LIMITS).map(([key, lim]) => {
          const raw = sensors[key];
          const value = raw != null ? Number(raw) : null;
          const lv = value == null ? { tone: "plain", text: "无数据" } : levelOf(value, lim);
          return (
            <div className="card" key={key} style={{ background: "var(--bg-card-hi)" }}>
              <Metric
                label={`${lim.label} ${key}`}
                value={value == null ? "—" : value.toFixed(2)}
                unit={lim.unit}
                tone={lv.tone === "plain" ? undefined : lv.tone}
              />
              <div style={{ marginTop: 8 }}>
                <Pill tone={lv.tone}>{lv.text}</Pill>
              </div>
            </div>
          );
        })}
      </div>

      <table style={{ marginTop: 12 }}>
        <thead>
          <tr><th scope="col">信号</th><th scope="col">寄存器</th><th className="num" scope="col">原始值</th><th scope="col">字节序</th></tr>
        </thead>
        <tbody>
          <tr><td>temp_1</td><td className="mono">HR 100~101</td><td className="num mono">{sensors.temp_1 ?? "—"}</td><td>ABCD</td></tr>
          <tr><td>voltage_1</td><td className="mono">HR 102~103</td><td className="num mono">{sensors.voltage_1 ?? "—"}</td><td>ABCD</td></tr>
          <tr><td>current_1</td><td className="mono">HR 104~105</td><td className="num mono">{sensors.current_1 ?? "—"}</td><td>ABCD</td></tr>
        </tbody>
      </table>
    </Panel>
  );
}
