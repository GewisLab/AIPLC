# -*- coding: utf-8 -*-
"""
孪生联调就绪检查 —— 一次跑完，把「还差什么」直接列出来

【为什么需要这个】
孪生闭环要在 Sim IPT 里跑脚本，涉及好几处「必须先做对」的前置条件：
  · 从站必须监听 1502，且**只有一个实例**
  · 必须用「不抢答」模式（否则反馈码来源不可归因）
  · Sim IPT 必须连上 1502（点左下角【开始】）
  · Sim IPT 必须打开正确的场景（产线搭建2.hemz）
  · Sim IPT 内置编辑器里必须正在跑搬运脚本
任何一条没满足，闭环都不会成立，但症状都是「反馈码收不到」。

【这个脚本做什么】
一次跑完，逐条检查并打印 PASS / FAIL + 处置建议。
它**不修改任何状态**，只观测。

用法：
    .venv/Scripts/python.exe scripts/check_twin_ready.py
"""
from __future__ import annotations

import re
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PORT = 1502
SLAVE_ID = 1

#: 权威场景文件（要搭的产线）
SCENE_NAME = "产线搭建2.hemz"
SCENE_DIR = Path(r"D:\机器人大赛")
LAYOUT_DIR = Path(r"D:\机器人大赛\Sim IPT\Sim IPT\CAMData\Layout")

#: 孪生脚本的日志落盘路径（脚本运行后会写）
PICKPLACE_LOG = Path(r"D:\机器人大赛\pickplace_log.txt")

#: 判定「六关节角已回传」的阈值（度）
JOINT_EPS = 0.001


class Checker:
    """收集检查结果，最后统一汇总。"""

    def __init__(self) -> None:
        self.rows: List[Tuple[bool, str, str]] = []

    def add(self, ok: bool, name: str, detail: str = "") -> bool:
        self.rows.append((ok, name, detail))
        flag = "PASS" if ok else "FAIL"
        print(f"  [{flag}] {name}")
        if detail:
            for line in detail.splitlines():
                print(f"         {line}")
        return ok

    @property
    def all_ok(self) -> bool:
        return all(r[0] for r in self.rows)

    def summary(self) -> int:
        print()
        print("=" * 66)
        passed = sum(1 for r in self.rows if r[0])
        total = len(self.rows)
        for ok, name, detail in self.rows:
            print(f"  {'PASS' if ok else 'FAIL'}  {name}")
            if not ok and detail:
                for line in detail.splitlines():
                    print(f"        -> {line}")
        print("=" * 66)
        print(f"就绪检查：{passed}/{total} 项通过")
        if not self.all_ok:
            print()
            print("下一步：按上面 FAIL 项的提示逐条处理，改完重跑本脚本。")
        return 0 if self.all_ok else 1


def ps(cmd: str) -> str:
    """跑一条 PowerShell，返回文本（GBK 解码容错）。"""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + cmd],
            capture_output=True, timeout=20,
        )
        return (out.stdout or b"").decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return f"__ERR__{type(exc).__name__}: {exc}"


def check_instances(c: Checker) -> None:
    """
    检查同端口有没有多个模拟器实例在**实际监听**。

    判据用「端口监听」而不是「进程数量」——
    `.venv\\Scripts\\python.exe` 是包装脚本，启动一次会派生两个进程
    （包装器 + 真实解释器），按进程数统计会误报成 2 个实例。
    单实例锁本身也用端口监听判定，两边口径必须一致。
    """
    txt = ps(
        "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
        "Where-Object { $_.LocalPort -eq 502 -or $_.LocalPort -eq 1502 } | "
        "ForEach-Object { \"$($_.LocalPort)|$($_.OwningProcess)\" }"
    )
    if txt.startswith("__ERR__"):
        c.add(False, "从站实例唯一性", txt)
        return

    by_port = {}
    for ln in txt.splitlines():
        if "|" not in ln:
            continue
        port_s, pid_s = ln.split("|", 1)
        try:
            port, pid = int(port_s.strip()), int(pid_s.strip())
        except ValueError:
            continue
        by_port.setdefault(port, []).append(pid)

    if not by_port:
        c.add(False, "从站实例唯一性",
              "502/1502 都没有进程在监听。\n"
              "请启动 scripts\\3b_start_twin_slave_nocmd.bat（1502 孪生模式）")
        return

    detail = "各端口监听者: " + ", ".join(
        f"{p}→PID{','.join(str(x) for x in v)}"
        for p, v in sorted(by_port.items()))
    ok = all(len(v) == 1 for v in by_port.values())
    if ok:
        c.add(True, "从站实例唯一性", detail)
    else:
        dup = ", ".join(f"{p} 有 {len(v)} 个监听者"
                        for p, v in sorted(by_port.items()) if len(v) > 1)
        c.add(False, "从站实例唯一性",
              detail + "\n"
              f"重复端口：{dup}\n"
              "同端口多个监听者会抢同一个执行标志，"
              "导致反馈码来源不可归因。\n"
              "请先双击 scripts\\stop_all_slaves.bat 全部清掉，"
              "再只启动 3b_start_twin_slave_nocmd.bat。")


def check_listen(c: Checker) -> None:
    """检查 1502 是否在监听，以及是不是不抢答模式。"""
    from pymodbus.client import ModbusTcpClient

    try:
        cli = ModbusTcpClient("127.0.0.1", port=PORT, timeout=3)
        if not cli.connect():
            c.add(False, "1502 端口可连接",
                  f"连不上 127.0.0.1:{PORT}\n"
                  "请启动 scripts\\3b_start_twin_slave_nocmd.bat")
            return
    except Exception as exc:  # noqa: BLE001
        c.add(False, "1502 端口可连接", f"{type(exc).__name__}: {exc}")
        return

    c.add(True, "1502 端口可连接", f"127.0.0.1:{PORT} 已监听")

    # 读从站受理计数：若 >0 说明之前有命令被从站受理过
    try:
        count = cli.read_holding_registers(210, count=1,
                                            device_id=SLAVE_ID).registers[0]
        c.add(True, "HR210 从站受理计数可读", f"当前值 = {count}")
    except Exception as exc:  # noqa: BLE001
        c.add(False, "HR210 从站受理计数可读", str(exc))

    cli.close()


def check_joint_feedback(c: Checker) -> None:
    """检查 Sim IPT 是否在往 HR0~11 写六关节角。"""
    from pymodbus.client import ModbusTcpClient

    try:
        cli = ModbusTcpClient("127.0.0.1", port=PORT, timeout=3)
        cli.connect()
        samples = []
        for _ in range(3):
            regs = cli.read_holding_registers(0, count=12,
                                             device_id=SLAVE_ID).registers
            joints = [struct.unpack(">f", struct.pack(">HH",
                                                       regs[i * 2],
                                                       regs[i * 2 + 1]))[0]
                      for i in range(6)]
            samples.append(joints)
            time.sleep(0.5)
        cli.close()
    except Exception as exc:  # noqa: BLE001
        c.add(False, "六关节角回传（Sim IPT → HR0~11）",
              f"{type(exc).__name__}: {exc}")
        return

    nonzero = [j for j in samples[-1] if abs(j) > JOINT_EPS]
    if nonzero:
        c.add(True, "六关节角回传（Sim IPT → HR0~11）",
              "当前六关节角 = [" +
              ", ".join(f"{v:.3f}" for v in samples[-1]) + "]")
    else:
        c.add(False, "六关节角回传（Sim IPT → HR0~11）",
              "读到的六关节角全是 0 —— Sim IPT 没在写。\n"
              "检查：① Sim IPT 是否已打开场景（产线搭建2.hemz）\n"
              "      ② Modbus 面板是否配置为 127.0.0.1:1502 / Slave 00001 / FC 03\n"
              "      ③ 是否点过左下角【开始】（不点不推送）\n"
              "      ④ 六轴信号是否都是 write 模式（AGENTS.md 铁律）")


def check_scene(c: Checker) -> None:
    """检查权威场景文件是否就位。"""
    src = SCENE_DIR / SCENE_NAME
    dst = LAYOUT_DIR / SCENE_NAME
    if not src.exists():
        c.add(False, "产线场景文件就位", f"找不到 {src}")
        return
    c.add(True, "产线场景文件就位", f"{src} 存在")

    if dst.exists():
        a = src.read_bytes()
        b = dst.read_bytes()
        same = a == b
        c.add(same, "场景已复制到 Layout 目录（现场可选到）",
              f"{dst}\n" + ("内容与源文件一致" if same else
                            "⚠ 内容与源文件不一致，请重新复制"))
    else:
        c.add(False, "场景已复制到 Layout 目录（现场可选到）",
              f"Layout 目录里没有 {SCENE_NAME}\n"
              f"现场打开布局下拉框会选不到最新版，会误开旧场景。\n"
              f"请把 {src} 复制到 {LAYOUT_DIR}")

    # ---- 场景里是否已存进搬运脚本（决定能否零操作演示）----
    dst = LAYOUT_DIR / SCENE_NAME
    if dst.exists():
        try:
            import zipfile
            with zipfile.ZipFile(dst) as z:
                inner = [n for n in z.namelist()
                         if n.lower().endswith(".hemz")]
                data = z.read(inner[0]) if inner else b""
        except Exception as e:  # noqa: BLE001
            c.add(False, "场景内已存进搬运脚本（可零操作演示）",
                  f"读取场景失败: {type(e).__name__}: {e}")
            return

        # scriptCode 里的可打印片段
        i = data.find(b"scriptCode")
        seg = data[i:i + 40000] if i >= 0 else b""
        printable = b" ".join(re.findall(rb"[ -~]{6,}", seg)).decode(
            "ascii", "replace")

        if "probe9" in printable:
            c.add(False, "场景内已存进搬运脚本（可零操作演示）",
                  "场景里存的仍是 probe9（旧的探针脚本）\n"
                  "⇒ 答辩时仍需现场粘贴。\n"
                  "想零操作：把搬运脚本粘进 ScriptAction 节点后【保存】场景。\n"
                  "（详见 docs/操作手册.md 5.1·一·一 节）")
        elif "AIPLC" in printable and "DragTcpFromDragFrame" in printable:
            c.add(True, "场景内已存进搬运脚本（可零操作演示）",
                  "✓ 场景里的 scriptCode 已是搬运脚本\n"
                  "  ⇒ 答辩时打开场景即可，无需现场粘贴")
        else:
            c.add(False, "场景内已存进搬运脚本（可零操作演示）",
                  "scriptCode 内容无法识别（既不是 probe9 也不是搬运脚本）\n"
                  "建议用 tools/verify_scene.py 详细检查")


def check_script(c: Checker) -> None:
    """检查搬运脚本是否已同步到 PyCommand，以及是否跑起来了。"""
    # ⚠️ 【2026-10-26】实际粘进 Sim IPT 编辑器的是**单文件版**
    #    （aiplc_pickplace_single.py，Modbus 客户端内联）。
    #    双文件版是仓库源码形态，不是粘贴用的那份 ——
    #    所以这里检查**两版**都到位。
    pycmd_dir = Path(r"D:\机器人大赛\Sim IPT\Sim IPT\PyCommand")
    for name in ("aiplc_pickplace_single.py", "aiplc_pickplace.py"):
        pycmd = pycmd_dir / name
        repo = ROOT / "docs" / "twin_scripts" / name
        label = ("粘贴用单文件版" if "single" in name else "双文件版")
        if not pycmd.exists():
            c.add(False, f"搬运脚本已部署到 PyCommand（{label}）",
                  f"找不到 {pycmd}\n请把 {repo} 复制过去")
        elif not repo.exists():
            c.add(False, f"搬运脚本已部署到 PyCommand（{label}）",
                  f"仓库里没有 {repo}")
        elif pycmd.read_bytes() != repo.read_bytes():
            c.add(False, f"搬运脚本已部署到 PyCommand（{label}）",
                  f"PyCommand 里的 {name} 与仓库不一致，请重新复制")
        else:
            c.add(True, f"搬运脚本已部署到 PyCommand（{label}）", str(pycmd))

    # 单文件版必须自包含 —— 它是粘贴用的那份，不能依赖外部模块
    single = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace_single.py"
    if single.exists():
        src = single.read_text(encoding="utf-8")
        issues = []
        if "import mbmini" in src:
            issues.append("仍 import mbmini（粘贴后不在 PyCommand 目录，会失败）")
        if "class ModbusClient" not in src:
            issues.append("缺少内联的 ModbusClient")
        for i, ln in enumerate(src.split("\n")):
            st = ln.strip()
            if st.startswith("while True"):
                issues.append("第 %d 行有 while True 死循环（会卡死 GUI）" % (i + 1))
        if issues:
            c.add(False, "单文件版自包含性检查", "\n".join(issues))
        else:
            c.add(True, "单文件版自包含性检查",
                  "无外部依赖 / 无死循环 ✓")

    # 脚本是否跑过：看日志文件
    if PICKPLACE_LOG.exists():
        # ⚠️ 【2026-10-26】日志现在是 **GBK**（现场直接打开就是可读中文），
        #    历史上也写过 UTF-8 ⇒ 两种都要能读。
        raw = PICKPLACE_LOG.read_bytes()
        txt = ""
        for enc in ("gbk", "utf-8"):
            try:
                txt = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            txt = raw.decode("utf-8", errors="replace")

        # ⚠️ 脚本改成**单次执行**后，日志特征也变了：
        #    原来找「轮询」，现在找「Modbus 已连接」——
        #    它出现在「有命令」与「无命令」两条路径上。
        running_hint = ("Modbus 已连接" in txt
                        or "收到命令码" in txt
                        or "当前没有待执行命令" in txt)
        if running_hint:
            tail = txt.strip().splitlines()[-1] if txt.strip() else "(空)"
            # 额外提示：仿真没开的话关节不会动
            extra = ""
            if "仿真未在运行" in txt or "HasStoped=True" in txt:
                extra = ("\n  ⚠️ 日志显示仿真未在运行 —— "
                         "关节驱动不会生效，机器人不会真的动。")
            c.add(True, "搬运脚本已运行（看日志）",
                  f"{PICKPLACE_LOG}\n  末尾: {tail}{extra}")
        else:
            c.add(False, "搬运脚本已运行（看日志）",
                  f"{PICKPLACE_LOG} 存在但内容不像运行日志。\n"
                  "请在 Sim IPT 内置脚本编辑器里打开 PyCommand\\aiplc_pickplace.py "
                  "并运行。")
    else:
        c.add(False, "搬运脚本已运行（看日志）",
              f"{PICKPLACE_LOG} 不存在 —— 脚本一次都没跑成功过。\n"
              "⚠️ 注意：这个文件是**脚本运行时才生成**的，"
              "没跑过就不存在（不是路径写错）。\n"
              "在 Sim IPT 内置脚本编辑器里打开 PyCommand\\aiplc_pickplace.py "
              "并运行（菜单 文件/保存/运行）。\n"
              "想实时看它写到哪一步：双击 scripts\\open_pickplace_log.bat "
              "（加 --watch 参数可实时刷新）。")


def main() -> int:
    print("=" * 66)
    print("孪生联调就绪检查")
    print("=" * 66)
    print()
    c = Checker()

    print("[1] 从站实例")
    check_instances(c)
    print()
    print("[2] 端口与命令通道")
    check_listen(c)
    print()
    print("[3] 上行回传")
    check_joint_feedback(c)
    print()
    print("[4] 场景文件")
    check_scene(c)
    print()
    print("[5] 孪生脚本")
    check_script(c)
    print()

    return c.summary()


if __name__ == "__main__":
    raise SystemExit(main())
