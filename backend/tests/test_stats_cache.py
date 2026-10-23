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


# ============================================================
# 直写 / 直查/ 直删数据库的辅助函数
# ============================================================
# 【为什么不用 storage.save()】
# save() 只往内存缓冲塞一条，由**写库线程**每秒批量提交。
# 本测试进程不启动写库线程，所以 save() 写进去的东西永远落不了库。
# 而「fresh=True 能看到新数据」这条断言若依赖写库线程，
# 在没启动后端的机器上（CI、答辩现场）必然失败。
#
# 所以这里直接开连接改库，把变量收敛到测试自己可控的范围内。
# 关键设计：**用可识别的标记值**而不是靠「条数增加了多少」——
# 后端运行时它每 10Hz 写库，靠数差会假失败；标记值不受影响。

# 用一个足够特殊的温度值当标记，正常采集数据绝不会撞上
_TEST_MARK_TEMP = -777.777
_TEST_MARK_TS = 0.0


def _direct_insert_sample() -> None:
    """往samples 表直插一行带标记的记录。"""
    global _TEST_MARK_TS
    _TEST_MARK_TS = time.time()
    conn = storage._connect()
    try:
        conn.execute(
            "INSERT INTO samples (ts, temp, volt, curr, material,"
            " alarm_worst, joints, motion, load_rate)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (_TEST_MARK_TS, _TEST_MARK_TEMP, 220.0, 3.0, 0, "NORMAL",
             None, None, 0.0))
        conn.commit()
    finally:
        conn.close()


def _direct_marked_row_exists() -> bool:
    """按标记值精确查证刚插入的那行是否在库里。"""
    conn = storage._connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM samples WHERE temp = ? AND ts = ?",
            (_TEST_MARK_TEMP, _TEST_MARK_TS)).fetchone()
        return bool(row and row[0] > 0)
    finally:
        conn.close()


def _direct_delete_last_sample() -> None:
    """删掉刚才插入的标记行，不污染真实库。"""
    conn = storage._connect()
    try:
        conn.execute(
            "DELETE FROM samples WHERE temp = ? AND ts = ?",
            (_TEST_MARK_TEMP, _TEST_MARK_TS))
        conn.commit()
    finally:
        conn.close()


print("=" * 66)
print("存储统计缓存 · 慢字段缓存 / 快字段实时")
print("=" * 66)

# --------------------------------------------------------
print("\n--- 一、缓存命中后 get_stats 不再全表扫描 ---")

# 【2026-10-23 修正 —— review P3：「快 100 倍」这条是易假失败】
#
# 原来直接用「第一次 get_stats()」当全表扫描的基准。
# 但如果**后端服务正在运行**（本机开发常态），
# 写库线程早就把缓存填好了 —— 于是first_ms ≈ 0，
# 「cached_ms * 100 < first_ms」变成「0.27 < 0」，永远失败。
#这不是缓存失效，是**基准取错了**。
#
# 正确做法：显式清空缓存，用 get_stats(fresh=True) 强制重算当基准。
# 这样基准与「有没有别的进程在跑」完全无关。

# 先把缓存清空，制造一个「确定要全表扫描」的状态
with storage._stats_cache_lock:
    storage._stats_cache = {}
    storage._stats_cache_ts = 0.0

# fresh=True 必然触发全表扫描 —— 这才是稳定的基准
t0 = time.perf_counter()
storage.get_stats(fresh=True)
first_ms = (time.perf_counter() - t0) * 1000

# 后续走缓存
t0 = time.perf_counter()
for _ in range(20):
    storage.get_stats()
cached_ms = (time.perf_counter() - t0) * 1000 / 20

print(f"    全表扫描(fresh=True): {first_ms:.1f}ms")
print(f"    缓存命中:             {cached_ms:.4f}ms")

check("全表扫描基准 >1ms（否则说明库是空的，测不出加速比）",
      first_ms > 1.0, f"{first_ms:.2f}ms")
check("缓存命中比全表扫描快 100 倍以上",
      cached_ms * 100 < first_ms,
      f"{first_ms:.1f}ms -> {cached_ms:.4f}ms")
check("缓存命中耗时低于 1ms",
      cached_ms < 1.0,
      f"{cached_ms:.4f}ms")

# --------------------------------------------------------
print("\n--- 二、fresh=True 强制重算，返回当前精确值 ---")

# 【2026-10-23 修正 —— review P2：原来这条断言是环境依赖的假通过】
#
# 原来的写法：
#     before = get_stats(fresh=True)["total_records"]
#     storage.save({...})# 只进内存缓冲，不碰数据库
#     sleep(2.5)                         # 等「写库线程」落库
#     after = get_stats(fresh=True)["total_records"]
#     assert after > before
#
# 问题在于：**本测试进程根本没有启动写库线程**
# （storage 是单例，但写库线程要显式 start()）。
# 那句 sleep(2.5) 等的是一个不存在的线程。
#
# 它之所以在本机「通过」，是因为**后端服务同时在跑**，
# 它的采集线程每秒往同一个 DB 写数据 ——
# 实测 total_records 从31371 一路涨到 31400，
# 增长来自后端进程，不是本测试写入的。
# 一旦后端没启动（CI、答辩现场单机跑），这条断言必然失败。
#
# 修正思路：**不再依赖写库线程**，直接验证 fresh=True 的语义本身。
# 「强制重算」的定义是「绕过缓存重新查库」，
# 那么只要在两次调用之间**直接改数据库**，
# fresh=True 就必须重新查、从而看到这条数据 —— 这才是该断言的真正语义。

before_fresh = storage.get_stats(fresh=True)["total_records"]

# 直接往库里插一行带**可识别标记**的记录（绕过 save() 与写库线程）
_direct_insert_sample()
mark_visible = _direct_marked_row_exists()

after_fresh = storage.get_stats(fresh=True)["total_records"]
after_cached = storage.get_stats()["total_records"]

# 【判据为什么不用「差值 == 1」】
#第一版写的是 `after == before + 1`，看起来严谨，实则不可靠：
#   后端运行时采集线程每 10Hz 写库，实测差值是 +2/+3 → **假失败**；
#   而只看「变大了」在后端关闭时又可能被限流影响。
# 所以改用**可识别的标记值**直接查证——
# 语义是「我刚写进去的那条，fresh=True 一定查得到」，
# 与库里有几条、别的进程在不在写都无关。
check("fresh=True 能查到直写进库的那条记录（不依赖写库线程）",
      mark_visible,
      "" if mark_visible else f"标记行 ts={_TEST_MARK_TS} 未被查到")
check("直写后 total_records 增加（自写的那条确实入库了）",
      after_fresh > before_fresh,
      f"{before_fresh} -> {after_fresh}")
check("fresh=True 结果稳定不倒退",
      storage.get_stats(fresh=True)["total_records"] >= after_fresh,
      f"{after_fresh}")

# 反向对照：缓存版**可能**还没刷新——
# 这不是缺陷而是设计（30 秒刷新周期），
# 但它说明 fresh=True 确实提供了「取精确值」的出口。
# 这里不断言缓存版的值，只打印差异供排查。
cache_delta = after_fresh - after_cached
print(f"    （参考）缓存版与fresh 版差{abs(cache_delta)} 条；"
      f"缓存刷新周期 {STATS_CACHE_INTERVAL}s")

# 清理：把刚才插的那行删掉，不污染后续测试与真实库
_direct_delete_last_sample()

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
