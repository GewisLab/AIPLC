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

  /**
   * 【🔴 字段名必须与后端一致 —— 我第一版凭想象编了名字】
   * 后端 `read_motion()` 实际返回（实测 /api/data/latest）：
   *   speeds[]      六个关节的速度（数组，长度 6）
   *   accels[]      六个关节的加速度
   *   speed_max     最大速度
   *   speed_total   速度绝对值之和
   *   accel_max     最大加速度
   *   moving        是否在运动（后端判据）
   *   valid         数据是否可用
   *   angles[]      关节角
   *
   * 我原先读的是 `motion.vel_a1` / `motion.acc_a1` —— **后端根本不提供**
   * ⇒ 永远 undefined ⇒ 页面整列显示 `--`，而接口 200、数据齐全。
   * ⇒ 这又是一次「只查代码不查产出」的变种：
   *   字段名对不上 ⇒ 页面永远空，但没有任何报错。
   */
  const speeds = Array.isArray(motion.speeds) ? motion.speeds : [];
  const accels = Array.isArray(motion.accels) ? motion.accels : [];
  const hasSpeed = speeds.length === 6;
  const hasAccel = accels.length === 6;

  /**
   * 「运动中」用后端的 motion.moving 判定。
   * ⚠️ 原来我用「角度是否非零」——但机械臂停在固定姿态（如 24°）时
   * 角度本来就非零，会一直显示"运动中"，等于永远亮着。
   */
  const moving = motion.moving === true;
  const dataValid = motion.valid !== false && motion.sample_hz > 0;

  return (
    <Panel
      title="机械臂关节位置"
      right={
        <Pill tone={!dataValid ? "plain" : moving ? "ok" : "hint"}>
          {!dataValid ? "等待孪生软件数据"
            : moving ? "运动中" : "静止（已连接）"}
        </Pill>
      }
    >
      <table>
        <thead>
          <tr><th scope="col">关节</th><th className="num" scope="col">角度</th><th className="num" scope="col">速度</th><th className="num" scope="col">加速度</th></tr>
        </thead>
        <tbody>
          {JOINT_NAMES.map((name, i) => (
            <tr key={name}>
              <td>A{i + 1}</td>
              <td className="num mono">{angles[i].toFixed(2)} °</td>
              <td className="num mono">
                {hasSpeed && speeds[i] != null
                  ? `${Number(speeds[i]).toFixed(2)} °/s`
                  : "—"}
              </td>
              <td className="num mono">
                {hasAccel && accels[i] != null
                  ? `${Number(accels[i]).toFixed(2)} °/s²`
                  : "—"}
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
          label="最大速度"
          value={hasSpeed ? Number(motion.speed_max ?? 0).toFixed(2) : "—"}
          unit="°/s"
        />
        <Metric
          label="最大加速度"
          value={hasAccel ? Number(motion.accel_max ?? 0).toFixed(2) : "—"}
          unit="°/s²"
        />
        <Metric
          label="速度合计"
          value={hasSpeed ? Number(motion.speed_total ?? 0).toFixed(2) : "—"}
          unit="°/s"
        />
        <Metric label="解算方式" value="有限差分" />
      </div>
      <p className="muted" style={{ margin: "8px 0 0", fontSize: 11.5 }}>
        HR 0~11 · 孪生软件写入 · {motion.sample_hz ? `${Number(motion.sample_hz).toFixed(2)} Hz 采集` : "等待数据"} · 实时跟随
      </p>
    </Panel>
  );
}
