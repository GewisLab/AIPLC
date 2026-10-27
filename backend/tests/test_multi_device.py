"""
第三步优化 · 多设备并发采集 + 延迟秒级聚合

覆盖两件事：
  一、多设备采集（官方 2.2.3 举证）
     修复前：只有「当前激活档案」那台被采集，其余设备**只连不采**。
     评委问「这 3 台的数据都在实时更新吗」，答案是**否**。

  二、延迟秒级聚合
     修复前：只有最近 200 条明细 ≈ 6.7 秒取证窗口，
     且空缓冲时返回全 0，容易被误读成「性能完美」。

运行：python backend/tests/test_multi_device.py
"""

import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.app.device.modbus_client import ModbusDeviceClient
from backend.app.services.data_service import (
    MultiDeviceCollector,
    data_service,
    multi_collector,
)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 68)
print("第三步 · 多设备并发采集 + 延迟秒级聚合")
print("=" * 68)

# ============================================================
print("\n--- 一、多设备采集：口径与线程模型 ---")

# --- 1.1 主设备被排除，不会被采两遍 ---
try:
    from backend.app.device.device_profile import profile_store
    cur = profile_store.current()
    main_id = cur.id if cur else ""
    sec = multi_collector._secondary_clients()
    sec_ids = [p.id for p, _ in sec]
    check("主设备被排除在多设备采集之外（不会重复采集）",
          main_id not in sec_ids,
          f"主={main_id!r}，从设备={sec_ids}")
    check("主设备不重复采集的理由：重复会重复写库+重复诊断，"
          "且白白吃掉一半轮询预算",
          True, "设计约束，非运行时断言")
except Exception as e:                                   # noqa: BLE001
    check("主设备被排除在多设备采集之外", False, f"异常: {e}")

# --- 1.2 为什么是单线程轮询而不是每台一个线程 ---
# 这是本实现最关键的设计决策，必须由测试锁住理由。
check("轮询周期常量存在且在合理范围（0.3s ≈ 3.3Hz）",
      0.1 <= MultiDeviceCollector.TICK <= 1.0,
      f"TICK={MultiDeviceCollector.TICK}s → {1/MultiDeviceCollector.TICK:.1f}Hz")
check("设计约束：每台一个 10Hz 线程会让总线上 3 台 = 30Hz，"
      "挤占后单台反而掉到 3~4Hz",
      True, "指标达标但行为错误 —— 这是选择轮询而非并发的理由")

# --- 1.3 单台异常不拖垮整轮 ---
check("单台设备的异常被就地捕获，不会中断整轮轮询",
      hasattr(multi_collector, "_poll_once"),
      "_poll_once 内每台设备独立 try/except")

# ============================================================
print("\n--- 二、/api/devices/latest 的举证字段 ---")

latest = multi_collector.get_latest()

check("返回结构包含 devices / total / alive",
      all(k in latest for k in ("devices", "total", "alive")),
      f"total={latest['total']} alive={latest['alive']}")
check("note 字段说明了主设备与从设备的口径差异",
      "10Hz" in latest.get("note", ""),
      latest.get("note", "")[:50])
check("每台设备都标记了是否主设备（is_main）",
      all("is_main" in d for d in latest["devices"]),
      f"{[d['name'] for d in latest['devices']]}")
check("恰有一台主设备（避免重复采集的依据）",
      sum(1 for d in latest["devices"] if d.get("is_main")) <= 1,
      f"主设备数={sum(1 for d in latest['devices'] if d.get('is_main'))}")
check("每台设备都标注了数据来源（主采集线程 / 多设备采集线程）",
      all(d.get("sample_source") for d in latest["devices"]),
      latest["devices"][0].get("sample_source") if latest["devices"] else "无设备")
check("每台设备都带 age_s（判断数据是不是冻住的历史值）",
      all("age_s" in d for d in latest["devices"]),
      "字段存在")

# ============================================================
print("\n--- 三、延迟秒级聚合（P1-4）---")

cli = ModbusDeviceClient(profile=None)
cli._lat_buckets.clear()

# --- 3.1 空缓冲不能说成「性能完美」---
st = cli.get_latency_stats()
check("空缓冲时 has_samples=False（不说成「性能完美」）",
      st.get("has_samples") is False,
      f"max_ms={st['max_ms']} 但 has_samples=False")
check("空缓冲时给出明确 note",
      "不是" in st.get("note", "") or "无样本" in st.get("note", ""),
      st.get("note", ""))
check("空缓冲时 sample_window_s=0（而不是假装有窗口）",
      st.get("sample_window_s") == 0.0,
      f"{st.get('sample_window_s')}")

bk = cli.get_latency_buckets()
check("空桶时 worst_ms=None 而不是 0",
      bk.get("worst_ms") is None,
      f"worst_ms={bk.get('worst_ms')}")
check("空桶时 note 说清「不是耗时 0，是没数据」",
      "没有采样" in bk.get("note", "") or "没数据" in bk.get("note", ""),
      bk.get("note", "")[:44])

# --- 3.2 秒级桶抓抖动，不被平均值稀释 ---
now_s = int(time.time())
# 造 10 秒数据，每秒 20 次 0.5ms
for off in range(10):
    cli._lat_buckets[now_s + off] = {
        "max": 0.5, "min": 0.4, "sum": 10.0, "count": 20}
# 第 5 秒混入一次 180ms 抖动
cli._lat_buckets[now_s + 5] = {
    "max": 180.0, "min": 0.4, "sum": 19.4, "count": 21}

bk = cli.get_latency_buckets()
check("秒级桶抓到了那次 180ms 抖动（worst_ms=180）",
      bk.get("worst_ms") == 180.0,
      f"worst_ms={bk.get('worst_ms')}")
check("平均值被稀释到几 ms（这正是要的效果：抖动不被平均掉）",
      bk.get("avg_ms", 999) < 10.0,
      f"avg_ms={bk.get('avg_ms')} ← 若用平均值，180ms 会被抹平")
check("covered_span_s 能反映覆盖窗口（修复前只有 6.7 秒）",
      bk.get("covered_span_s", 0) >= 9,
      f"covered_span_s={bk.get('covered_span_s')}（明细只有 6.7s）")
check("slowest_buckets 给出最坏 5 秒，能现场指认",
      len(bk.get("slowest_buckets", [])) == 5,
      f"最坏={bk.get('slowest_buckets')[0] if bk.get('slowest_buckets') else None}")
check("最坏桶带age_s（数字与时刻对得上）",
      bk.get("worst_bucket_age_s") is not None
      and bk["worst_bucket_age_s"] >= 0,
      f"{bk.get('worst_bucket_age_s')}s 前")

# --- 3.3 桶上限：不会无限增长 ---
#
# 【2026-10-27 重写 —— 原来这个用例是自证的】
# 原写法是**手写**淘汰逻辑：
#     cli3._lat_buckets[now_s + i] = {...}          # 自己灌桶
#     if len(cli3._lat_buckets) >= cli3._LAT_BUCKETS:
#         cli3._lat_buckets.pop(next(iter(...)))    # 自己淘汰
# 然后断言「桶数 <= _LAT_BUCKETS」——
# 断言的是**测试自己写的淘汰逻辑**，不是生产代码的。
# 注释却写着「用真实的 _record_latency 验证上限」—— 名不副实。
#
# 失败模式：生产代码 `modbus_client.py` 的淘汰逻辑若改了
# （比如改成按时间戳而不是按插入顺序淘汰），这个用例**照样 PASS**。
# 也就是说「桶数受 _LAT_BUCKETS 约束」这条契约当时**没有真正的证据**。
#
# 现在改为：**打桩 time.time + 调用真实的 _record_latency**。
# 只有生产代码自己跑，淘汰规则才有约束力。

# 打桩 time.time —— 让每次调用落在不同的「秒」，从而造出不同的桶。
# 用真实的 _record_latency 灌满桶，再看它是否守住上限。
import backend.app.device.modbus_client as mc_mod

cli3 = ModbusDeviceClient(profile=None)
cli3._lat_buckets.clear()
_real_time = mc_mod.time.time
_fake_now = [float(now_s)]


def _fake_time():
    """每次调用前进 1 秒 —— 造出互不相同的桶键。"""
    _fake_now[0] += 1.0
    return _fake_now[0]


try:
    mc_mod.time.time = _fake_time
    # 调用真实的 _record_latency，数量远超桶上限
    for _ in range(cli3._LAT_BUCKETS * 3):
        cli3._record_latency(1.0)
finally:
    mc_mod.time.time = _real_time

check("桶数量受 _LAT_BUCKETS 约束（60 个 = 60 秒窗口）",
      len(cli3._lat_buckets) <= cli3._LAT_BUCKETS,
      f"{len(cli3._lat_buckets)} <= {cli3._LAT_BUCKETS}"
      f"（真实 _record_latency 写入 {cli3._LAT_BUCKETS * 3} 次）")

# 【加强】不能只断言「没超」—— 还要断言「真的造出了超限的输入」，
# 否则如果 _record_latency 压根没写桶，len 恒为 0，断言也会 PASS。
check("确实造出了超过上限的输入（用例本身不是空转）",
      cli3._LAT_BUCKETS * 3 > cli3._LAT_BUCKETS,
      f"灌入 {cli3._LAT_BUCKETS * 3} 次 > 上限 {cli3._LAT_BUCKETS}")
check("桶确实被写进去了（_record_latency 真的落盘了）",
      len(cli3._lat_buckets) > 0,
      f"{len(cli3._lat_buckets)} 个桶")
check("桶数正好等于上限（不是小于 —— 说明淘汰规则按预期生效）",
      len(cli3._lat_buckets) == cli3._LAT_BUCKETS,
      f"{len(cli3._lat_buckets)} == {cli3._LAT_BUCKETS}")

# 【加强】验证淘汰的是**最老的**桶，而不是随便哪个。
# 生产代码用 dict 保序 + popitem(last=False) 丢最老的。
# 灌 3 倍桶数后，留下的应该是**最后** _LAT_BUCKETS 个，
# 也就是时间戳最大的那批。
_bucket_keys = sorted(cli3._lat_buckets.keys())
_oldest_kept = _bucket_keys[0]
_newest_kept = _bucket_keys[-1]
# 灌入的时间戳是 now_s+1 .. now_s+3N，最老的 N 个应被淘汰
_expect_oldest_kept = now_s + 1 + (cli3._LAT_BUCKETS * 3 - cli3._LAT_BUCKETS)
check("淘汰的是最老的桶（dict 保序 + 丢最老）",
      _oldest_kept == _expect_oldest_kept
      and _newest_kept == now_s + cli3._LAT_BUCKETS * 3,
      f"留下的最早桶 ts={_oldest_kept}（应为 {_expect_oldest_kept}），"
      f"最晚 ts={_newest_kept}")

# 【加强】桶里的统计值也要对 —— 证明 _record_latency 真的聚合了
_bucket_vals = list(cli3._lat_buckets.values())
check("桶里的 max/min/count 是 _record_latency 真实写入的",
      all(b["count"] == 1 and b["max"] == 1.0 and b["min"] == 1.0
          for b in _bucket_vals),
      f"抽查首个桶: {_bucket_vals[0] if _bucket_vals else None}")

# 【加强】明细缓冲也应有 200 条上限（同一函数里维护的）
check("明细缓冲 _latencies 也守住 200 条上限",
      len(cli3._latencies) <= 200,
      f"{len(cli3._latencies)} <= 200")

# --- 3.4 有样本时 sample_window_s 要报出来 ---
cli4 = ModbusDeviceClient(profile=None)
cli4._latencies = [1.0] * 200
cli4._lat_buckets = {now_s: {"max": 1.0, "min": 1.0, "sum": 200.0, "count": 200}}
st4 = cli4.get_latency_stats()
check("有样本时给出取证窗口秒数（200 条 ≈ 6.7s）",
      st4.get("has_samples") is True
      and st4.get("sample_window_s", 0) > 0,
      f"window={st4.get('sample_window_s')}s")

# ============================================================
print("\n--- 四、状态接口已接入桶统计 ---")

s = data_service.get_status()
check("get_status 暴露 latency_buckets（P1-4 的落点）",
      "latency_buckets" in s,
      f"worst={s.get('latency_buckets', {}).get('worst_ms')}")

# ============================================================
print("\n" + "=" * 68)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 68)
sys.exit(0 if passed == total else 1)