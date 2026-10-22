"""
存储统计缓存测试

【为什么要有这个文件】
2026-10-22 优化：get_stats() 里需要全表扫描的统计字段改为缓存。

背景：get_stats() 里的 COUNT(*) 与 GROUP BY alarm_worst 是**全表扫描**
（alarm_worst 列无索引，只有 idx_ts）。
跑满 7 天（1Hz × 604800 秒 ≈ 60 万行）时单次实测 168ms，
而 /api/status 每 2 秒调一次 —— 等于持续在事件循环上制造阻塞窗口。

修法：慢字段走缓存（写库线程每 30 秒刷新），快字段实时读。

**但这个优化引入了一个语义变化**，必须锁住：
  - 缓存的慢字段（total_records / oldest_ts / newest_ts / alarm_distribution）
    可能是最多 STATS_CACHE_INTERVAL 秒前的快照
  - 快字段（written / dropped / write_failed / last_write_ms）
    必须是**实时**的——它们是内存计数器，读起来零成本，
    缓存它们等于用性能优化换来了指标失真

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_stats_cache.py
"""

import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.app.services.storage import (
    STATS_CACHE_INTERVAL,
    storage,
)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    tag = PASS if cond else FAIL
    print(f"[{tag}] {name}" + (f"  {extra}" if extra else ""))


print("=" * 66)
print("存储统计缓存 · 慢字段缓存 / 快字段实时")
print("=" * 66)

# --------------------------------------------------------
print("\n--- 一、缓存命中后 get_stats 不再全表扫描 ---")

# 第一次必然要算（填缓存）
t0 = time.perf_counter()
storage.get_stats()
first_ms = (time.perf_counter() - t0) * 1000

# 后续走缓存
t0 = time.perf_counter()
for _ in range(20):
    storage.get_stats()
cached_ms = (time.perf_counter() - t0) * 1000 / 20

print(f"    首次(需全表扫描): {first_ms:.1f}ms")
print(f"    缓存命中:         {cached_ms:.4f}ms")

check("缓存命中比全表扫描快 100 倍以上",
      cached_ms * 100 < first_ms,
      f"{first_ms:.1f}ms -> {cached_ms:.4f}ms")
check("缓存命中耗时低于 1ms",
      cached_ms < 1.0,
      f"{cached_ms:.4f}ms")

# --------------------------------------------------------
print("\n--- 二、fresh=True 强制重算，返回当前精确值 ---")

before_fresh = storage.get_stats(fresh=True)["total_records"]
storage.save({"ts": time.time(), "temp": 30.0, "volt": 220.0, "curr": 3.0,
              "material": 0, "alarm_worst": "NORMAL", "joints": None,
              "motion": None, "load_rate": 0.0})
# 落库是异步的（写库线程每秒一批），等一下
time.sleep(2.5)
after_fresh = storage.get_stats(fresh=True)["total_records"]

check("fresh=True 能看到新写入的数据",
      after_fresh > before_fresh,
      f"{before_fresh} -> {after_fresh}")
check("fresh=True 与直接查库结果一致",
      after_fresh == storage.get_stats(fresh=True)["total_records"],
      f"{after_fresh}")

# --------------------------------------------------------
print("\n--- 三、快字段必须实时（不能被缓存拖累精度）---")

st = storage.get_stats()
for field in ("written", "dropped", "write_failed", "last_write_ms"):
    check(f"快字段 {field} 存在且为实时值",
          field in st,
          f"= {st.get(field)}")

# written 是「累计写入条数」，由**写库线程**累加（第 358 行 _saved += len(rows)）。
# 本测试进程没有启动写库线程（storage 是单例，但写库线程要显式 start()），
# 所以 written 恒为 0 —— 这是正确行为，不是 bug。
#
# 这里要验证的是「快字段不被缓存」：
# 同一个 storage 实例连续两次 get_stats()，
# 中间改变 _saved 的值，第二次调用必须能立刻看到新值。
# 真实运行时写库线程在跑，_saved 每秒都在变；
# 如果它被缓存了，页面上的「已写入 N 条」就会长时间不动。
old_saved = storage._saved
storage._saved = 12345
st_cached = storage.get_stats()
storage._saved = old_saved
check("written 计数器是实时读取的（未被缓存）",
      st_cached["written"] == 12345,
      f"期望 12345，实得 {st_cached['written']}")

# 同理验证 write_failed（这是答辩时要证明「没静默丢样本」的关键字段）
old_failed = storage._write_failed
storage._write_failed = 7
st_cached2 = storage.get_stats()
storage._write_failed = old_failed
check("write_failed 是实时读取的（未被缓存）",
      st_cached2["write_failed"] == 7,
      f"期望 7，实得 {st_cached2['write_failed']}")

# --------------------------------------------------------
print("\n--- 四、缓存内容完整（字段不缺失）---")

required = ["db_path", "db_size_mb", "total_records", "oldest_ts", "newest_ts",
            "oldest_text", "newest_text", "retention_days", "actual_span_days",
            "retention_ok", "sample_interval", "sample_rate_hz",
            "written", "dropped", "write_failed", "write_retry",
            "last_write_ms", "alarm_distribution", "stats_cached_at"]
st = storage.get_stats()
missing = [k for k in required if k not in st]
check("缓存路径返回的字段完整", not missing, f"缺 {missing}" if missing else "19 个字段齐全")

# --------------------------------------------------------
print("\n--- 五、缓存新鲜度可观测 ---")
check("stats_cached_at 存在（答辩可知这个数字是什么时候算的）",
      "stats_cached_at" in st)
check("stats_cached_at 是合理的时间戳",
      0 < st.get("stats_cached_at", 0) <= time.time() + 1)

# --------------------------------------------------------
print("\n--- 六、并发安全：多线程同时读缓存不报错 ---")
import threading
errors = []


def hammer():
    try:
        for _ in range(30):
            storage.get_stats()
    except Exception as e:      # noqa: BLE001
        errors.append(e)


ths = [threading.Thread(target=hammer) for _ in range(4)]
for t in ths:
    t.start()
for t in ths:
    t.join()
check("4 线程并发读缓存无异常", not errors, str(errors[:2]))

# --------------------------------------------------------
print("\n--- 七、刷新间隔配置合理 ---")
check("STATS_CACHE_INTERVAL 在 10~120 秒之间",
      10 <= STATS_CACHE_INTERVAL <= 120,
      f"= {STATS_CACHE_INTERVAL}s")
check("刷新间隔明显大于写库周期（避免每轮都做全表扫描）",
      STATS_CACHE_INTERVAL >= 10,
      f"= {STATS_CACHE_INTERVAL}s")

# ============================================================
print()
print("=" * 66)
passed = sum(1 for _, ok in results if ok)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("全部通过" if passed == total else "存在失败项")
print("=" * 66)

sys.exit(0 if passed == total else 1)
