/**
 * 历史曲线画布 —— 带时间轴与报警区间标注
 *
 * 【与实时曲线的区别】
 * 实时曲线：x 轴是**序号**（最近 60 帧），看的是「现在波动如何」。
 * 历史曲线：x 轴是**时间戳**，看的是「过去这段时间怎么变的」。
 *
 * 【为什么必须带报警区间标注】
 * 单文件版在曲线上把报警发生的时段用浅红/浅橙底色标出来。
 * 这不是装饰 —— 评委问「你们能识别故障吗」时，
 * 指着曲线上那段红底说「这就是检测到过热的那 3 分钟」，
 * 比任何文字都有说服力。这是答辩取证的关键视觉。
 *
 * 【数据来源】GET /api/history?hours=N&limit=3000
 * 返回的 points[] 每项含 ts（秒级时间戳）与各传感器值、
 * 以及 alarm_worst（该时刻的最高报警级别）。
 */

import { useEffect, useRef } from "react";

/** 报警级别 → 底色（与单文件版一致） */
const LV_COLOR = {
  CRITICAL: "rgba(220,38,38,.12)",
  WARNING: "rgba(249,115,22,.12)",
};

export function HistoryChart({
  points,
  field,        // 取哪个字段：'temp' | 'curr'
  color,
  unit,
  height = 180,
  rangeHours = 1,   // 影响 X 轴标签格式（≥24h 显示日期）
  label = "历史曲线",
}) {
  const canvasRef = useRef(null);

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
      if (c.width !== pw || c.height !== ph) {
        c.width = pw;
        c.height = ph;
      }
      const ctx = c.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, height);

      const pts = points ?? [];
      const vals = pts
        .map((p) => p[field])
        .filter((v) => v !== null && v !== undefined);
      if (vals.length < 2) {
        ctx.fillStyle = "#9ca3af";
        ctx.font = "12px sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("暂无数据", w / 2 - 30, height / 2);
        return;
      }

      let min = Math.min(...vals);
      let max = Math.max(...vals);
      if (max - min < 1e-6) {
        min -= 1;
        max += 1;
      }
      const pad = (max - min) * 0.12;
      min -= pad;
      max += pad;

      const t0 = pts[0].ts;
      const t1 = pts[pts.length - 1].ts;
      const PAD_L = 44;
      const PAD_B = 20;
      const plotW = w - PAD_L - 6;
      const plotH = height - PAD_B - 8;

      // 横向网格 + Y 轴刻度
      ctx.strokeStyle = "#eef1f5";
      ctx.lineWidth = 1;
      ctx.fillStyle = "#9ca3af";
      ctx.font = "10px sans-serif";
      ctx.textAlign = "right";
      for (let i = 0; i <= 4; i++) {
        const v = max - ((max - min) * i) / 4;
        const y = 8 + (plotH * i) / 4;
        ctx.beginPath();
        ctx.moveTo(PAD_L, y);
        ctx.lineTo(w - 6, y);
        ctx.stroke();
        ctx.fillText(v.toFixed(1), PAD_L - 4, y + 3);
      }

      // X 轴时间标签（最多 4 个，避免拥挤）
      ctx.textAlign = "center";
      const nLab = Math.min(4, pts.length);
      for (let i = 0; i < nLab; i++) {
        const idx = Math.floor((i * (pts.length - 1)) / Math.max(nLab - 1, 1));
        const ts = pts[idx].ts;
        const x = PAD_L + (plotW * idx) / (pts.length - 1);
        let label;
        if (rangeHours >= 24) {
          const d = new Date(ts * 1000);
          label =
            `${d.getMonth() + 1}/${d.getDate()} ` +
            `${String(d.getHours()).padStart(2, "0")}:` +
            `${String(d.getMinutes()).padStart(2, "0")}`;
        } else {
          label = new Date(ts * 1000).toLocaleTimeString("zh-CN", {
            hour12: false,
            hour: "2-digit",
            minute: "2-digit",
          });
        }
        ctx.fillStyle = "#9ca3af";
        ctx.fillText(label, x, height - 5);
      }

      // 曲线 + 报警区间标注
      ctx.save();
      ctx.beginPath();
      ctx.rect(PAD_L, 8, plotW, plotH);
      ctx.clip();

      // 把报警发生的时段用浅红/浅橙底标出来 —— 一眼看出故障窗口
      let segStart = -1;
      for (let i = 0; i < pts.length; i++) {
        const lv = pts[i].alarm_worst;
        const bad = lv && lv !== "NORMAL";
        if (bad && segStart < 0) segStart = i;
        if ((!bad || i === pts.length - 1) && segStart >= 0) {
          const x1 = PAD_L + (plotW * segStart) / (pts.length - 1);
          const x2 = PAD_L + (plotW * i) / (pts.length - 1);
          ctx.fillStyle =
            LV_COLOR[pts[segStart].alarm_worst] ?? "rgba(249,115,22,.12)";
          ctx.fillRect(x1, 8, Math.max(x2 - x1, 2), plotH);
          segStart = -1;
        }
      }

      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      let started = false;
      pts.forEach((p, i) => {
        const v = p[field];
        if (v === null || v === undefined) return;
        const x = PAD_L + (plotW * i) / (pts.length - 1);
        const y = 8 + plotH * (1 - (v - min) / (max - min));
        started ? ctx.lineTo(x, y) : (ctx.moveTo(x, y), (started = true));
      });
      ctx.stroke();
      ctx.restore();

      // 单位标注
      ctx.fillStyle = color;
      ctx.font = "11px sans-serif";
      ctx.textAlign = "left";
      ctx.fillText(unit, PAD_L + 2, 8);
    };

    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(draw);
    };
    schedule();
    const onResize = () => schedule();
    window.addEventListener("resize", onResize);
    return () => {
      if (raf) cancelAnimationFrame(raf);
      window.removeEventListener("resize", onResize);
    };
  }, [points, field, color, unit, height, rangeHours]);

  return (
    <canvas
      ref={canvasRef}
      style={{ width: "100%", height, display: "block" }}
      role="img"
      aria-label={`${label}，单位 ${unit}，共 ${points?.length ?? 0} 个数据点，时间范围最近 ${rangeHours} 小时`}
    />
  );
}
