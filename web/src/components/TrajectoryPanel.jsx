/**
 * 轨迹优化面板 —— 运动学参数库 + 轨迹优化 + 一致性验证
 *
 * 对应赛题 2.2.1「程序自动校验与优化」第②条：
 *   运动轨迹优化，自动规避奇异点与碰撞风险，缩短无效运动路径。
 *
 * 以及决赛要求的「验证虚拟仿真与实体控制逻辑的一致性」。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Empty, Field, Metric, Panel, Pill } from "./Panel.jsx";

const SAMPLE_TRAJECTORY = [
  [0, 0, 0, 0, 0, 0],
  [10, 20, 30, 40, 50, 60],
  [20, 40, 60, 80, 100, 120],
  [30, 60, 90, 120, 150, 180],
  [40, 80, 120, 160, 200, 0],      // A5=0 → 奇异点（Cross456 型）
  [50, 100, 150, 200, 60, 300],
  [60, 120, 180, 240, 120, 500],   // A6 超 IRB120 限位
];

const KIND_LABEL = {
  singularity: "奇异点",
  limit: "关节限位",
  velocity: "超速",
  accel: "跳变",
  jump: "跳变",
  path: "路径",
};

export function TrajectoryPanel() {
  const [models, setModels] = useState(null);
  const [methods, setMethods] = useState(null);
  const [modelKey, setModelKey] = useState("abb_irb2600_12_185");
  const [pointsText, setPointsText] = useState(
    JSON.stringify(SAMPLE_TRAJECTORY));
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.kinematicsModels().then(setModels).catch(() => {});
    api.optimizeMethods().then(setMethods).catch(() => {});
  }, []);

  async function run() {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const points = JSON.parse(pointsText);
      if (!Array.isArray(points) || !points.length) {
        throw new Error("轨迹点须为非空数组，形如 [[a1..a6], ...]");
      }
      setResult(await api.optimizeTrajectory(points, modelKey));
    } catch (e) {
      setError(`优化失败：${e.message}`);
    } finally {
      setBusy(false);
    }
  }

  const list = models?.models ?? [];

  return (
    <Panel
      title="运动学参数库与轨迹优化"
      right={<Pill tone="ok">{list.length} 款型号</Pill>}
    >
      <div className="metrics-row" style={{ marginBottom: 14 }}>
        {list.map((m) => (
          <div className="card" key={m.model_key}
               style={{ background: "var(--bg-card-hi)" }}>
            <div className="btn-row" style={{ justifyContent: "space-between" }}>
              <b>{m.name}</b>
              <Pill tone={m.config === "cross456" ? "hint" : "warn"}>
                {m.config_name}
              </Pill>
            </div>
            <div className="metrics-row" style={{ marginTop: 10 }}>
              <Metric label="负载" value={m.payload_kg} unit="kg" />
              <Metric label="臂展" value={m.max_reach_mm} unit="mm" />
              <Metric label="重复精度" value={m.repeatability_mm} unit="mm" />
              <Metric label="轴数" value={m.axes} />
            </div>
            {m.scene_override ? (
              <p className="ok-text" style={{ margin: "8px 0 0", fontSize: 12 }}>
                已注入场景级关节范围（当前生效）
              </p>
            ) : null}
          </div>
        ))}
      </div>

      <h2 style={{ marginTop: 6 }}>轨迹优化</h2>
      <div className="btn-row" style={{ alignItems: "flex-end" }}>
        <Field label="机器人型号" style={{ width: 200 }}>
          <select value={modelKey} onChange={(e) => setModelKey(e.target.value)}>
            {list.map((m) => (
              <option key={m.model_key} value={m.model_key}>{m.name}</option>
            ))}
          </select>
        </Field>
        <Field
          label="关节轨迹点（JSON，每点 [a1..a6]）"
          style={{ flex: 1, minWidth: 280 }}
          hint="例如 [[0,0,0,0,0,0],[10,20,30,40,50,60]]，每个点 6 个关节角，单位度"
        >
          <textarea
            rows={4}
            value={pointsText}
            onChange={(e) => setPointsText(e.target.value)}
            style={{ fontFamily: "monospace", fontSize: 12 }}
          />
        </Field>
        <button className="primary" onClick={run} disabled={busy}>
          {busy ? "优化中…" : "执行优化"}
        </button>
      </div>

      {error ? <p className="err" role="alert" style={{ marginTop: 10 }}>{error}</p> : null}

      {result ? (
        result.ok === false ? (
          <p className="err" role="alert" style={{ marginTop: 10 }}>
            {result.stats?.error ?? "优化失败"}
          </p>
        ) : (
          <>
            <div className="metrics-row" style={{ marginTop: 14 }}>
              <Metric label="点数" value={result.point_count_before} />
              <Metric label="优化后" value={result.point_count_after} tone="ok" />
              <Metric
                label="行程节省"
                value={result.stats?.travel_saved_deg ?? 0}
                unit="°"
                tone={(result.stats?.travel_saved_deg ?? 0) > 0 ? "ok" : undefined}
              />
              <Metric label="奇异点修复" value={result.stats?.singularity_fixed ?? 0} />
              <Metric label="限位夹紧" value={result.stats?.limit_clamped ?? 0} />
              <Metric label="共线点移除" value={result.stats?.points_removed ?? 0} />
            </div>

            <p className="muted" style={{ margin: "12px 0 6px", fontSize: 12 }}>
              优化后轨迹
            </p>
            <pre className="code">{JSON.stringify(result.optimized, null, 1)}</pre>

            <p className="muted" style={{ margin: "12px 0 6px", fontSize: 12 }}>
              问题记录（{result.issues?.length ?? 0} 项）
            </p>
            {result.issues?.length ? (
              <div className="scroll">
                <table>
                  <thead>
                    <tr><th scope="col">点</th><th scope="col">关节</th><th scope="col">类型</th><th scope="col">处理</th><th scope="col">说明</th></tr>
                  </thead>
                  <tbody>
                    {result.issues.map((iss, i) => (
                      <tr key={i}>
                        <td className="num mono">{iss.point_index}</td>
                        <td className="num mono">{iss.joint_index ?? "—"}</td>
                        <td><span className="tag">{KIND_LABEL[iss.kind] ?? iss.kind}</span></td>
                        <td>
                          <Pill tone={iss.severity === "corrected" ? "ok" : "warn"}>
                            {iss.severity === "corrected" ? "已修正" : "告警"}
                          </Pill>
                        </td>
                        <td className="muted" style={{ fontSize: 12 }}>{iss.detail}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty text="未发现问题，轨迹合法。" />
            )}
          </>
        )
      ) : null}

      {methods ? (
        <>
          <h2 style={{ marginTop: 18 }}>优化项与阈值</h2>
          <table>
            <thead>
              <tr><th scope="col">优化项</th><th scope="col">判据</th></tr>
            </thead>
            <tbody>
              {methods.checks.map((c) => (
                <tr key={c.key}>
                  <td>{c.name}</td>
                  <td className="muted" style={{ fontSize: 12 }}>{c.desc}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>
            {methods.note}
          </p>
        </>
      ) : null}
    </Panel>
  );
}
