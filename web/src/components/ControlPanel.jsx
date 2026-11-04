/**
 * 控制面板 —— 机器人启停、夹爪、现场外设、物料信号
 *
 * 数据来源：
 *   POST /api/command                    机器人启停 / 夹爪
 *   POST /api/connection/peripheral      指示灯 / 风扇
 *   WS   /api/data/latest 同源数据        物料信号（material_arrived）
 *
 * 【为什么写操作要单独一个面板】
 * 控制类按钮集中在一处、互不靠近，是为了降低误触概率 ——
 * 工业现场误启动机器人不是「刷新一下页面」能挽回的事。
 *
 * 【物料信号为什么要在这儿】
 * 单文件版把它放在控制面板（id="mat"）：
 * 「物料已到位 / 未到位」是**料流工艺**的一部分 ——
 * 演示时讲「物料到位 → 夹爪夹取 → 搬运 → 放到位」这一条链，
 * 物料状态和夹爪按钮看在一起才说得通。
 * ⚠️ 第一版移植时漏了它 —— 现场演示链条会缺一环。
 */

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Panel, Pill } from "./Panel.jsx";

const COMMANDS = [
  { key: "robot_on", label: "启动机器人", cls: "ok" },
  { key: "robot_off", label: "停止机器人", cls: "danger" },
  { key: "gripper_close", label: "夹爪闭合", cls: "primary" },
  { key: "gripper_open", label: "夹爪张开", cls: "primary" },
  // ★★【2026-10-30 12:30】换刀与一键闭环（孪生侧 v30-20261030-1230 对齐）
  //   · tool_change（4019）：两态自动 —— 末端光杆 ⇒ 装；已装 ⇒ 取下放回
  //   · full_cycle（4020）：一键闭环 装刀→搬运→取刀→回原点，全程约 3~5 分钟
  //     （HTTP 立即返回受理；进度看「孪生状态」面板 HR206 变化）
  // ★★【2026-11-04 v31 常驻守护】这两个按钮**直接驱动机器人**：
  //   Sim IPT 里点一次【启动】武装后，无需再碰 Sim IPT；
  //   未武装时后端会自动代点【启动】（方案B），失败才提示手动。
  { key: "tool_change", label: "换刀(装/取)", cls: "primary" },
  { key: "full_cycle", label: "一键闭环", cls: "ok" },
];

const PERIPHERALS = [
  { key: "indicator_light", label: "现场指示灯" },
  { key: "fan", label: "风扇" },
];

export function ControlPanel({ latest, onCmdMs }) {
  const [busy, setBusy] = useState("");
  const [log, setLog] = useState([]);
  const [peri, setPeri] = useState({});
  // ★【2026-11-04 v31 常驻守护】孪生守护状态（HR214 心跳判活）
  //   armed: true=待命（按钮直驱） / false=离线（将自动代点） / null=未知
  const [twin, setTwin] = useState(null);

  // 每 2s 轮询孪生命令通道状态（armed 由后端按心跳前后比对得出）
  useEffect(() => {
    let stop = false;
    async function poll() {
      try {
        const r = await api.get("/api/twin/pickplace/status");
        if (!stop) setTwin(r);
      } catch {
        /* 后端未连设备时静默，保留上次状态 */
      }
    }
    poll();
    const t = setInterval(poll, 2000);
    return () => { stop = true; clearInterval(t); };
  }, []);

  function append(text, ok = true) {
    const t = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    setLog((prev) => [{ t, text, ok }, ...prev].slice(0, 12));
  }

  async function send(cmd) {
    setBusy(cmd.key);
    try {
      const r = await api.command(cmd.key);
      append(r.error ? `${cmd.label} 失败：${r.error}` : `${cmd.label} 成功`, !r.error);
      // 【指标自证】把本次指令下发的实测耗时上报给上层，
      // 由「性能指标」面板显示（官方要求 ≤100ms）。
      // 单文件版也是这么做的（app.js 里 getElementById('cmdMs')）。
      if (r.elapsed_ms != null) onCmdMs?.(r.elapsed_ms);
    } catch (e) {
      append(`${cmd.label} 异常：${e.message}`, false);
    } finally {
      setBusy("");
    }
  }

  async function togglePeripheral(device) {
    const next = !peri[device];
    setBusy(`p-${device}`);
    try {
      const r = await api.peripheral(device, next);
      if (!r.error) {
        setPeri((p) => ({ ...p, [device]: next }));
        append(`${PERIPHERALS.find((x) => x.key === device)?.label} ${next ? "开启" : "关闭"}`);
      } else {
        append(`${device} 控制失败：${r.error}`, false);
      }
    } catch (e) {
      append(`${device} 异常：${e.message}`, false);
    } finally {
      setBusy("");
    }
  }

  const materialArrived = latest?.material_arrived;

  return (
    <Panel title="控制面板">
      {/* ★ 孪生守护状态（v31）：待命 ⇒ 下方按钮直接驱动机器人 */}
      <div className="btn-row" style={{ alignItems: "center", marginBottom: 8 }}>
        <Pill tone={twin?.armed ? "ok" : twin?.armed === false ? "bad" : "plain"}>
          {twin?.armed
            ? "孪生守护：待命"
            : twin?.armed === false
              ? "孪生守护：离线（下发时自动代点）"
              : "孪生守护：状态未知"}
        </Pill>
        <span className="muted" style={{ fontSize: 12 }}>
          {twin?.armed
            ? "点下方按钮机器人直接动，无需打开 Sim IPT"
            : "首次使用：在 Sim IPT 点一次【启动】，或直接点按钮（自动代点）"}
        </span>
      </div>
      <p className="muted" style={{ margin: "0 0 8px", fontSize: 12 }}>机器人控制</p>
      <div className="btn-row">
        {COMMANDS.map((c) => (
          <button key={c.key} className={c.cls} onClick={() => send(c)} disabled={busy === c.key}>
            {c.label}
          </button>
        ))}
      </div>

      {/* 物料信号（单文件版 id="mat"）—— 料流工艺的一环 */}
      <p className="muted" style={{ margin: "16px 0 8px", fontSize: 12 }}>物料信号</p>
      <div className="btn-row" style={{ alignItems: "center" }}>
        <Pill tone={materialArrived ? "ok" : "plain"}>
          {materialArrived ? "物料已到位" : "物料未到位"}
        </Pill>
        <span className="muted" style={{ fontSize: 12 }}>
          Coil 0 · 只读 —— 到位后夹爪才能夹取
        </span>
      </div>

      <p className="muted" style={{ margin: "16px 0 8px", fontSize: 12 }}>现场外设</p>
      <div className="btn-row">
        {PERIPHERALS.map((p) => (
          <button
            key={p.key}
            className={peri[p.key] ? "ok" : ""}
            onClick={() => togglePeripheral(p.key)}
            disabled={busy === `p-${p.key}`}
          >
            {p.label}：{peri[p.key] ? "开" : "关"}
          </button>
        ))}
      </div>

      <h2 style={{ marginTop: 18 }}>操作日志</h2>
      {log.length ? (
        <div className="scroll">
          <table>
            <tbody>
              {log.map((l, i) => (
                <tr key={i}>
                  <td className="mono muted" style={{ width: 84, fontSize: 12 }}>{l.t}</td>
                  <td className={l.ok ? "" : "err"}>{l.text}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted" style={{ fontSize: 12.5 }}>暂无操作记录</p>
      )}
    </Panel>
  );
}
