/**
 * AIPLC 前端主组件
 *
 * 【页面组织】
 * 单页 + 顶部页签切换，而不是长滚动页。原因：
 *   1. 车间大屏/投影时一屏放不下所有面板，页签让演示聚焦；
 *   2. 报警页、智能体页这类「要人盯着的」应该能独立占满全屏；
 *   3. 移动端不会出现横向滚动的灾难。
 *
 * 【数据流】
 *   - WebSocket 推 /api/data/latest 同源数据 → 关节、传感器、状态实时刷新
 *   - 其余接口按页签挂载时拉取，切页签不重复请求（useEffect 依赖页签）
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { api, openSocket } from "./api.js";
import { Panel, Pill } from "./components/Panel.jsx";
import { DeviceStatus } from "./components/DeviceStatus.jsx";
import { JointMotion } from "./components/JointMotion.jsx";
import { SensorPanel } from "./components/SensorPanel.jsx";
import { AgentPanel } from "./components/AgentPanel.jsx";
import { AlarmPanel } from "./components/AlarmPanel.jsx";
import { DevicePanel } from "./components/DevicePanel.jsx";
import { KnowledgePanel } from "./components/KnowledgePanel.jsx";
import { ControlPanel } from "./components/ControlPanel.jsx";
import { AddressTable } from "./components/AddressTable.jsx";
import { TrajectoryPanel } from "./components/TrajectoryPanel.jsx";
import { ConsistencyPanel } from "./components/ConsistencyPanel.jsx";
import { CoordinatedPanel } from "./components/CoordinatedPanel.jsx";
import { TrendPanel } from "./components/TrendPanel.jsx";
import { SpeakPanel } from "./components/SpeakPanel.jsx";
import { ChartPanel } from "./components/ChartPanel.jsx";
import { CoreDataPanel } from "./components/CoreDataPanel.jsx";
import { PerfPanel } from "./components/PerfPanel.jsx";

const TABS = [
  { key: "monitor", label: "运行监控" },
  { key: "agent", label: "工业智能体" },
  { key: "motion", label: "运动学与优化" },
  { key: "consistency", label: "一致性验证" },
  { key: "alarm", label: "诊断与报警" },
  { key: "device", label: "设备联调" },
  { key: "coordinated", label: "多设备协同" },
  { key: "trend", label: "趋势与导出" },
  { key: "speak", label: "中文口令" },
  { key: "knowledge", label: "知识服务" },
  { key: "control", label: "控制与日志" },
];

export default function App() {
  const [tab, setTab] = useState("monitor");
  const [status, setStatus] = useState(null);
  const [latest, setLatest] = useState(null);
  const [caps, setCaps] = useState(null);
  const [addressMap, setAddressMap] = useState(null);
  const [wsOk, setWsOk] = useState(false);
  const [aiStatus, setAiStatus] = useState(null);
  // 最近一次指令下发的实测耗时（官方要求 ≤100ms，由控制面板上报）
  const [lastCmdMs, setLastCmdMs] = useState(null);
  const cleanupRef = useRef(null);

  // ---- 一次性拉取的静态数据 ----
  useEffect(() => {
    api.status().then(setStatus).catch(() => {});
    api.agentCapabilities().then(setCaps).catch(() => {});
    api.addressMap().then(setAddressMap).catch(() => {});
    api.aiStatus().then(setAiStatus).catch(() => {});
  }, []);

  // ---- WebSocket 实时推送 ----
  useEffect(() => {
    cleanupRef.current = openSocket(
      (frame) => {
        setLatest(frame);
        // 帧里带的连接状态一并更新，避免再打一次 /api/status
        if (frame.connected !== undefined) {
          setStatus((s) => (s ? { ...s, connected: frame.connected } : s));
        }
      },
      setWsOk,
    );
    return () => cleanupRef.current?.();
  }, []);

  // ---- 状态轮询兜底：WebSocket 断了也不能让页面变成死的 ----
  useEffect(() => {
    if (wsOk) return;
    const t = setInterval(() => {
      api.status().then(setStatus).catch(() => {});
      api.latest().then(setLatest).catch(() => {});
    }, 2000);
    return () => clearInterval(t);
  }, [wsOk]);

  const refreshStatus = useCallback(() => {
    api.status().then(setStatus).catch(() => {});
  }, []);

  const sensors = latest?.sensors ?? {};
  const joints = latest?.joints ?? {};

  return (
    <div className="app">
      <header className="topbar">
        <div>
          <h1>AI+工业机器人数智化监控平台</h1>
          <div className="sub">
            Modbus TCP 全链路通信 · 工业控制 AI 智能体 · 数字孪生联调
          </div>
        </div>
        <div className="btn-row">
          <Pill tone={wsOk ? "ok" : "bad"}>
            <i className="dot" />
            {wsOk ? "实时推送中" : "推送断开"}
          </Pill>
          <Pill tone={status?.connected ? "ok" : "bad"}>
            {status?.device_name ?? "设备"} · {status?.target ?? "—"}
          </Pill>
          <Pill tone={aiStatus?.available ? "ok" : "warn"}>
            {aiStatus?.available ? `AI：${aiStatus.model ?? "已接入"}` : "AI：关键词兜底"}
          </Pill>
        </div>
      </header>

      <nav className="btn-row" style={{ marginBottom: 14 }}>
        {TABS.map((t) => (
          <button
            key={t.key}
            className={tab === t.key ? "primary" : ""}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      {tab === "monitor" && (
        <div className="grid">
          <div className="col-12"><DeviceStatus status={status} /></div>
          <div className="col-12"><CoreDataPanel addressMap={addressMap} /></div>
          <div className="col-7"><JointMotion latest={latest} /></div>
          <div className="col-5"><SensorPanel latest={latest} /></div>
          <div className="col-12"><ChartPanel latest={latest} /></div>
          <div className="col-12"><AddressTable addressMap={addressMap} /></div>
        </div>
      )}

      {tab === "agent" && (
        <div className="grid">
          <div className="col-12"><AgentPanel caps={caps} /></div>
        </div>
      )}

      {tab === "motion" && (
        <div className="grid">
          <div className="col-12"><TrajectoryPanel /></div>
        </div>
      )}

      {tab === "consistency" && (
        <div className="grid">
          <div className="col-12"><ConsistencyPanel /></div>
        </div>
      )}

      {tab === "alarm" && (
        <div className="grid">
          <div className="col-12"><AlarmPanel status={status} onRefresh={refreshStatus} /></div>
        </div>
      )}

      {tab === "device" && (
        <div className="grid">
          <div className="col-12"><DevicePanel onChanged={refreshStatus} /></div>
        </div>
      )}

      {tab === "coordinated" && (
        <div className="grid">
          <div className="col-12"><CoordinatedPanel /></div>
        </div>
      )}

      {tab === "trend" && (
        <div className="grid">
          <div className="col-12"><TrendPanel /></div>
        </div>
      )}

      {tab === "speak" && (
        <div className="grid">
          <div className="col-12"><SpeakPanel /></div>
        </div>
      )}

      {tab === "knowledge" && (
        <div className="grid">
          <div className="col-12"><KnowledgePanel /></div>
        </div>
      )}

      {tab === "control" && (
        <div className="grid">
          <div className="col-6"><ControlPanel latest={latest} onCmdMs={setLastCmdMs} /></div>
          <div className="col-6">
            <PerfPanel status={{ ...status, last_cmd_ms: lastCmdMs }} />
          </div>
          <div className="col-6">
            <Panel title="实时数据帧（原始）">
              <p className="muted" style={{ margin: "0 0 8px", fontSize: 12 }}>
                未经加工的采集帧，用于现场核对「页面显示的值就是从设备读到的值」
              </p>
              <pre className="code">{JSON.stringify(latest, null, 2)}</pre>
            </Panel>
          </div>
          <div className="col-12">
            <Panel title="关节角（JSON）">
              <pre className="code" style={{ maxHeight: 200 }}>{JSON.stringify(joints, null, 2)}</pre>
            </Panel>
          </div>
          <div className="col-12">
            <Panel title="传感器（JSON）">
              <pre className="code" style={{ maxHeight: 200 }}>{JSON.stringify(sensors, null, 2)}</pre>
            </Panel>
          </div>
        </div>
      )}
    </div>
  );
}
