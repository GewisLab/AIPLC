/**
 * 通用卡片组件 —— 所有面板的外壳
 *
 * 【为什么单独一层】
 * 原单文件页面里每个面板都重复一遍
 * 「卡片容器 + 标题 + 右侧操作区」的 HTML。这里收成一个组件，
 * 新面板只需要写内容，不用再复制粘贴外壳。
 */

export function Panel({ title, right, children, className = "" }) {
  return (
    <section className={`card ${className}`}>
      <h2>
        <span>{title}</span>
        {right ? <span>{right}</span> : null}
      </h2>
      {children}
    </section>
  );
}

/** 状态徽标。tone 取 ok / bad / warn / hint / plain。 */
export function Pill({ tone = "plain", children }) {
  return <span className={`pill ${tone === "plain" ? "" : tone}`}>{children}</span>;
}

/** 单个指标块：大数字 + 单位 + 标签。 */
export function Metric({ label, value, unit, tone }) {
  return (
    <div className="metric">
      <span className="val" style={tone ? { color: `var(--${tone})` } : undefined}>
        {value}
        {unit ? <span className="unit">{unit}</span> : null}
      </span>
      <span className="lbl">{label}</span>
    </div>
  );
}

/** 空状态提示，避免面板在无数据时是一片空白。 */
export function Empty({ text = "暂无数据" }) {
  return <p className="muted" style={{ margin: "8px 0" }}>{text}</p>;
}
