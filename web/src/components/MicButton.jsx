/**
 * 麦克风按钮 —— 挂在文本框右侧的语音输入入口
 *
 * 【为什么要单独抽一个组件，而不是各页面自己写一遍】
 * 语音输入涉及 5 个易错点：权限被拒、无麦克风、非 HTTPS、
 * 浏览器不支持、识别中要能停。每个页面各写一遍必然各自踩坑、
 * 提示文案也会不一致。这里收成一个组件，行为与文案只有一份。
 *
 * 【为什么按钮状态要分四档，而不是"听/没听"两档】
 * 现场最容易困惑的是"我按了，怎么没反应"。四档各自有明确文案：
 *   不支持 → 说明换浏览器
 *   在听   → 显示实时识别的中间文字，让人确认真的听到了
 *   出错   → 保留错误原文，直到下次点击
 *   空闲   → 正常可点
 */

import { useSpeech } from "../useSpeech.js";

export function MicButton({ onText, title = "语音输入" }) {
  const { supported, listening, interim, error, start, stop } = useSpeech({
    onResult: (text) => onText?.(text),
  });

  const tone = !supported ? "#6b7280" : listening ? "#ef4444" : "#3b82f6";
  const label = !supported ? "语音不可用" : listening ? "正在听…" : "语音输入";

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <button
        type="button"
        onClick={() => (listening ? stop() : start())}
        disabled={!supported}
        title={
          supported
            ? listening
              ? "点击结束识别"
              : "点击开始说话（说完自动结束）"
            : "当前浏览器不支持语音识别，请改用 Chrome / Edge"
        }
        style={{
          borderColor: tone,
          color: listening ? "#fff" : tone,
          background: listening ? tone : "transparent",
          fontWeight: 500,
          whiteSpace: "nowrap",
        }}
      >
        <span
          aria-hidden="true"
          style={{
            display: "inline-block",
            width: 7,
            height: 7,
            borderRadius: "50%",
            marginRight: 6,
            background: listening ? "#fff" : tone,
          }}
        />
        {label}
      </button>

      {/* 实时中间结果：证明"它真的在听"，而不是按了没反应 */}
      {listening && interim ? (
        <span
          style={{ fontSize: 11.5, color: "var(--text-dim)", maxWidth: 220 }}
          title={interim}
        >
          听到：{interim.length > 18 ? `${interim.slice(0, 18)}…` : interim}
        </span>
      ) : null}

      {error ? (
        <span
          className="err"
          style={{ fontSize: 11.5, maxWidth: 260, lineHeight: 1.45 }}
        >
          {error}
        </span>
      ) : null}
    </div>
  );
}