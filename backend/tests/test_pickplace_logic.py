# -*- coding: utf-8 -*-
"""
孪生搬运脚本的本地控制流测试（mock 掉 Sim IPT，只测逻辑）

【为什么需要这个】
搬运脚本必须跑在 Sim IPT 进程内（外部进程看不到活场景，
已实测：外部进程 `World.CurrentWorld` 拿到但模型数 = 0），
所以它的逻辑错误只有开 GUI 才能发现 —— 一轮往返就是几分钟，
且失败时不好定位。

但脚本的**控制流**（连接 → 轮询 → 识别上升沿 → 执行动作 →
回写反馈码 → 复位 → 读回验证）是与 Sim IPT 无关的纯逻辑。
把它 mock 掉就能在本地秒级回归。

【测什么】
1. 模块能否 import（Py2/Py3 双兼容的语法没写错）
2. 能否连上 1502 从站
3. 收到命令后是否按序执行：移到工件 → 抓取 → 移到工位 → 放下 → 回原点
4. 反馈码是否写对（成功=命令码 / 失败=0）
5. 执行标志是否复位
6. 关节角变化是否被记录

【怎么跑】
    .venv/Scripts/python.exe backend/tests/test_pickplace_logic.py

【注意】
本测试用 mock 替换 clr / Lab3dCore，**不碰真实 Sim IPT**，
也不会改动场景。它只证明「脚本逻辑是对的」，
不证明「Sim IPT 的 API 调用能生效」—— 那部分仍需 GUI 实测。
"""
from __future__ import annotations

import importlib.util
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, List

from pymodbus.client import ModbusTcpClient

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace.py"
MBMINI = ROOT / "docs" / "twin_scripts" / "mbmini.py"
# 单文件自包含版 —— **这是实际要粘贴进 Sim IPT 的那一份**
# （Modbus 客户端已内联，不依赖 import mbmini）。
# 2026-10-26：用户反馈带注入脚本的 .hemz 打不开，改为手工粘贴。
# 而粘贴版是「独立一段文本」，必须单独跑一遍同样的控制流测试 ——
# 拼装过程可能引入重复定义、语法错误或依赖缺失。
SINGLE = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace_single.py"
# 精简版（685 行 / 23KB）—— 专供 Sim IPT 内置脚本编辑器
# 完整版 1195 行 / 49KB 万一编辑器加载有问题，就用这个。
# ⚠️ 三版必须**分别**跑控制流：逻辑相同但代码不同，
#    精简时手抖改错一个字符，只有独立跑才能发现。
LITE = ROOT / "docs" / "twin_scripts" / "aiplc_pickplace_lite.py"

# ============================================================
# 二、测试
# ============================================================
#
# ⚠️ mock 全部放在子进程 _pickplace_runner.py 里，不在本文件。
#   原因：脚本末尾调 main() 是死循环，同进程跑两版会互相抢命令，
#   且二次安装 mock 会让已 import 的脚本持有旧引用 ⇒ 假失败。
#   mock 只保留**一份定义**，避免两份代码漂移。
#   （2026-10-26 踩过：runner 里漏了 ActionType 属性，
#     报「机器人上没有 RobotManager 动作」，而父进程那份有。）

_results: List[tuple] = []


# 标签 → ASCII 文件名用（临时文件名的中文会踩 Windows 编码坑）
_ASCII_TAG = {"双文件": "dual", "单文件": "single",
              "single": "single", "lite": "lite"}


def _pick_free_port(start=1520, tries=40):
    """
    找一个空闲端口。

    ⚠️ 【2026-10-26】原来测试固定用 1503/1504。
    Windows 端口释放有延迟，上一轮测试的子进程若没及时退出，
    下一轮起同端口从站会失败 ⇒ 表现为「单独跑通过、连续跑失败」
    这种极难定位的现象（实测踩过）⇒ 改成动态分配。
    """
    import socket as _s
    for p in range(start, start + tries):
        s = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("找不到空闲端口（从 %d 起试了 %d 个）"
                       % (start, tries))


def check(name: str, cond: bool, extra: str = "") -> bool:
    _results.append((name, bool(cond), extra))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
    if extra:
        for line in extra.splitlines():
            print(f"         {line}")
    return bool(cond)


def _patch_for_test(src: str, port: int, tag: str = "") -> str:
    """
    把脚本改成指向测试用的从站端口。

    ⚠️ 日志路径**每版必须独立**（带 tag 后缀）。
    两版顺序跑时共用同一个日志文件 ⇒ 后一版覆盖前一版 ⇒
    断言可能读到别人的内容 ⇒ 偶发失败（实测踩过一次 39/40）。

    ⚠️【2026-10-29 已删除一段死代码】原先这里还做了一次
       `src.replace("OUT = r'D:\\机器人大赛\\pickplace_log.txt'", ...)`，
       把日志路径改写到本机临时目录。但脚本后来改成
       `OUT = os.environ.get('AIPLC_LOG_OUT') or r'D:\...'`（跨行赋值），
       那个搜索串**早已匹配不到任何内容**，替换一直静默不生效。
       日志路径现在统一由 `_pickplace_runner.py` 注入
       `AIPLC_LOG_OUT` / `AIPLC_LOG_LATEST` 环境变量（用系统临时目录，
       不写死任何本机用户路径），所以这里不再重复处理。
    """
    src = src.replace("MODBUS_PORT = 1502", f"MODBUS_PORT = {port}")
    return src


def _run_control_flow(script_path: Path, port: int, tag: str) -> bool:
    """
    对指定脚本跑一遍完整控制流验证。

    ⚠️ 【为什么必须用独立子进程】
    脚本末尾调 main()。在同一个进程里跑两版会互相干扰：
      · mock 二次安装时 sys.modules['Lab3dCore'] 被换成新的，
        但已 import 的脚本仍持有**旧引用** ——
        于是动作记在旧 mock 上，断言却读新 mock ⇒ 假失败
    （2026-10-26 实测踩过：单文件版 8 项里 6 项假 FAIL）
    ⇒ 每版跑在自己的子进程里，各自独占端口与 mock。

    ⚠️ 【端口必须动态选】
    原来固定用 1503/1504。Windows 端口释放有延迟，
    上一轮测试的子进程若没及时退出，下一轮起同端口从站会失败
    ⇒ 表现为「单独跑通过、连续跑失败」这种极难定位的现象（实测踩过）。
    ⇒ 传进来的 port 由调用方动态分配。
    """
    print("=" * 70)
    print(f"控制流验证 · {tag}  ({script_path.name})  端口 {port}")
    print("=" * 70)

    # ---- 起本版专属的从站（独立端口，互不干扰）----
    import subprocess
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "fallback" / "modbus_slave_simulator.py"),
         str(port), "--no-command-worker"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        cli = ModbusTcpClient("127.0.0.1", port=port, timeout=2)
        ready = False
        for _ in range(30):
            if cli.connect():
                ready = True
                break
            time.sleep(0.3)
        cli.close()
        if not ready:
            check(f"[{tag}] 从站 {port} 启动", False)
            return False
        check(f"[{tag}] 从站 {port} 已启动", True)
    except Exception as e:  # noqa: BLE001
        check(f"[{tag}] 从站 {port} 启动", False, f"{type(e).__name__}: {e}")
        return False

    # ---- 在子进程里跑脚本 ----
    # ⚠️ 临时文件名必须用 ASCII —— 中文名在子进程传参时
    #    踩过 FileNotFoundError（Windows 编码问题）。
    tmp = Path(ROOT / "backend" / "tests"
               / ("_tmp_pickplace_under_test_%s.py" % _ASCII_TAG[tag]))
    src = _patch_for_test(script_path.read_text(encoding="utf-8"), port, tag)
    tmp.write_text(src, encoding="utf-8")

    runner = Path(ROOT / "backend" / "tests" / "_pickplace_runner.py")
    if not runner.exists():
        check(f"[{tag}] runner 存在", False, f"缺少 {runner}")
        return False

    # ⚠️⚠️【2026-10-27 16:55 关键修正】**stdout 不能走 PIPE**
    #   孪生脚本每条日志都 print()，几百行输出会填满管道缓冲区
    #   （Windows 默认 64KB）⇒ 子进程 print() 永久阻塞
    #   ⇒ 脚本看起来「卡在最后一步」，日志断在半截。
    #   现象极具误导性：真机（GUI 控制台）不会阻塞，所以**只有测试挂**。
    #   ⇒ 改成：输出重定向到**临时文件**，父进程事后读文件。
    _outf = Path(ROOT / "backend" / "tests"
                 / ("_tmp_stdout_%s.txt" % _ASCII_TAG[tag]))
    try:
        if _outf.exists():
            _outf.unlink()
    except Exception:
        pass
    with open(_outf, "wb") as _fo:
        proc2 = subprocess.Popen(
            [sys.executable, str(runner), str(tmp), str(port),
             _ASCII_TAG[tag]],
            stdout=_fo, stderr=subprocess.STDOUT,
        )
        try:
            proc2.wait(timeout=120)
        except subprocess.TimeoutExpired:
            try:
                proc2.kill()
            except Exception:
                pass
    try:
        out = _outf.read_text(encoding="utf-8", errors="replace")
    except Exception:
        out = ""
    try:
        _outf.unlink()
    except Exception:
        pass

    # 子进程把结果写成 JSON 落在临时文件里
    res_file = Path(ROOT / "backend" / "tests"
                    / ("_tmp_result_%s.json" % _ASCII_TAG[tag]))
    results = []
    if res_file.exists():
        import json
        try:
            results = json.loads(res_file.read_text(encoding="utf-8"))
        except Exception:
            results = []
        res_file.unlink()

    if not results:
        # 子进程崩了 —— 把它的输出打出来，便于定位
        check(f"[{tag}] 子进程产出结果", False,
              (out or "")[-800:] or "无输出")
        return False

    for name, ok, extra in results:
        check(f"[{tag}] {name}", ok, extra)

    try:
        tmp.unlink()
    except OSError:
        pass
    try:
        proc.terminate()
    except Exception:
        pass
    print()
    return all(ok for _, ok, _ in results)


def main() -> int:
    print("=" * 70)
    print("孪生搬运脚本 · 本地控制流测试（mock Sim IPT）")
    print("=" * 70)
    print()

    # ---------- 1. 语法与双兼容 ----------
    print("【1】脚本语法（Py2/Py3 双兼容）")
    for f in (SCRIPT, MBMINI, SINGLE, LITE):
        src = f.read_text(encoding="utf-8")
        try:
            import ast
            ast.parse(src)
            ok = True
            msg = ""
        except SyntaxError as e:
            ok = False
            msg = str(e)
        check(f"{f.name} Py3 可解析", ok, msg)

    for f in (SCRIPT, SINGLE, LITE):
        src = f.read_text(encoding="utf-8")
        py2_only = re.findall(r"except\s+[\w\.]+\s*,\s*\w+\s*:", src)
        check(f"{f.name} 无 Py2 专有 except 语法", not py2_only,
              f"发现 {len(py2_only)} 处" if py2_only else "")

    # 单文件版必须真的自包含：不能依赖任何外部模块
    single_src = SINGLE.read_text(encoding="utf-8")
    check("单文件版无 import mbmini", "import mbmini" not in single_src)
    check("单文件版含内联 ModbusClient", "class ModbusClient" in single_src)
    # 拼接最容易出的错：重复定义
    check("单文件版无重复 result 定义",
          single_src.count('result = ["OK"') == 1,
          f"出现 {single_src.count(chr(39)+chr(39))} 次" if False else "")
    check("单文件版无重复 ModbusClient 类",
          single_src.count("class ModbusClient") == 1)

    # ---------- 1·二 模拟 IronPython 编码限制做回归 ----------
    # ⚠️ 【2026-10-26 实测】IronPython 2.7 **不支持 gbk 编码**：
    #    u'中文'.encode('gbk') -> LookupError: unknown encoding: gbk
    #    后果：日志每行 encode 都失败 ⇒ 全是 (undecodable)
    #          ⇒ 现场表现「点了启动没反应」（脚本其实执行了）。
    # ⇒ 日志写入的**首选编码必须是 utf-8**，且**不能**以 gbk 开头。
    #    这条断言就是防止有人改回去。
    for f in (SCRIPT, SINGLE, LITE):
        src = f.read_text(encoding="utf-8")
        m = re.search(r"for\s+enc\s+in\s*\(([^)]*)\)", src)
        encs = [x.strip().strip("'\"") for x in m.group(1).split(",")] if m else []
        check(f"{f.name} 日志编码首选 utf-8",
              bool(encs) and encs[0] == "utf-8",
              f"实际顺序 {encs}")
        check(f"{f.name} 日志编码链含 utf-8",
              "utf-8" in encs, f"实际 {encs}")
        # 日志写入必须用二进制模式（open(w) 在 IronPython 下因
        # 默认编码 ascii 而失败）
        check(f"{f.name} 日志用 open(OUT, 'wb') 写二进制",
              "open(OUT, 'wb')" in src)
    print()

    # ---------- 2. 检查从站模拟器可用 ----------
    # 注：每一版的控制流验证会**各自起一个专属从站**，
    # 端口**动态分配**（固定端口在连续跑时会互相踩 —— 实测踩过）。
    print("【2】检查从站模拟器可启动")
    sim = ROOT / "fallback" / "modbus_slave_simulator.py"
    check("从站模拟器存在", sim.exists(), str(sim))
    print()

    # ---------- 3~6. 对两版脚本各跑一遍完整控制流 ----------
    # 双文件版（仓库源码形态）与单文件版（**实际粘贴进 Sim IPT 的那一份**）
    # 必须分别验证 —— 拼装过程可能引入重复定义或依赖缺失。
    # 两版跑在**独立子进程 + 独立端口**上，互不干扰。
    print("【3】控制流验证 · 双文件版（仓库源码形态）")
    _run_control_flow(SCRIPT, _pick_free_port(), "双文件")

    print("【4】控制流验证 · 单文件版（实际粘贴形态）")
    _run_control_flow(SINGLE, _pick_free_port(), "single")

    print("【5】控制流验证 · 精简版（编辑器加载用）")
    _run_control_flow(LITE, _pick_free_port(), "lite")



    # ---------- 7. 汇总 ----------
    passed = sum(1 for _, ok, _ in _results if ok)
    total = len(_results)
    print("=" * 70)
    for name, ok, extra in _results:
        if not ok:
            print(f"  FAIL  {name}")
            if extra:
                for line in extra.splitlines():
                    print(f"        -> {line}")
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
    if passed != total:
        print()
        print("⚠️ 控制流有问题，别去开 GUI 浪费时间 —— 先修这里。")
    return 0 if passed == total else 1


def _run_module(mod: Any, spec: Any) -> None:
    """在后台线程里执行脚本（脚本会死循环，异常吞掉即可）。"""
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        print(f"[脚本线程结束] {type(e).__name__}: {e}")


if __name__ == "__main__":
    raise SystemExit(main())
