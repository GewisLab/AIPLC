/**
 * 赛题三类核心数据 · 数据性质说明面板
 *
 * 数据来源：GET /api/address-map 的 core_data_groups
 *
 * 【为什么这张卡片必须单独存在 —— 不是装饰】
 * 官方规则明确要求说明「哪部分自主设计、哪部分用什么工具」，
 * 且赛题 PDF 对三类核心数据标注了性质（实测 / 建模）。
 * 答辩时评委问「你们这个电流是传感器采的吗」，答案不能只在嘴上讲，
 * 要**当场指着页面上的这张表**说：
 *   运动轨迹参数 = 实测回传（孪生软件真实解算回写）
 *   驱动系统参数 = 物理建模（按器件特性曲线生成）
 *   负载状态参数 = 动力学推算（由电流相对变化量反推）
 * 主动说清边界比被问出来强得多 —— 这是加分项不是减分项。
 *
 * 【数据从哪来】
 * 后端 contract.CORE_DATA_GROUPS 是**唯一口径**，
 * 前端不硬编码第二套 —— 否则改了后端、页面还写着旧说法，
 * 答辩时两张嘴对不上。
 *
 * 【authentic 字段】
 * 后端给每组打了 authentic=true/false，明确「是不是真的采来的」。
 * 这里用它决定徽标配色（绿=实测，蓝=建模，橙=推算）。
 */

import { Panel, Pill } from "./Panel.jsx";

/** 数据性质 → 徽标样式。与单文件版 SOURCE_META 对齐。 */
const SOURCE_META = {
  实测回传: { tone: "ok", label: "实测回传" },
  物理建模: { tone: "hint", label: "物理建模" },
  动力学推算: { tone: "warn", label: "动力学推算" },
};

export function CoreDataPanel({ addressMap }) {
  const groups = addressMap?.core_data_groups ?? [];

  return (
    <Panel
      title="赛题三类核心数据 · 数据性质说明"
      right={<Pill tone="plain">官方要求 vs 我们的实现方式</Pill>}
    >
      <div className="btn-row" style={{ marginBottom: 12 }}>
        <span className="tag">
          <Pill tone="ok">实测回传</Pill> 孪生软件真实写入从站，平台按契约读回
        </span>
        <span className="tag">
          <Pill tone="hint">物理建模</Pill> 按器件规格与工况律推算
        </span>
        <span className="tag">
          <Pill tone="warn">动力学推算</Pill> 由电流相对变化量反推
        </span>
      </div>

      {groups.length ? (
        <div className="grid">
          {groups.map((g) => {
            const meta = SOURCE_META[g.source] ?? { tone: "plain", label: g.source ?? "未标注" };
            return (
              <div className="col-4" key={g.group}>
                <div
                  className="card"
                  style={{
                    background: "var(--bg-card-hi)",
                    borderLeft: `3px solid var(--${meta.tone === "ok" ? "ok"
                      : meta.tone === "hint" ? "hint"
                      : meta.tone === "warn" ? "warn" : "text-dim"})`,
                  }}
                >
                  <div className="btn-row" style={{ justifyContent: "space-between" }}>
                    <b>{g.group}</b>
                    <Pill tone={meta.tone}>{meta.label}</Pill>
                  </div>
                  <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
                    官方要求：{g.official ?? "—"}
                  </p>
                  <p className="muted" style={{ margin: "6px 0 0", fontSize: 12 }}>
                    {g.source_desc ?? ""}
                  </p>
                  <p className="muted" style={{ margin: "6px 0 0", fontSize: 11.5 }}>
                    信号：{(g.signals ?? []).join(" · ")}
                  </p>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <p className="muted" style={{ margin: 0 }}>核心数据分组加载中…</p>
      )}
    </Panel>
  );
}
