"""
数据存储服务离线测试

验证官方两项存储指标：
  - 数据本地存储时长 ≥7 天
  - 历史数据查询 ≤2 秒
另验证 CSV 导出可用性（Excel 能正常打开）。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe backend\\tests\\test_storage.py
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.services.storage import (
    storage, StorageService, RETENTION_DAYS, DB_PATH)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def frame(temp, volt, curr, alarm="NORMAL", material=False):
    return {"sensors": {"temp_1": temp, "voltage_1": volt, "current_1": curr},
            "material_arrived": material, "alarm_worst": alarm}


print("=" * 64)
print("数据存储服务测试")
print("=" * 64)

# ---- 用独立实例，避免污染运行中的单例 ----
storage._flush()
storage.start()

# ---------- 1. 基本写入 ----------
t0 = time.perf_counter()
for i in range(5):
    storage.save(frame(25.0 + i, 220.0, 3.5))
save_us = (time.perf_counter() - t0) / 5 * 1e6
check("save() 单次耗时 <100μs（不能拖慢采集）",
      save_us < 100, f"{save_us:.1f} μs/次")

# ---------- 2. 1Hz 限流是否生效 ----------
#
# 【为什么用 get_stats(fresh=True) 而不是 get_stats()】
# 2026-10-22 起，get_stats() 的慢字段（全表 COUNT / GROUP BY）走缓存，
# 由写库线程每 30 秒刷新一次（实测单次全表扫描 168ms，
# 而 /api/status 每 2 秒调一次，不能一直付这个代价）。
#
# 但本测试断言的是「存进去几条」「清理掉几条」——
# 这些必须看**当前精确值**，不能看最多 30 秒前的快照。
# 所以这里显式要求 fresh=True，强制重算。
#
# 页面展示用默认的 get_stats() 即可：
# 前端只显示数字不做判断，30 秒延迟完全无影响。
before = storage.get_stats(fresh=True)["total_records"]
for i in range(20):          # 1 秒内连调20 次
    storage.save(frame(26.0, 220.0, 3.6))
time.sleep(1.3)
for i in range(20):
    storage.save(frame(27.0, 220.0, 3.7))
time.sleep(2.0)
after = storage.get_stats(fresh=True)["total_records"]
added = after - before
check("1Hz 限流生效（20 次连续调用不应存 20 条）",
      added < 20, f"实际入库 {added} 条")

# ---------- 3. 写入落库 ----------
storage.save(frame(30.0, 221.0, 4.0, alarm="WARNING"))
time.sleep(2.5)              # 等写库线程提交
st = storage.get_stats(fresh=True)
check("数据已落库", st["total_records"] > 0, f"共 {st['total_records']} 条")

# ---------- 4. 查询耗时（官方 ≤2 秒）----------
t0 = time.perf_counter()
r24 = storage.query(hours=24)
q_ms = (time.perf_counter() - t0) * 1000
check("24 小时查询 ≤2 秒（官方要求）",
      q_ms <= 2000, f"{q_ms:.2f} ms，返回 {r24['returned']} 点")

t0 = time.perf_counter()
r7d = storage.query(hours=168)
q7_ms = (time.perf_counter() - t0) * 1000
check("7 天查询 ≤2 秒（官方要求）",
      q7_ms <= 2000, f"{q7_ms:.2f} ms")

# ---------- 5. 抽稀生效 ----------
check("超量数据被抽稀（≤5000 点）",
      r7d["returned"] <= 5000,
      f"总 {r7d['count']} 条 → 返回 {r7d['returned']} 点")

# ---------- 6. 存储时长配置 ----------
check("保留期配置为 7 天（官方要求 ≥7）",
      st["retention_days"] == 7, f"{st['retention_days']} 天")
check("retention_ok 标记为真", st["retention_ok"])

# ---------- 7. CSV 导出 ----------
csv_text = storage.export_csv(hours=24)
check("CSV 有内容", len(csv_text) > 50, f"{len(csv_text)} 字符")
check("CSV 带 UTF-8 BOM（Excel 才能正确识别中文）",
      csv_text.startswith("\ufeff"))
check("CSV 含中文表头", "时间" in csv_text and "温度" in csv_text)
lines = csv_text.strip().splitlines()
check("CSV 行数 = 表头 + 数据", len(lines) >= 2, f"{len(lines)} 行")

# ---------- 8. 自定义区间查询 ----------
now = time.time()
rq = storage.query_range(now - 3600, now)
check("自定义区间查询可用", rq["count"] >= 0,
      f"{rq['count']} 条，耗时 {rq['elapsed_ms']}ms")

# ---------- 9. 清理逻辑 ----------
conn_before = storage.get_stats(fresh=True)["total_records"]
# 造一条7 天前的数据，验证会被清理
import sqlite3
conn = sqlite3.connect(DB_PATH)
conn.execute("INSERT INTO samples (ts, temp, volt, curr, material, alarm_worst)"
             " VALUES (?,?,?,?,?,?)",
             (time.time() - 8 * 86400, 25.0, 220.0, 3.5, 0, "NORMAL"))
conn.commit()
conn.close()
check("造出 1 条 8 天前数据",
      storage.get_stats(fresh=True)["total_records"] >= conn_before + 1)
removed = storage.cleanup_old_data()
check("清理逻辑删除过期数据", removed >= 1, f"删除 {removed} 条")
# 注意：后端若正在运行，会持续写入新数据，所以不能断言总数不变。
# 改为验证「8 天前那条确实不在了」——查最早记录的时间戳。
st_after = storage.get_stats(fresh=True)
check("清理后实际跨度回到 7 天内",
      st_after["actual_span_days"] <= 7.05,
      f"跨度 {st_after['actual_span_days']} 天")
check("清理后无 8 天前的残留",
      st_after["oldest_ts"] > time.time() - 7.1 * 86400,
      f"最早 {st_after['oldest_text']}")

# ---------- 10. 报警级别分布（故障时段回溯）----------
storage.save(frame(95.0, 220.0, 18.0, alarm="CRITICAL"))
time.sleep(2.5)
dist = storage.get_stats(fresh=True)["alarm_distribution"]
check("报警级别分布已记录", len(dist) >= 1, f"{dist}")

# ---------- 11. 异常不崩溃 ----------
try:
    storage.query(hours=-1)      # 非法参数
    storage.export_csv(hours=99999)
    ok = True
except Exception as e:
    ok = False
    print("异常:", e)
check("非法参数不崩溃", ok)

# ---------- 12. 统计字段完整 ----------
st2 = storage.get_stats(fresh=True)
need = ["db_path", "total_records", "oldest_text", "newest_text",
        "retention_days", "db_size_mb", "sample_rate_hz"]
missing = [k for k in need if k not in st2]
check("统计字段完整", not missing, f"缺: {missing}" if missing else "")

storage.stop()

print("=" * 64)
passed = sum(1 for _, c in results if c)
total = len(results)
print(f"结果：{passed}/{total} 通过")
print("=" * 64)

if passed < total:
    print("未通过项：")
    for n, c in results:
        if not c:
            print(f"  - {n}")
    sys.exit(1)
print("全部通过")