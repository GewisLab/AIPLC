/**
 * 设备档案与连接管理面板 —— 多设备切换、一键连接/断开、孪生联调
 *
 * 数据来源：
 *   /api/connection/profiles    设备档案列表
 *   /api/connection/status      连接状态总览
 *   POST /api/connection/connect      连接指定设备
 *   POST /api/connection/disconnect   断开
 *   POST /api/connection/connect-all  连接全部（≥3 台设备指标）
 *   POST /api/connection/twin         一键切到数字孪生（1502）
 *
 * 【为什么是「档案」而不是裸输入框】
 * 一个设备 = IP + 端口 + 从站号 + 型号 + 寄存器映射 + 字节序 一整组参数。
 * 赛前配好锁定，现场点一下就切换，不用在压力下现场敲 IP。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";

const ROLE_TONE = { plc: "ok", robot: "hint", sensor: "warn", twin: "bad" };

export function DevicePanel({ onChanged }) {
  const [profiles, setProfiles] = useState(null);
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [form, setForm] = useState({
    name: "", host: "127.0.0.1", port: 502, slave_id: 1,
    role: "plc", model: "siemens_s7_1200",
  });

  async function refresh() {
    try {
      const [p, s] = await Promise.all([api.profiles(), api.get("/api/connection/status")]);
      setProfiles(p);
      setStatus(s);
      onChanged?.();
    } catch { /* 保持上一次数据，避免面板闪空 */ }
  }

  useEffect(() => { refresh(); }, []);

  async function act(key, fn) {
    setBusy(key);
    setMsg("");
    try {
      const r = await fn();
      setMsg(r?.error ?? r?.message ?? "操作完成");
      await refresh();
    } catch (e) {
      setMsg(`操作失败：${e.message}`);
    } finally {
      setBusy("");
    }
  }

  async function addProfile() {
    if (!form.name.trim()) { setMsg("请填写设备名称"); return; }
    setBusy("add");
    setMsg("");
    try {
      const r = await api.post("/api/connection/profiles", form);
      setMsg(r.error ?? `已保存档案「${form.name}」`);
      if (!r.error) { setForm({ ...form, name: "" }); await refresh(); }
    } catch (e) {
      setMsg(`保存失败：${e.message}`);
    } finally {
      setBusy("");
    }
  }

  const list = profiles?.profiles ?? [];
  const current = profiles?.current_id;

  return (
    <Panel
      title="设备联调"
      right={
        <Pill tone={profiles?.meets_min ? "ok" : "warn"}>
          {profiles?.count ?? 0} 台档案（要求 ≥{profiles?.min_required ?? 3}）
        </Pill>
      }
    >
      <div className="btn-row" style={{ marginBottom: 12 }}>
        <button className="primary" onClick={() => act("all", () => api.connectAll())} disabled={busy === "all"}>
          连接全部设备
        </button>
        <button onClick={() => act("twin", () => api.switchToTwin())} disabled={busy === "twin"}>
          一键切到数字孪生（1502）
        </button>
        <button className="danger" onClick={() => act("disc", () => api.disconnect(false))} disabled={busy === "disc"}>
          断开当前设备
        </button>
      </div>
      {msg ? <p className="muted" style={{ margin: "0 0 10px", fontSize: 12.5 }}>{msg}</p> : null}

      {list.length ? (
        <table>
          <thead>
            <tr><th>设备</th><th>角色</th><th>目标</th><th>型号</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            {list.map((p) => (
              <tr key={p.id}>
                <td>
                  {p.name}
                  {p.id === current ? <span className="tag read" style={{ marginLeft: 6 }}>当前</span> : null}
                </td>
                <td><Pill tone={ROLE_TONE[p.role] ?? "plain"}>{p.role_name ?? p.role}</Pill></td>
                <td className="mono" style={{ fontSize: 12 }}>{p.host}:{p.port}#{p.slave_id}</td>
                <td className="muted" style={{ fontSize: 12 }}>{p.model}</td>
                <td><Pill tone={p.enabled ? "ok" : "plain"}>{p.enabled ? "启用" : "停用"}</Pill></td>
                <td>
                  <button
                    style={{ padding: "3px 9px", fontSize: 12 }}
                    disabled={busy === `c-${p.id}`}
                    onClick={() => act(`c-${p.id}`, () => api.connect({ profile_id: p.id }))}
                  >
                    连接
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <Empty text="暂无设备档案" />
      )}

      <h2 style={{ marginTop: 18 }}>新增设备档案</h2>
      <div className="btn-row" style={{ alignItems: "flex-end" }}>
        <div className="field" style={{ flex: 2, minWidth: 160 }}>
          <label>设备名称</label>
          <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="例如：现场西门子PLC" />
        </div>
        <div className="field">
          <label>IP 地址</label>
          <input value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} />
        </div>
        <div className="field" style={{ width: 96 }}>
          <label>端口</label>
          <input type="number" value={form.port} onChange={(e) => setForm({ ...form, port: Number(e.target.value) })} />
        </div>
        <div className="field" style={{ width: 96 }}>
          <label>从站号</label>
          <input type="number" value={form.slave_id} onChange={(e) => setForm({ ...form, slave_id: Number(e.target.value) })} />
        </div>
        <div className="field">
          <label>角色</label>
          <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
            <option value="plc">PLC</option>
            <option value="robot">机器人</option>
            <option value="sensor">传感器</option>
          </select>
        </div>
        <button className="primary" onClick={addProfile} disabled={busy === "add"}>保存档案</button>
      </div>

      {status ? (
        <table style={{ marginTop: 14 }}>
          <tbody>
            <tr>
              <td className="muted">当前目标</td>
              <td className="mono">{status.current_target ?? status.target ?? "—"}</td>
              <td className="muted">协议</td>
              <td>{status.protocol ?? "Modbus TCP"}</td>
            </tr>
            <tr>
              <td className="muted">在线设备</td>
              <td className="num mono">{status.connected_count ?? status.connected ?? 0}</td>
              <td className="muted">时序误差</td>
              <td className="num mono">{status.timing_error_ms != null ? `${status.timing_error_ms} ms` : "—"}</td>
            </tr>
          </tbody>
        </table>
      ) : null}
    </Panel>
  );
}
