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
import { Empty, Metric, Panel, Pill } from "./Panel.jsx";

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

/**
 * 把关节轨迹点渲染成「一点一行」的文本。
 *
 * 为什么不用 JSON.stringify(points, null, 1)：
 *   indent 参数会把嵌套数组的每个数字都换行 —— 6 轴 × 7 点 = 42 行，
 *   且 a1..a6 被纵向拆散，没法横向比对相邻两点。
 *   轨迹点的语义单位是「一行一个点」，这里按这个语义输出。
 *
 * 数值处理：后端会返回 75.0 这种带一位小数的浮点，
 * 整数就显示整数（75 而不是 75.0），保留小数时才显示（10.5）。
 * 因为关节角按 0.1° 精度描述已经足够，多余的小数位只会挤占行宽。
 */
function formatPoints(points) {
  if (!Array.isArray(points) || !points.length) return "[]";
  const rows = points.map((p) => {
    if (!Array.isArray(p)) return String(p);
    return "[" + p.map(fmtNum).join(", ") + "]";
  });
  return "[\n  " + rows.join(",\n  ") + "\n]";
}

function fmtNum(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  // 整数不带小数点；非整数保留最多 2 位且去掉尾随 0
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)));
}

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
              {/* 【颜色要有区分意义】原先是 cross456→hint(黄) / 其它→warn(橙)，
                  两种色在深色底上几乎看不出差别，5 张卡全黄橙一片，徽章等于没标。
                  现在反过来：占多数、且是主流的腕心相交型用中性色（它不需要提醒），
                  只有平行肘型用橙色高亮 —— 它的奇异点在 A3 而不是 A5，
                  现场换机型时更容易判错，值得被一眼看见。 */}
              <Pill tone={m.config === "cross456" ? "plain" : "warn"}>
                {m.config_name}
              </Pill>
            </div>
            <div className="metrics-row" style={{ marginTop: 10 }}>
              <Metric label="负载" value={m.payload_kg} unit="kg" />
              <Metric label="臂展" value={m.max_reach_mm} unit="mm" />
              <Metric label="重复精度" value={m.repeatability_mm} unit="mm" />
              <Metric label="轴数" value={m.axes} unit="轴" />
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
      {/* 【布局】原先型号下拉 / 文本框 / 按钮三者挤在一个 btn-row 里，
          alignItems: "flex-end" 让高度差 100px 的下拉框被推到文本框的**左下角**，
          看起来像个脱离的孤岛；按钮也浮在右侧中部。
          现在拆成上下两行：
            第一行 = 型号 + 轨迹点输入（同一基线，都是输入控件）
            第二行 = 右侧对齐的执行按钮
          这样「输入」和「动作」在视觉上分开，符合从左到右填表、最后点按钮的习惯。 */}
      <div className="btn-row" style={{ alignItems: "flex-start" }}>
        <div className="field" style={{ width: 200 }}>
          <label>机器人型号</label>
          <select value={modelKey} onChange={(e) => setModelKey(e.target.value)}>
            {list.map((m) => (
              <option key={m.model_key} value={m.model_key}>{m.name}</option>
            ))}
          </select>
        </div>
        <div className="field" style={{ flex: 1, minWidth: 280 }}>
          <label>关节轨迹点（JSON，每点 [a1..a6]）</label>
          <textarea
            rows={4}
            value={pointsText}
            onChange={(e) => setPointsText(e.target.value)}
            style={{ fontFamily: "monospace", fontSize: 12, width: "100%", boxSizing: "border-box" }}
          />
        </div>
      </div>
      <div className="btn-row" style={{ marginTop: 8, justifyContent: "flex-end" }}>
        <button className="primary" onClick={run} disabled={busy}>
          {busy ? "优化中…" : "执行优化"}
        </button>
      </div>

      {error ? <p className="err" style={{ marginTop: 10 }}>{error}</p> : null}

      {result ? (
        result.ok === false ? (
          /* 【失败要说清楚是哪种失败】原先只显示一行 12.5px 的红字，
             在一堆指标里几乎看不见。而且「你的 JSON 写错了」和
             「型号没登记」是两类完全不同的失败，用户该做的处置也不同：
             前者去改输入框，后者去核对型号。这里分开讲。 */
          <div className="card" style={{ marginTop: 12, borderColor: "var(--crit)", background: "var(--bg-card-hi)" }}>
            <p style={{ margin: 0, fontWeight: 600, color: "var(--crit)" }}>
              优化未执行
            </p>
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
              {result.stats?.error ?? "优化失败"}
            </p>
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
              输入格式应为 [[a1, a2, a3, a4, a5, a6], ...]，每点 6 个关节角（单位：度）。
            </p>
          </div>
        ) : (
          <>
            <div className="metrics-row" style={{ marginTop: 14, gridTemplateColumns: "repeat(auto-fit, minmax(108px, 1fr))", rowGap: 16 }}>
              <Metric label="点数" value={result.point_count_before} unit="点" />
              <Metric label="优化后" value={result.point_count_after} unit="点" tone="ok" />
              {/* 【单位不要被挤下去】.metric .val 是 27px 粗体，一格宽度不足时
                  单位「°」会折到下一行，视觉上变成「0」和一个小横杠（就一个字）。
                  这里给单位加 nowrap，让数字和单位永远在一起。 */}
              <Metric
                label="行程节省"
                value={<span style={{ whiteSpace: "nowrap" }}>
                  {result.stats?.travel_saved_deg ?? 0}
                  <span className="unit">°</span>
                </span>}
                tone={(result.stats?.travel_saved_deg ?? 0) > 0 ? "ok" : undefined}
              />
              <Metric label="奇异点修复" value={result.stats?.singularity_fixed ?? 0} unit="个" />
              {/* 【口径】limit_clamped 按「关节超限次数」计，不是「点数」。
                  实测这组样例是 4 个点上共 7 处关节超限，标签若只写「限位夹紧」
                  会让人以为是 7 个点被夹过。单位标「处」把口径说清楚。 */}
              <Metric label="限位夹紧" value={result.stats?.limit_clamped ?? 0} unit="处" />
              <Metric label="共线点移除" value={result.stats?.points_removed ?? 0} unit="个" />
              {/* 【补上两类告警】后端 stats 里一直有 jump_warnings / velocity_warnings，
                  但界面从来没显示过。而这两个恰恰是「这段轨迹是否有问题」的关键：
                  跳变告警 = 相邻点之间单轴变化过大（多半是点位填错）；
                  超速告警 = 机器人跟不上这个节拍。
                  只显示「修复了几项」而不显示「还剩几项未解决」，等于报喜不报忧。
                  为 0 时用灰色，>0 时用橙色，让人一眼看出还有没有待处理的。 */}
              <Metric
                label="跳变告警"
                value={result.stats?.jump_warnings ?? 0}
                unit="处"
                tone={(result.stats?.jump_warnings ?? 0) > 0 ? "warn" : undefined}
              />
              <Metric
                label="超速告警"
                value={result.stats?.velocity_warnings ?? 0}
                unit="处"
                tone={(result.stats?.velocity_warnings ?? 0) > 0 ? "warn" : undefined}
              />
            </div>

            {/* 【为什么行程节省是 0】这条不是 bug，但必须解释。
                实测这组默认样例 travel_before = travel_after = 1485°，
                因为「消除往复/共线」改变的是**点的数量**，走过的路一样长；
                而限位夹紧/奇异点推离改的是点的位置，也不必然缩短总行程。
                不解释的话，看到「行程节省 0°」会以为优化没生效，
                实际上奇异点修了 1 个、限位夹了 7 个、共线点删了 2 个。
                有节省时不出现这段，避免啰嗦。 */}
            {(result.stats?.travel_saved_deg ?? 0) === 0
              && ((result.stats?.points_removed ?? 0) > 0
                  || (result.stats?.singularity_fixed ?? 0) > 0
                  || (result.stats?.limit_clamped ?? 0) > 0) ? (
              <p className="muted" style={{ margin: "8px 0 0", fontSize: 12 }}>
                行程节省为 0：本次优化删除了共线点
                {result.stats?.points_removed ?? 0} 个、
                修正奇异点 {result.stats?.singularity_fixed ?? 0} 个、
                夹紧超限关节 {result.stats?.limit_clamped ?? 0} 处，
                但各点之间走过的总路程不变（删的是中间冗余点，不是缩短路径）。
              </p>
            ) : null}

            <p className="muted" style={{ margin: "12px 0 6px", fontSize: 12 }}>
              优化后轨迹（{result.optimized?.length ?? 0} 点）
            </p>
            {/* 【格式】原先用 JSON.stringify(optimized, null, 1) —— 缩进 1 会让
                **每个数字单独占一行**：7 个点排成 42 行，代码区要滚动才能看完，
                而且六个关节值被拆散，根本没法横向对比「第 3 点和第 4 点差多少」。
                轨迹点的语义是「一点一行」，所以这里手工按点拼行：
                每个点压成一行 [a1, a2, a3, a4, a5, a6]，行数 = 点数 + 2。 */}
            <pre className="code">{formatPoints(result.optimized)}</pre>

            <p className="muted" style={{ margin: "12px 0 6px", fontSize: 12 }}>
              问题记录（{result.issues?.length ?? 0} 项）
            </p>
            {result.issues?.length ? (
              <div className="scroll">
                <table>
                  <thead>
                    <tr><th>点</th><th>关节</th><th>类型</th><th>处理</th><th>说明</th></tr>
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
              <tr><th>优化项</th><th>判据</th></tr>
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
