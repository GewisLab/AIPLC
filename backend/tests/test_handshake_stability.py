# -*- coding: utf-8 -*-
"""
平台握手稳定性回归测试 —— 复现并锁定「第二次同类命令被吞」的修复

【现场现象（2026-11-04 用户反馈）】
  装刀成功后第二次点「换刀(装/取)」没能放下；一键闭环时好时坏。
  平台显示「命令成功」，机器人却没动。

【根因】
  孪生执行完写 HR204=命令码后从不清零。第二次点同类命令时，
  旧版 send_command 步骤5 第一次轮询就读到**残留反馈** ⇒ 秒判成功
  ⇒ 步骤6 立刻清 Coil5 ⇒ 上升沿窗口从几十秒塌缩到 <100ms，
  守护轮询（0.2s）大概率整段错过 ⇒ 命令被吞。

【修复】
  send_command 步骤0 在清触发位的同时清 HR204=0 ⇒
  步骤5 只能等到**本次执行**的真实反馈。

【验证方式 —— 全真链路】
  真从站模拟器 + 真 v31 守护（mock Sim IPT）+ 真 send_command：
    1) 第一次 4002：完整握手，反馈=4002（本来就该通过的基线）
    2) 第二次 4002：HR204 已残留 4002 —— 修复前会秒过吞命令；
       修复后必须等守护真执行完才返回（elapsed 有下限），
       且守护确实又动作了一次。
    3) 步骤序列里必须出现 clear_feedback（清残留反馈）。
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import _pickplace_runner as R          # 复用 mock 场景与端口分配
from pymodbus.client import ModbusTcpClient

V31 = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace_v31lite.py"

# ---- 命令通道裸地址（与从站模拟器 / v31 守护一致）----
ADDR_CODE = 200
ADDR_PAYLOAD = 202
ADDR_FEEDBACK = 204
ADDR_DONE = 206
ADDR_COIL_EXEC = 5


class _RawClientAdapter:
    """把 send_command 需要的 named 接口映射到裸地址（不依赖设备档案）。"""

    def __init__(self, cli: ModbusTcpClient):
        self.cli = cli
        self.connected = True
        self.calls = []
        self.trigger_t = None   # 最近一次拉高触发位的时刻

    def _rec(self, action, detail):
        self.calls.append((action, detail))

    def write_register_named(self, name, value):
        addr = {"minglingma": ADDR_CODE,
                "minglingfujiazhi": ADDR_PAYLOAD,
                "minglingmafankui": ADDR_FEEDBACK}[name]
        self.cli.write_register(addr, int(value), device_id=1)
        self._rec("w_hr", "%s(%d)=%d" % (name, addr, int(value)))

    def write_coil_named(self, name, value):
        assert name == "minglingzhixing", name
        self.cli.write_coil(ADDR_COIL_EXEC, bool(value), device_id=1)
        self._rec("w_coil", "executing=%s" % value)
        if value:
            self.trigger_t = time.time()   # 步骤4：拉高触发位的时刻

    def read_register_named(self, name):
        assert name == "minglingmafankui", name
        v = self.cli.read_holding_registers(
            ADDR_FEEDBACK, count=1, device_id=1).registers[0]
        self._rec("r_hr", "feedback=%d" % v)
        return v


def _patch_v31(port: int) -> Path:
    src = V31.read_text(encoding="utf-8")
    assert "MODBUS_PORT = 1502" in src
    src = src.replace("MODBUS_PORT = 1502", "MODBUS_PORT = %d" % port)
    tmp = Path(tempfile.gettempdir()) / ("aiplc_v31_hs_%d.py" % port)
    tmp.write_text(src, encoding="utf-8")
    return tmp


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    th = threading.Thread(target=lambda: R._exec(mod, spec), daemon=True)
    th.start()
    return mod, th


_results = []


def check(name, cond, extra=""):
    _results.append((name, bool(cond), str(extra)))
    print("  %s %s%s" % ("[PASS]" if cond else "[FAIL]", name,
                         ("（%s）" % extra) if extra else ""))


def main() -> int:
    print("=" * 70)
    print("平台握手稳定性回归：第二次同类命令不得被吞（HR204 残留场景）")
    print("=" * 70)

    from backend.app.integration import command_channel

    assert V31.exists()
    port = R._pick_free_port()
    patched = _patch_v31(port)

    print("【0】起从站模拟器（端口 %d）" % port)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "fallback" / "modbus_slave_simulator.py"),
         str(port), "--no-command-worker"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        cli = ModbusTcpClient("127.0.0.1", port=port, timeout=2)
        ok_up = False
        for _ in range(25):
            try:
                ok_up = cli.connect()
                if ok_up:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        check("从站已启动", ok_up, "端口 %d" % port)
        if not ok_up:
            return 1

        # ---- 武装 v31 守护 ----
        print("【1】武装 v31 守护（mock Sim IPT）")
        scene = R._install_mocks()
        logp = Path(tempfile.gettempdir()) / "aiplc_hs_test_log.txt"
        if logp.exists():
            logp.unlink()
        os.environ["AIPLC_LOG_OUT"] = str(logp)
        os.environ["AIPLC_LOG_LATEST"] = str(logp)
        os.environ["AIPLC_SKIP_INTERP_SLEEP"] = "1"
        mod, _th = _load_module(patched, "v31_hs_under_test")
        t0 = time.time()
        r0 = "?"
        while time.time() - t0 < 40:
            v = getattr(mod, "result", [None])[0]
            if v and str(v).startswith(("armed", "already", "FAIL", "FATAL")):
                r0 = str(v)
                break
            time.sleep(0.2)
        check("武装成功", r0 == "armed", r0)
        if r0 != "armed":
            return 1
        time.sleep(1.0)

        def drive_calls():
            return (len(scene["mgr"].calls) + len(R._Common.calls)
                    + len(R._RobotUtil.calls))

        adapter = _RawClientAdapter(cli)

        # ---- 2. 第一次 4002（基线）----
        print("【2】真 send_command 第 1 次 4002（基线）")
        n0 = drive_calls()
        res1 = command_channel.send_command(adapter, 4002, 0, timeout=60.0)
        # ★「秒过」判据用拉高触发位→返回的延迟，而不是总耗时：
        #   总耗时含步骤0-3 固定时序（~0.7s）；秒过（bug 行为）时
        #   拉高后 <0.1s 就返回，修复后要等守护轮询+执行+写反馈。
        lag1 = time.time() - (adapter.trigger_t or time.time())
        n1 = drive_calls()
        check("第 1 次 ok=True", res1.ok, res1.error or "")
        check("第 1 次反馈=4002", res1.feedback == 4002,
              "fb=%s" % res1.feedback)
        # （lag 在 mock 环境不可判定：执行瞬时完成，0.1s=首个轮询间隔；
        #   判定交给「守护有动作」+「clear_feedback」两条）
        print("       信息：拉高→返回 lag=%.2fs（mock 执行瞬时）" % lag1)
        check("第 1 次守护有动作", n1 > n0, "%d → %d" % (n0, n1))
        check("步骤序列含 clear_feedback（清残留反馈）",
              any(s.get("action") == "clear_feedback" and s.get("ok")
                  for s in res1.steps))

        # ---- 3. 第二次 4002（HR204 残留 4002 的危险场景）----
        print("【3】第 2 次 4002 —— HR204 已残留 4002（修复前会秒过吞命令）")
        residue = cli.read_holding_registers(
            ADDR_FEEDBACK, count=1, device_id=1).registers[0]
        check("前置：HR204 确实残留 4002", residue == 4002, "HR204=%d" % residue)

        n2 = drive_calls()
        res2 = command_channel.send_command(adapter, 4002, 0, timeout=60.0)
        lag2 = time.time() - (adapter.trigger_t or time.time())
        n3 = drive_calls()
        check("第 2 次 ok=True", res2.ok, res2.error or "")
        check("第 2 次反馈=4002（来自本次真实执行）", res2.feedback == 4002,
              "fb=%s" % res2.feedback)
        # 修复前：读到残留反馈立即返回，lag < 0.1s 且守护没动。
        # 修复后：必须等守护轮询到上升沿并执行完。
        print("       信息：拉高→返回 lag=%.2fs（mock 执行瞬时）" % lag2)
        check("第 2 次守护又动作了（命令没有被吞）", n3 > n2,
              "%d → %d" % (n2, n3))

        done = cli.read_holding_registers(
            ADDR_DONE, count=1, device_id=1).registers[0]
        check("完成码 HR206 == 4002", done == 4002, "HR206=%d" % done)

        cli.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    passed = sum(1 for _, ok, _ in _results if ok)
    total = len(_results)
    print("=" * 70)
    for name, ok, extra in _results:
        if not ok:
            print("  FAIL  %s  %s" % (name, extra))
    print("结果：%d/%d 通过" % (passed, total))
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
