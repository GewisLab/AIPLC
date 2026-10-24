/**
 * 通用卡片组件 —— 所有面板的外壳
 *
 * 【为什么单独一层】
 * 原单文件页面里每个面板都重复一遍
 * 「卡片容器 + 标题 + 右侧操作区」的 HTML。这里收成一个组件，
 * 新面板只需要写内容，不用再复制粘贴外壳。
 *
 * 【可访问性说明】
 * 屏幕阅读器只能读出元素的「可访问名称」，
 * 所以纯视觉的徽标/装饰元素必须显式告诉读屏它代表什么，
 * 否则读屏只会念出「徽标」两个字，等于完全没信息。
 */

import { cloneElement, useId } from "react";

export function Panel({ title, right, children, className = "" }) {
  return (
    <section className={`card ${className}`} aria-label={title}>
      <h2>
        <span>{title}</span>
        {right ? <span>{right}</span> : null}
      </h2>
      {children}
    </section>
  );
}

/**
 * 状态徽标。tone 取 ok / bad / warn / hint / plain。
 *
 * 【role="status" 的作用】
 * role="status" 是一条「礼貌型实时区域」—— 内容变化时读屏会立刻播报，
 * 但不会打断读屏正在念的内容。
 * 用来播报连接状态、AI 可用性这类「状态变了但用户没主动操作」的信息最合适。
 *
 * 【aria-label 为什么必要】
 * 徽标里的 <i className="dot" /> 是纯装饰圆点，
 * 读屏会把它念成「项目符号」或直接跳过，
 * 所以真正的状态含义必须放在 aria-label 上。
 */
export function Pill({ tone = "plain", children, label, live = false }) {
  return (
    <span
      className={`pill ${tone === "plain" ? "" : tone}`}
      role={live ? "status" : undefined}
      aria-label={label}
    >
      {children}
    </span>
  );
}

/** 单个指标块：大数字 + 单位 + 标签。 */
export function Metric({ label, value, unit, tone, speak }) {
  return (
    <div className="metric">
      <span className="val" style={tone ? { color: `var(--${tone})` } : undefined}>
        {value}
        {unit ? <span className="unit">{unit}</span> : null}
      </span>
      <span className="lbl">{label}</span>
      {/* speak：给读屏用的完整读法，如「10.5 赫兹」；
          不传就不额外播报（普通数字读屏本身能读对） */}
      {speak ? <span className="sr-only">{speak}</span> : null}
    </div>
  );
}

/**
 * 表单字段容器 —— label 与控件自动关联。
 *
 * 【为什么必须做这件事】
 * 原来的写法是：
 *     <div className="field"><label>PLC 型号</label><select>...</select></div>
 * label 和 select **只是视觉上挨着**，DOM 上没有任何关联。
 * 读屏软件会：
 *   1. 读到 select 时念不出它叫什么名字；
 *   2. 退而念第一个 option 的文字 ——
 *      我们的页面里它会念「西门子 S7-1200西门子 S7-1500三菱 FX5U汇川 H3U」，
 *      一长串型号，用户完全不知道这是「PLC 型号」选择框。
 *
 * 【怎么解决】
 * 用 useId() 生成稳定唯一的 id，label 的 htmlFor 指向它、
 * 控件的 id 指向同一个值 —— 这是 W3C 官方的「显式关联」做法。
 *
 * 【为什么用 useId 而不是手写 id】
 * 手写 id 在同一组件被复用多次时会撞车（重复 id 是无效 HTML），
 * useId 由 React 保证每次渲染稳定且全局唯一。
 *
 * 用法：
 *   <Field label="PLC 型号">
 *     <select value={plc} onChange={...}>...</select>
 *   </Field>
 */
export function Field({ label, children, hint, ...rest }) {
  const id = useId();
  const hintId = `${id}-hint`;
  // children 必须是单个元素 —— 我们要把 id 注入进去
  const control = cloneElement(children, {
    id,
    "aria-describedby": hint ? hintId : undefined,
  });

  return (
    <div className="field" {...rest}>
      <label htmlFor={id}>{label}</label>
      {control}
      {hint ? (
        <span id={hintId} className="muted" style={{ fontSize: 11.5 }}>
          {hint}
        </span>
      ) : null}
    </div>
  );
}

/** 空状态提示，避免面板在无数据时是一片空白。 */
export function Empty({ text = "暂无数据" }) {
  return <p className="muted" style={{ margin: "8px 0" }}>{text}</p>;
}
