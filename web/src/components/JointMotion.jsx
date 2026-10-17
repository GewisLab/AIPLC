/**
 * 关节运动面板 —— 六关节角、速度、加速度
 *
 * 数据来源：/api/data/latest（WebSocket 实时推送驱动）
 *
 * 【关节角为 0 是正常现象】
 * HR 0~11 这 12 个寄存器按约定留给 Sim IPT 写入。
 * 孪生软件未连接时读到 0；连上并点 Start 后即实时跟随。
 * 速度/加速度由后端按有限差分解算，不额外占用 Modbus 报文。
 */

import { Metric, Panel, Pill } from "./Panel.jsx";

const JOINT_NAMES = ["joint_a1", "joint_a2", "joint_a3", "joint_a4", "joint_a5", "joint_a6"];

/** 迷你条形图：把一列数值映射成高度条，用于「一眼看趋势」。 */
function Spark({ values = [] }) {
  const max = Math.max(...values.map(Math.abs), 1);
  return (
    <div className="spark">
      {values.map((v, i) => (
        <i key={i} style={{ height: `${Math.min(100, (Math.abs(v) / max) * 100)}%` }} />
      ))}
    </div>
  );
}

export function JointMotion({ latest }) {
  const joints = latest?.joints ?? {};
  const motion = latest?.motion ?? {};
  const angles = JOINT_NAMES.map((n) => Number(joints[n] ?? 0));
  const anyMoving = angles.some((a) => Math.abs(a) > 0.001);

  return (
    <Panel
      title="机械臂关节位置"
      right={
        <Pill tone={anyMoving ? "ok" : "hint"}>
          {anyMoving ? "运动中" : "等待孪生软件数据"}
        </Pill>
      }
    >
      <table>
        <thead>
          <tr><th>关节</th><th className="num">角度</th><th className="num">速度</th><th className="num">加速度</th></tr>
        </thead>
        <tbody>
          {JOINT_NAMES.map((name, i) => (
            <tr key={name}>
              <td>A{i + 1}</td>
              <td className="num mono">{angles[i].toFixed(2)} °</td>
              <td className="num mono">
                {motion[`vel_a${i + 1}`] != null ? `${Number(motion[`vel_a${i + 1}`]).toFixed(2)} °/s` : "—"}
              </td>
              <td className="num mono">
                {motion[`acc_a${i + 1}`] != null ? `${Number(motion[`acc_a${i + 1}`]).toFixed(2)} °/s²` : "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <div style={{ marginTop: 14 }}>
        <p className="muted" style={{ margin: "0 0 6px", fontSize: 12 }}>
          六关节角分布（越靠右偏离越大）
        </p>
        <Spark values={angles.length ? angles : [0, 0, 0, 0, 0, 0]} />
      </div>

      <div className="metrics-row" style={{ marginTop: 14 }}>
        <Metric
          label="整体运动量"
          value={anyMoving ? angles.reduce((s, a) => s + Math.abs(a), 0).toFixed(1) : "0.0"}
          unit="°"
        />
        <Metric
          label="原生速度信号"
          value={motion.bound ? "已绑定" : "未绑定"}
        />
        <Metric label="解算方式" value="有限差分" />
      </div>
    </Panel>
  );
}
