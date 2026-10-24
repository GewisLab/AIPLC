/**
 * 地址表面板 —— 平台与孪生软件之间的接口契约可视化
 *
 * 数据来源：/api/address-map
 *
 * 【为什么这个面板值得单独展示】
 * 它是答辩时讲「平台怎么和 Sim IPT 对接」最有力的一屏：
 * 每个信号的地址、方向、单位、含义全部来自同一份契约
 * （backend/app/integration/contract.py），页面显示的与代码用的
 * 永远是同一份数据，不会出现「页面写着 HR 0~11，代码读的是别处」。
 */

import { Panel } from "./Panel.jsx";

export function AddressTable({ addressMap }) {
  const rows = addressMap?.registers ?? [];

  return (
    <Panel
      title="接口地址表（Modbus 契约）"
      right={
        <span className="muted" style={{ fontSize: 12 }}>
          {addressMap?.host}:{addressMap?.port} · 从站 {addressMap?.slave_id} · {addressMap?.byte_order_desc}
        </span>
      }
    >
      {rows.length ? (
        <div className="scroll" style={{ maxHeight: 380 }}>
          <table>
            <thead>
              <tr><th scope="col">信号</th><th scope="col">类型</th><th scope="col">地址</th><th scope="col">方向</th><th scope="col">单位</th><th scope="col">说明</th></tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={`${r.name}-${i}`}>
                  <td className="mono">{r.name}</td>
                  <td>{r.type}</td>
                  <td className="mono">
                    {r.type === "HR" ? `${r.address}~${r.address + 1}` : r.address}
                  </td>
                  <td><span className={`tag ${r.direction === "读" ? "read" : "write"}`}>{r.direction}</span></td>
                  <td className="muted">{r.unit || "—"}</td>
                  <td className="muted" style={{ fontSize: 12 }}>{r.desc}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">地址表加载中…</p>
      )}

      {addressMap?.metrics ? (
        <div className="metrics-row" style={{ marginTop: 12 }}>
          <div className="metric">
            <span className="val">{addressMap.metrics.cmd_max_ms}<span className="unit">ms</span></span>
            <span className="lbl">指令下发上限</span>
          </div>
          <div className="metric">
            <span className="val">{addressMap.metrics.status_max_ms}<span className="unit">ms</span></span>
            <span className="lbl">状态回传上限</span>
          </div>
          <div className="metric">
            <span className="val">{addressMap.metrics.sample_min_hz}<span className="unit">Hz</span></span>
            <span className="lbl">采集频率下限</span>
          </div>
        </div>
      ) : null}
    </Panel>
  );
}
