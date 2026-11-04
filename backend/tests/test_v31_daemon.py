# -*- coding: utf-8 -*-
"""
v31 常驻守护脚本 · 控制流测试（mock Sim IPT + 真从站模拟器）

【验证什么 —— 「平台一键直驱」的核心承诺】
  1. 武装：main() 秒回（不阻塞 GUI），守护线程起来，result = 'armed'
  2. 平台握手（HR200=4002 + Coil5 上升沿）⇒ 守护自动执行
     ⇒ 反馈码 HR204=4002、完成码 HR206=4002、HR200 清零
  3. 重复命令：同样的 4002 再发一次 ⇒ 照样执行（触发沿模型，
     每点一次按钮 = 一次新握手 = 一次执行）
  4. 心跳：HR214 每秒 +1（平台「待命/离线」判据）
  5. 幂等武装：脚本再跑一遍 ⇒ 心跳判活 ⇒ 不起第二个守护
  6. 空触发（Coil5=1 而 HR200=0）⇒ 忽略（v31 不再自动装/取）
  7. 有真实驱动动作发生（mock 的 Reach/Move 调用计数）

【测试命令】
    .venv/Scripts/python.exe backend/tests/test_v31_daemon.py

【与 test_pickplace_logic.py 的关系】
    那份测的是 v19 时代「单次执行」脚本（部分文件已清理）；
    本份专测 v31 守护架构 —— 时序相反：**先武装，后下发**，
    命令到达时不需要任何人点【启动】。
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

import _pickplace_runner as R          # 复用 mock 场景与端口分配
from pymodbus.client import ModbusTcpClient

V31 = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace_v31lite.py"

_results = []


def check(name, cond, extra=""):
    _results.append((name, bool(cond), str(extra)))
    print("  %s %s%s" % ("[PASS]" if cond else "[FAIL]", name,
                         ("（%s）" % extra) if extra else ""))


def _patch_v31(port: int) -> Path:
    """把 MODBUS_PORT 换成测试端口（与 test_pickplace_logic 同款手法）。"""
    src = V31.read_text(encoding="utf-8")
    assert "MODBUS_PORT = 1502" in src, "v31 的 MODBUS_PORT 常量变了？"
    src = src.replace("MODBUS_PORT = 1502", "MODBUS_PORT = %d" % port)
    tmp = Path(tempfile.gettempdir()) / ("aiplc_v31_test_%d.py" % port)
    tmp.write_text(src, encoding="utf-8")
    return tmp


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    th = threading.Thread(target=lambda: R._exec(mod, spec), daemon=True)
    th.start()
    return mod, th


def _handshake(cli, code: int, timeout_s: float = 60.0) -> int:
    """模拟平台六步握手（简化版）：写码 → 拉触发位 → 等反馈 → 复位。"""
    cli.write_register(204, 0, device_id=1)      # 清旧反馈，便于判读
    cli.write_register(200, code, device_id=1)   # 步骤1 命令码
    cli.write_register(202, 0, device_id=1)      # 步骤2 附加值
    time.sleep(0.3)                              # 步骤3 落稳
    cli.write_coil(5, True, device_id=1)         # 步骤4 触发（上升沿）
    deadline = time.time() + timeout_s
    fb = -1
    while time.time() < deadline:
        fb = cli.read_holding_registers(204, count=1, device_id=1).registers[0]
        if fb == code:
            break
        time.sleep(0.2)
    cli.write_coil(5, False, device_id=1)        # 步骤6 复位
    return fb


def main() -> int:
    print("=" * 70)
    print("v31 常驻守护脚本 · 控制流测试（先武装 → 平台直接下发）")
    print("=" * 70)
    print()

    # ---------- 0. 前置 ----------
    assert V31.exists(), "找不到 v31 脚本: %s" % V31
    port = R._pick_free_port()
    patched = _patch_v31(port)

    print("【0】起从站模拟器（端口 %d，--no-command-worker）" % port)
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

        # ---------- 1. mock 场景 + 武装 ----------
        print("【1】武装（main 应秒回，守护线程后台轮询）")
        scene = R._install_mocks()
        logp = Path(tempfile.gettempdir()) / "aiplc_v31_daemon_test_log.txt"
        if logp.exists():
            logp.unlink()
        os.environ["AIPLC_LOG_OUT"] = str(logp)
        os.environ["AIPLC_LOG_LATEST"] = str(logp)
        os.environ["AIPLC_SKIP_INTERP_SLEEP"] = "1"

        t0 = time.time()
        mod, th = _load_module(patched, "v31_under_test")
        # 等 main() 返回（武装完成）
        armed = False
        while time.time() - t0 < 40:
            v = getattr(mod, "result", [None])[0]
            if v and str(v).startswith(("armed", "already", "FAIL", "FATAL")):
                armed = True
                break
            time.sleep(0.2)
        r0 = str(getattr(mod, "result", ["?"])[0])
        check("main() 已返回（不阻塞 GUI）", armed, "result=%s 耗时%.1fs"
              % (r0, time.time() - t0))
        check("武装成功（result='armed'）", r0 == "armed", r0)
        if r0 != "armed":
            # 打日志尾部帮助排查
            if logp.exists():
                tail = logp.read_text(encoding="utf-8",
                                      errors="replace").splitlines()[-25:]
                print("  ---- 日志尾部 ----")
                for ln in tail:
                    print("  |", ln)
            return 1

        time.sleep(1.0)   # 给守护线程第一轮轮询留时间

        # ---------- 2. 平台握手 ⇒ 守护自动执行 ----------
        print("【2】平台下发 4002（回原点）→ 守护应自动执行")
        n_calls_0 = (len(scene["mgr"].calls) + len(R._Common.calls)
                     + len(R._RobotUtil.calls))
        fb = _handshake(cli, 4002)
        check("反馈码 HR204 == 4002（守护写的）", fb == 4002, "HR204=%d" % fb)
        done = cli.read_holding_registers(206, count=1, device_id=1).registers[0]
        check("完成码 HR206 == 4002", done == 4002, "HR206=%d" % done)
        code_now = cli.read_holding_registers(
            200, count=1, device_id=1).registers[0]
        check("命令码 HR200 已清零（命令已消费）", code_now == 0,
              "HR200=%d" % code_now)
        n_calls_1 = (len(scene["mgr"].calls) + len(R._Common.calls)
                     + len(R._RobotUtil.calls))
        check("有驱动动作发生（回原点）", n_calls_1 > n_calls_0,
              "调用 %d → %d" % (n_calls_0, n_calls_1))

        # ---------- 3. 重复命令：再发一次照样执行 ----------
        print("【3】重复下发同样的 4002 ⇒ 照样执行（无需任何人工）")
        n_calls_2a = (len(scene["mgr"].calls) + len(R._Common.calls)
                      + len(R._RobotUtil.calls))
        fb2 = _handshake(cli, 4002)
        n_calls_2b = (len(scene["mgr"].calls) + len(R._Common.calls)
                      + len(R._RobotUtil.calls))
        check("第二次反馈码 HR204 == 4002", fb2 == 4002, "HR204=%d" % fb2)
        check("第二次也有驱动动作", n_calls_2b > n_calls_2a,
              "调用 %d → %d" % (n_calls_2a, n_calls_2b))

        # ---------- 4. 心跳 ----------
        print("【4】心跳 HR214 每秒 +1")
        hb1 = cli.read_holding_registers(214, count=1, device_id=1).registers[0]
        time.sleep(2.2)
        hb2 = cli.read_holding_registers(214, count=1, device_id=1).registers[0]
        check("心跳在跳（2.2s 内 HR214 变化 ≥1）", hb1 != hb2,
              "HR214: %d → %d" % (hb1, hb2))

        # ---------- 5. 幂等武装 ----------
        print("【5】脚本再跑一遍 ⇒ 心跳判活 ⇒ 不起第二个守护")
        mod2, th2 = _load_module(patched, "v31_under_test_2nd")
        r2 = ""
        t5 = time.time()
        while time.time() - t5 < 30:
            v = getattr(mod2, "result", [None])[0]
            if v and str(v) != "OK":
                r2 = str(v)
                break
            time.sleep(0.2)
        check("第二次武装被心跳闸拦下", r2.startswith("already armed"),
              "result=%s" % r2)

        # ---------- 6. 空触发忽略 ----------
        print("【6】Coil5=1 而 HR200=0 ⇒ 守护忽略（不动作）")
        n3a = (len(scene["mgr"].calls) + len(R._Common.calls)
               + len(R._RobotUtil.calls))
        cli.write_coil(5, True, device_id=1)
        time.sleep(1.5)
        cli.write_coil(5, False, device_id=1)
        time.sleep(0.5)
        n3b = (len(scene["mgr"].calls) + len(R._Common.calls)
               + len(R._RobotUtil.calls))
        check("空触发没有产生任何动作", n3b == n3a,
              "调用 %d → %d" % (n3a, n3b))

        cli.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    # ---------- 汇总 ----------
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
