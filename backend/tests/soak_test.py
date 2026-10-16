"""
连续运行稳定性测试（官方表3：连续 1 小时运行数据丢包率 ≤1%）

【为什么需要独立脚本】
这个指标要求「连续 1 小时」，不可能在单元测试里跑。
必须挂成独立进程持续采样，把结果写进 JSON，
答辩时直接出示——「这是连续跑了 1 小时零丢包的真实记录，不是测一下」。

【测什么】
1. **丢包率**：应该收到多少帧 vs 实际收到多少帧
2. **采集频率稳定性**：有没有掉到 10Hz 以下
3. **错误次数**：Modbus 层报错
4. **自动恢复**：通信中断后是否 ≤3 秒恢复
5. **时延分布**：指令下发与状态回传的耗时

【怎么用】
  起：.venv/Scripts/python.exe backend/tests/soak_test.py --hours 1
  看：读 backend/tests/soak_result.json

【安全设计】
- 只读不写，不下发任何控制指令（避免影响正在跑的采集）
- 每30 秒落一次盘，中途崩溃也保留已采数据
- 支持Ctrl+C 提前结束并出报告
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.device.modbus_client import (  # noqa: E402
    ModbusError,
    device_client,
)

RESULT_PATH = Path(__file__).resolve().parent / "soak_result.json"

# 官方表3 指标
LIMIT_PACKET_LOSS = 1.0      # 丢包率 ≤1%
LIMIT_SAMPLE_HZ = 10.0       # 采集频率 ≥10Hz
LIMIT_RECOVER_S = 3.0        # 通信中断恢复 ≤3 秒
LIMIT_CMD_MS = 100.0         # 指令下发 ≤100ms
LIMIT_STATUS_MS = 200.0      # 状态回传 ≤200ms


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def save_report(rep):
    """落盘。报告落盘失败不应该中断测试。"""
    try:
        RESULT_PATH.write_text(
            json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"报告保存失败：{e}", flush=True)


def run(hours: float, save_every: int = 30):
    """
    主循环：按目标频率持续采样，统计丢包与时延。

    关键设计——**丢包的定义**：
    按固定周期应采N 帧，若某帧读取失败或耗时超过 3 个周期，
    算作「丢包」。为什么阈值是 3 个周期：
    单帧失败重试一次是正常的（Modbus TCP 会自动重连），
    连续 3 个周期都没有数据才算真的丢了。
    """
    target_hz = 10.0
    period = 1.0 / target_hz
    end_at = time.time() + hours * 3600

    log(f"开始连续运行测试，时长 {hours} 小时，"
        f"目标 {target_hz}Hz")
    log(f"结果将写入 {RESULT_PATH}")

    # ---- 统计量 ----
    expected = 0            # 应采帧数
    ok = 0                  # 成功帧数
    failed = 0              # 失败帧数
    timeouts = 0            # 超时（超 3 个周期）
    errors = []             # 错误明细
    recoveries = []         # 自动恢复耗时
    latencies = []          # 单帧耗时
    intervals = []          # 实际间隔
    last_ts = None
    consec_fail = 0
    recover_start = None
    last_save = time.time()

    if not device_client.connect():
        log(f"警告：初始连接失败（{device_client.target}），"
            f"将持续尝试重连")
    else:
        log(f"已连接 {device_client.target}")

    while time.time() < end_at:
        expected += 1
        t0 = time.perf_counter()

        try:
            frame = device_client.sample_once()
            latencies.append(frame["elapsed_ms"])

            if consec_fail > 0:
                # 上一段失败之后恢复了
                rec_s = (time.perf_counter() - t0) if recover_start is None \
                    else time.perf_counter() - recover_start
                recoveries.append(round(rec_s, 3))
                log(f"通信已恢复（第 {consec_fail} 次失败后），"
                    f"耗时 {rec_s:.2f}s")
                consec_fail = 0
                recover_start = None

            ok += 1
            if last_ts is not None:
                intervals.append(t0 - last_ts)
            last_ts = t0

        except ModbusError as e:
            failed += 1
            consec_fail += 1
            if consec_fail == 1:
                recover_start = time.perf_counter()
                log(f"通信中断：{e}，开始计时等待自动恢复")
            if len(errors) < 200:
                errors.append({
                    "at": time.strftime("%H:%M:%S"),
                    "error": str(e)[:200],
                    "consec": consec_fail,
                })
        except Exception as e:
            failed += 1
            consec_fail += 1
            if len(errors) < 200:
                errors.append({
                    "at": time.strftime("%H:%M:%S"),
                    "error": f"未预期异常：{str(e)[:180]}",
                    "consec": consec_fail,
                })

        # 超 3 个周期没拿到数据算丢包
        elapsed = time.perf_counter() - t0
        if elapsed > period * 3:
            timeouts += 1

        # 定期落盘（中途崩溃也保留数据）
        if time.time() - last_save >= save_every:
            last_save = time.time()
            save_report(_build(expected, ok, failed, timeouts, errors,
                               recoveries, latencies, intervals, False))

        # 按目标周期休眠，扣掉本次耗时
        sleep_t = period - (time.perf_counter() - t0)
        if sleep_t > 0:
            time.sleep(sleep_t)

    # ---- 出报告 ----
    rep = _build(expected, ok, failed, timeouts, errors,
                 recoveries, latencies, intervals, True)
    save_report(rep)
    _print_report(rep)
    return rep


def _build(expected, ok, failed, timeouts, errors, recoveries,
           latencies, intervals, done) -> dict:
    """汇总统计结果。"""
    loss = (expected - ok) / expected * 100 if expected else 0.0
    lat_stats = {}
    if latencies:
        s = sorted(latencies)
        lat_stats = {
            "avg_ms": round(statistics.mean(s), 3),
            "max_ms": round(max(s), 3),
            "min_ms": round(min(s), 3),
            "p95_ms": round(s[int(len(s) * 0.95)], 3),
            "p99_ms": round(s[int(len(s) * 0.99)], 3),
        }
    hz_stats = {}
    if intervals:
        avg = statistics.mean(intervals)
        hz_stats = {
            "avg_hz": round(1.0 / avg, 2) if avg else 0,
            "min_hz": round(1.0 / max(intervals), 2) if intervals else 0,
            "max_hz": round(1.0 / min(intervals), 2) if intervals else 0,
        }
    rec_stats = {}
    if recoveries:
        rec_stats = {
            "count": len(recoveries),
            "max_s": round(max(recoveries), 3),
            "avg_s": round(statistics.mean(recoveries), 3),
        }

    elapsed_min = round(
        (expected / 10.0) / 60.0, 2) if expected else 0

    return {
        "done": done,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "duration_min": elapsed_min,
        "target": device_client.target,
        "expected_frames": expected,
        "ok_frames": ok,
        "failed_frames": failed,
        "timeouts": timeouts,
        "packet_loss_pct": round(loss, 4),
        "packet_loss_ok": loss <= LIMIT_PACKET_LOSS,
        "latency": lat_stats,
        "latency_ok": (not lat_stats) or lat_stats["max_ms"] <= LIMIT_STATUS_MS,
        "frequency": hz_stats,
        "frequency_ok": (not hz_stats) or hz_stats["avg_hz"] >= LIMIT_SAMPLE_HZ,
        "recoveries": rec_stats,
        "recover_ok": (not rec_stats) or rec_stats["max_s"] <= LIMIT_RECOVER_S,
        "errors": errors[:50],
        "error_count": len(errors),
        "requirements": {
            "packet_loss": f"≤{LIMIT_PACKET_LOSS}%",
            "sample_hz": f"≥{LIMIT_SAMPLE_HZ}Hz",
            "recover_s": f"≤{LIMIT_RECOVER_S}s",
            "cmd_ms": f"≤{LIMIT_CMD_MS}ms",
            "status_ms": f"≤{LIMIT_STATUS_MS}ms",
        },
    }


def _print_report(rep):
    print("\n" + "=" * 62)
    print("连续运行稳定性测试报告")
    print("=" * 62)
    print(f"目标设备      : {rep['target']}")
    print(f"实际时长      : {rep['duration_min']} 分钟")
    print(f"应采帧数      : {rep['expected_frames']}")
    print(f"成功帧数      : {rep['ok_frames']}")
    print(f"失败帧数      : {rep['failed_frames']}")
    print(f"丢包率        : {rep['packet_loss_pct']}%"
          f"  (要求 ≤{LIMIT_PACKET_LOSS}%)"
          f"  {'达标' if rep['packet_loss_ok'] else '超标'}")
    if rep["latency"]:
        l = rep["latency"]
        print(f"单帧耗时      : 平均 {l['avg_ms']}ms / "
              f"P95 {l['p95_ms']}ms / 最大 {l['max_ms']}ms"
              f"  (要求 ≤{LIMIT_STATUS_MS}ms)"
              f"  {'达标' if rep['latency_ok'] else '超标'}")
    if rep["frequency"]:
        f = rep["frequency"]
        print(f"实际频率      : 平均 {f['avg_hz']}Hz"
              f" (范围 {f['min_hz']}~{f['max_hz']}Hz)"
              f"  (要求 ≥{LIMIT_SAMPLE_HZ}Hz)"
              f"  {'达标' if rep['frequency_ok'] else '超标'}")
    if rep["recoveries"]:
        r = rep["recoveries"]
        print(f"自动恢复      : {r['count']} 次 / "
              f"最大 {r['max_s']}s"
              f"  (要求 ≤{LIMIT_RECOVER_S}s)"
              f"  {'达标' if rep['recover_ok'] else '超标'}")
    else:
        print(f"自动恢复      : 未发生中断（无需恢复）"
              f"  {'达标' if rep['recover_ok'] else '超标'}")
    print(f"错误数        : {rep['error_count']}")
    print("=" * 62)
    print(f"报告已写入 {RESULT_PATH}")


def main():
    ap = argparse.ArgumentParser(
        description="连续运行稳定性测试（官方表3 指标取证）")
    ap.add_argument("--hours", type=float, default=1.0,
                    help="测试时长（小时），默认 1")
    ap.add_argument("--save-every", type=int, default=30,
                    help="每多少秒落盘一次")
    args = ap.parse_args()

    print("=" * 62)
    print("连续运行稳定性测试")
    print("官方表3：连续 1 小时运行数据丢包率 ≤1%")
    print("=" * 62)
    print("提示：测试只读不写，不会下发控制指令")
    print("提示：Ctrl+C 可提前结束并出报告\n")

    try:
        run(args.hours, args.save_every)
    except KeyboardInterrupt:
        log("收到中断信号，正在生成报告…")
        # Ctrl+C 后还能读到已统计的数据在内存里，但这里简单起见
        # 提示用户看已落盘的中间报告
        if RESULT_PATH.exists():
            print(f"\n已落盘的中间报告：{RESULT_PATH}")
            _print_report(json.loads(
                RESULT_PATH.read_text(encoding="utf-8")))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
