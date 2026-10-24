/**
 * 一致性验证面板 —— 决赛「虚拟仿真与实体控制逻辑一致性」的取证界面
 *
 * 官方要求原文：「验证虚拟仿真与实体控制逻辑的一致性」。
 *
 * 本面板把验证过程与结果完整呈现出来，让评委能直接看到：
 *   1. 验证方法是什么（写后读回，不是被动只读）
 *   2. 验证了哪些信号（只碰平台可写的，不碰孪生侧信号）
 *   3. 每项写入什么、读回什么、是否一致
 *   4. 探测值是否已全部恢复（恢复失败会明确标红）
 */

import { useState } from "react";
import { api } from "../api.js";
import { Empty, Panel, Pill } from "./Panel.jsx";

export function ConsistencyPanel() {
  const [methods, setMethods] = useState(null);
  const [result, setResult] = useState(null);
  const [install, setInstall] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  async function loadMethods() {
    setBusy("methods");
    setError("");
    try {
      const [m, i] = await Promise.all([
        api.consistencyMethods(),
        api.installLocation().catch(() => null),
      ]);
      setMethods(m);
      setInstall(i);
    } catch (e) {
      setError(`加载失败：${e.message}`);
    } finally {
      setBusy("");
    }
  }

  async function verify() {
    setBusy("verify");
    setError("");
    setResult(null);
    try {
      setResult(await api.consistencyVerify());
    } catch (e) {
      setError(`验证失败：${e.message}`);
    } finally {
      setBusy("");
    }
  }

  const summary = result && {
    total: result.total ?? 0,
    passed: result.passed ?? 0,
    restored: result.restored,
  };

  return (
    <Panel
      title="一致性验证"
      right={
        result ? (
          <Pill tone={result.ok && result.restored ? "ok" : "bad"}>
            {result.ok && result.restored ? "全部一致" : "存在不一致"}
          </Pill>
        ) : (
          <Pill tone="hint">未执行</Pill>
        )
      }
    >
      <p className="muted" style={{ margin: "0 0 10px", fontSize: 12.5 }}>
        方法：向每个可写信号写入已知探测值 → 立即读回 → 比对 → 恢复原值。
        被动只读只能证明「有数据」，写后读回才能证明「字节序与地址映射没有错位」。
      </p>

      <div className="btn-row">
        <button className="primary" onClick={verify} disabled={busy === "verify"}>
          {busy === "verify" ? "验证中…" : "执行一致性验证"}
        </button>
        <button onClick={loadMethods} disabled={busy === "methods"}>
          {busy === "methods" ? "加载中…" : "查看方法与安装位置"}
        </button>
      </div>

      {error ? <p className="err" role="alert" style={{ marginTop: 10 }}>{error}</p> : null}

      {summary ? (
        <div className="metrics-row" style={{ marginTop: 14 }}>
          <div className="metric">
            <span className="val" style={{
              color: summary.passed === summary.total ? "var(--ok)" : "var(--crit)",
            }}>
              {summary.passed}/{summary.total}
            </span>
            <span className="lbl">一致项</span>
          </div>
          <div className="metric">
            <span className="val" style={{
              color: summary.restored ? "var(--ok)" : "var(--crit)",
            }}>
              {summary.restored ? "已恢复" : "未恢复"}
            </span>
            <span className="lbl">探测值状态</span>
          </div>
        </div>
      ) : null}

      {/*
        🔴 运算符顺序错误 —— 原来写成 `!summary.restored && summary`
        JS 求值顺序是先算左操作数：`summary` 为 null 时
        `summary.restored` 直接抛 TypeError ⇒ **整页白屏崩溃**
        （浏览器实测：点「一致性验证」页签就崩，错误信息
        "Cannot read properties of null (reading 'restored')"）。
        ⇒ 判空必须写在**最左边**，短路才生效。
      */}
      {summary && !summary.restored ? (
        <div className="alarm-bar CRITICAL" style={{ marginTop: 12 }}>
          ⚠️ 验证过程未能恢复全部探测值，请检查设备状态后重试。
          留下探测值比不验证更危险。
        </div>
      ) : null}

      {result?.checks?.length ? (
        <>
          <p className="muted" style={{ margin: "14px 0 6px", fontSize: 12 }}>
            逐项结果
          </p>
          <div className="scroll">
            <table>
              <thead>
                <tr><th scope="col">信号</th><th scope="col">类型</th><th className="num" scope="col">写入</th><th className="num" scope="col">读回</th><th scope="col">结论</th></tr>
              </thead>
              <tbody>
                {result.checks.map((c, i) => (
                  <tr key={i}>
                    <td className="mono">{c.name}</td>
                    <td className="muted">{c.kind}</td>
                    <td className="num mono">{c.expected ?? "—"}</td>
                    <td className="num mono">{c.actual ?? "—"}</td>
                    <td>
                      <Pill tone={c.ok ? "ok" : "bad"}>
                        {c.ok ? "一致" : "不一致"}
                      </Pill>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}

      {methods ? (
        <>
          <h2 style={{ marginTop: 18 }}>验证方法与安全约束</h2>
          <ol style={{ margin: "0 0 12px", paddingLeft: 20 }}>
            {methods.steps.map((s, i) => <li key={i}>{s}</li>)}
          </ol>
          <p className="muted" style={{ margin: "0 0 6px", fontSize: 12 }}>
            安全约束
          </p>
          <ul style={{ margin: 0, paddingLeft: 20 }}>
            {methods.safety.map((s, i) => (
              <li key={i} className="muted" style={{ fontSize: 12.5 }}>{s}</li>
            ))}
          </ul>
          <p className="muted" style={{ margin: "12px 0 0", fontSize: 12 }}>
            本次将验证的信号：{methods.writable_signals.join("、")}
          </p>
        </>
      ) : null}

      {install ? (
        <>
          <h2 style={{ marginTop: 18 }}>孪生软件安装位置</h2>
          {install.found ? (
            <table>
              <tbody>
                <tr>
                  <td className="muted">安装目录</td>
                  <td className="mono" style={{ fontSize: 12 }}>{install.root}</td>
                </tr>
                <tr>
                  <td className="muted">版本</td>
                  <td className="mono">{install.version || "—"}</td>
                </tr>
                <tr>
                  <td className="muted">发现策略</td>
                  <td>
                    <span className="tag">
                      {install.strategies?.strategies?.find(
                        (s) => s.name === install.source)?.desc ?? install.source}
                    </span>
                  </td>
                </tr>
                <tr>
                  <td className="muted">主程序</td>
                  <td className="mono" style={{ fontSize: 12 }}>{install.executable}</td>
                </tr>
              </tbody>
            </table>
          ) : (
            <Empty text={`未找到安装（${install.reason ?? "未知原因"}）`} />
          )}
        </>
      ) : null}
    </Panel>
  );
}
