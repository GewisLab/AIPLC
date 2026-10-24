/**
 * 实时曲线画布 —— 通用组件（单条曲线）
 *
 * 【为什么要有这个组件】
 * 单文件版用 6 个 <canvas> + 4 个全局函数（drawChart/paintChart/
 * drawHistChart/paintHistChart）+ 一个 CHART_REGISTRY 全局表来管理。
 * React 版里全局可变状态是反模式（多实例会互相踩、卸载不干净），
 * 所以改成：**每个曲线一个组件实例**，数据与画布都是组件私有的。
 *
 * 【绘制逻辑与单文件版逐行对齐】
 * 画法本身（网格、Y 轴自适应、当前值圆点、单位标注）照搬单文件版，
 * 因为那些是**视觉规格**不是业务逻辑 —— 两边画得不一样会造成
 * 「切到 React 版后曲线样式变了」的困惑。
 * 变的只是**驱动方式**：
 *   单文件版：全局 buffer → 全局 registry → rAF 统一重绘
 *   React 版：props.data 变化 → useEffect 重绘（React 本身就是调度器）
 *
 * 【为什么要 rAF + 尺寸不变就不重设 canvas 宽高】
 * 这两点是单文件版踩过的坑，直接继承：
 *  1. rAF 节流：WebSocket 10Hz 推送，若每帧都重绘 6 张 canvas 会浪费主线程。
 *  2. 重设 canvas.width/height 会**清空整块画布并复位变换矩阵** ——
 *     频繁重设是「曲线偶发闪一下」的根源。所以尺寸没变就不动它。
 */

import { useEffect, useRef } from "react";

/**
 * @param data    数值数组（实时曲线的缓冲，或历史曲线的取值序列）
 * @param color   线条颜色
 * @param unit    单位标注
 * @param height  画布逻辑高度（px）
 * @param maxPoints 实时曲线的横轴总格数（数据不足时曲线只画左侧一段）
 * @param label   指标名称 —— 用于给读屏描述这张图画的是什么
 */
export function SparkChart({ data, color, unit, height = 150, maxPoints = 60, label = "指标" }) {
  const canvasRef = useRef(null);
  /**
   * 最新数据存 ref —— 画布的 effect 只在挂载时跑一次，
   * 每次数据变化时由下面的第二个 effect 触发重绘。
   *
   * 【为什么不把 data 放进主 effect 的依赖】
   * 那样会让 effect 每次数据变化都重跑（重新注册 resize 监听、
   * 重新绑定 rAF），10Hz 下是纯浪费。
   * 拆成两个 effect：一个管「画布生命周期」，一个管「数据变了就重画」。
   */
  const dataRef = useRef(data);
  dataRef.current = data;
  /** 指向主 effect 内部的 schedule()，供「数据变了」那个 effect 调用 */
  const scheduleRef = useRef(null);

  // ---- 画布生命周期（只跑一次）----
  useEffect(() => {
    const c = canvasRef.current;
    if (!c) return;
    let raf = 0;
    const draw = () => {
      raf = 0;
      const dpr = window.devicePixelRatio || 1;
      const w = c.clientWidth;
      if (!w) return;
      const pw = Math.round(w * dpr);
      const ph = Math.round(height * dpr);
      // 尺寸没变就不重设 —— 重设会清空画布并复位变换，是闪烁的根源
      if (c.width !== pw || c.height !== ph) {
        c.width = pw;
        c.height = ph;
      }
      const ctx = c.getContext("2d");
      // setTransform 每次重置变换矩阵，比 scale 叠加可靠
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, height);

      const vals = (dataRef.current ?? []).filter(
        (v) => v !== null && v !== undefined,
      );
      if (vals.length < 2) return;

      // 取数据范围，留 10% 余量避免曲线贴边
      let min = Math.min(...vals);
      let max = Math.max(...vals);
      if (max - min < 1e-6) {
        min -= 1;
        max += 1;
      }
      const pad = (max - min) * 0.1;
      min -= pad;
      max += pad;

      // 网格
      ctx.strokeStyle = "#eef1f5";
      ctx.lineWidth = 1;
      for (let i = 1; i < 4; i++) {
        const y = (height / 4) * i;
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(w, y);
        ctx.stroke();
      }

      // 曲线
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      vals.forEach((v, i) => {
        const x = (w / (maxPoints - 1)) * i;
        const y = height - ((v - min) / (max - min)) * height;
        i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
      });
      ctx.stroke();

      // 当前值：末端圆点 + 数值
      const last = vals[vals.length - 1];
      const ly = height - ((last - min) / (max - min)) * height;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(w - 4, ly, 3, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#6b7280";
      ctx.font = "11px sans-serif";
      ctx.textAlign = "left";
      ctx.fillText(unit, 4, 12);
    };

    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(draw);
    };
    // 把 schedule 挂到 ref 上，供第二个 effect 调用
    scheduleRef.current = schedule;

    schedule();

    // 窗口尺寸变化时重画（canvas 是 CSS 像素，内部按 dpr 放大）
    const onResize = () => schedule();
    window.addEventListener("resize", onResize);
    return () => {
      if (raf) cancelAnimationFrame(raf);
      window.removeEventListener("resize", onResize);
      scheduleRef.current = null;
    };
  }, [color, unit, height, maxPoints]);

  // ---- 数据变了就重绘（只依赖 data 的引用）----
  // ⚠️ 这里必须依赖 **引用**而不是内容 ——
  // ChartPanel 每次 push 都产生新数组（这是让 effect 能感知变化的关键）。
  useEffect(() => {
    scheduleRef.current?.();
  }, [data]);

  /**
   * 算给读屏用的描述文本。
   * canvas 是纯像素，读屏一个字都读不到，
   * 所以要把「这是什么 / 多少 / 什么范围」手动写进 aria-label。
   */
  const vals = (data ?? []).filter((v) => v !== null && v !== undefined);
  const current = vals.length ? vals[vals.length - 1] : "无数据";
  const rangeText = vals.length
    ? `${Math.min(...vals)} ~ ${Math.max(...vals)}`
    : "无数据";

  return (
    <canvas
      ref={canvasRef}
      style={{ width: "100%", height, display: "block" }}
      role="img"
      aria-label={`${label}实时曲线，单位 ${unit}，当前 ${current}，区间 ${rangeText}`}
    />
  );
}
