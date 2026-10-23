"""
查询 limit 边界守护测试

【守护的缺陷】
`StorageService.query()` / `query_range()` 里有这段抽稀逻辑：

    if total > limit:
        step = total / limit
        sampled = [rows[int(i * step)] for i in range(limit)]

`limit` 直接来自 HTTP 查询参数（`/api/history?limit=`、`/api/trend?limit=`），
FastAPI 只保证它是 int，**不保证它是正数**，于是：

  - limit=0        → ZeroDivisionError → 接口 HTTP 500
  - limit=-5       → range(-5) 为空   → 200 但静默返回空点阵
  - limit=10**9    → 把整库读进内存（7 天约 60 万点）

对答辩现场来说，这意味着「URL 里手滑改个数字，监控页整页白屏」。

【修复】
入口统一 `limit = _normalize_limit(limit)`，夹到 [1, 50000]；
非数字（None / "abc"）退化为 1 而不是抛异常。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe -m backend.tests.test_limit_guard
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

# DB_PATH 在模块导入时按 AIPLC_DATA_DIR 求值，必须先设环境变量再 import
_TMP = tempfile.mkdtemp(prefix="aiplc_limit_guard_")
os.environ["AIPLC_DATA_DIR"] = _TMP

from backend.app.services.storage import (  # noqa: E402
    StorageService, _normalize_limit, QUERY_LIMIT_MIN, QUERY_LIMIT_MAX)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def build() -> StorageService:
    """造 50 条样本，保证 total > 任何被测 limit，抽稀分支必被走到。"""
    svc = StorageService()
    conn = svc._connect()
    now = time.time()
    conn.executemany(
        "INSERT INTO samples (ts, temp, volt, curr, alarm_worst, load_rate) "
        "VALUES (?,?,?,?,?,?)",
        [(now - 50 + i, 40 + i * 0.1, 220.0, 1.0, "NORMAL", 0.1)
         for i in range(50)],
    )
    conn.commit()
    conn.close()
    return svc


print("=" * 64)
print("查询 limit 边界守护测试")
print("=" * 64)

svc = build()
print(f"样本条数：50（库位于临时目录 {_TMP}）\n")

# ---------- 1. _normalize_limit 本身 ----------
print("--- 1. _normalize_limit 夹取行为 ---")
check("limit=0     → 1", _normalize_limit(0) == QUERY_LIMIT_MIN,
      f"实得 {_normalize_limit(0)}")
check("limit=-5    → 1", _normalize_limit(-5) == QUERY_LIMIT_MIN,
      f"实得 {_normalize_limit(-5)}")
check("limit=10    → 10", _normalize_limit(10) == 10)
check("limit=10**9 → 50000（防整库读入内存）",
      _normalize_limit(10**9) == QUERY_LIMIT_MAX,
      f"实得 {_normalize_limit(10**9)}")
check("limit=None  → 1（不抛异常）", _normalize_limit(None) == QUERY_LIMIT_MIN)
check("limit='abc' → 1（不抛异常）", _normalize_limit("abc") == QUERY_LIMIT_MIN)
check("limit='50'  → 50（字符串数字可用）", _normalize_limit("50") == 50)

# 浮点特殊值：int() 能通过但会抛 OverflowError，必须一并兜住
for weird in (float("inf"), float("-inf"), float("nan")):
    try:
        got = _normalize_limit(weird)
        ok = isinstance(got, int) and QUERY_LIMIT_MIN <= got <= QUERY_LIMIT_MAX
        extra = f"实得 {got}"
    except Exception as e:
        ok, extra = False, f"抛 {type(e).__name__}"
    check(f"limit={weird!r} → 安全退化", ok, extra)

# ---------- 2. query() 在边界下不崩 ----------
print("\n--- 2. query() 边界不抛异常 ---")
for lim in (0, -5, None, "abc", 10**9):
    try:
        r = svc.query(hours=24, limit=lim)
        got = len(r.get("points", []))
        # limit<=0 时归一化为 1，应恰好返回 1 个点（而非 0 个空点阵）
        if lim in (0, -5, None, "abc"):
            ok = got == 1
            extra = f"返回 {got} 个点（期望 1）"
        else:
            ok = got > 0
            extra = f"返回 {got} 个点"
        check(f"query(limit={lim!r}) 不崩且有数据", ok, extra)
    except Exception as e:
        check(f"query(limit={lim!r}) 不崩且有数据", False,
              f"抛 {type(e).__name__}: {e}")

# ---------- 3. query_range() 同样守护 ----------
print("\n--- 3. query_range() 边界不抛异常 ---")
now = time.time()
for lim in (0, -5, None, "abc"):
    try:
        r = svc.query_range(start_ts=now - 100, end_ts=now + 100, limit=lim)
        got = r.get("returned", len(r.get("points", [])))
        check(f"query_range(limit={lim!r}) 返回 1 点", got == 1,
              f"实得 {got}")
    except Exception as e:
        check(f"query_range(limit={lim!r}) 返回 1 点", False,
              f"抛 {type(e).__name__}: {e}")

# ---------- 4. 正常 limit 不受影响（无回归）----------
print("\n--- 4. 正常 limit 行为不变（无回归）---")
r10 = svc.query(hours=24, limit=10)
check("limit=10 返回恰好 10 点", len(r10["points"]) == 10,
      f"实得 {len(r10['points'])}")
check("limit 大于样本数时返回全部 50 点",
      len(svc.query(hours=24, limit=1000)["points"]) == 50)
check("count 字段反映真实总数而非夹取后的点数",
      r10["count"] == 50, f"count={r10['count']}")

# ---------- 5. 抽稀后必须保留最新点 ----------
print("\n--- 5. 抽稀语义未被破坏 ---")
pts = svc.query(hours=24, limit=10)["points"]
allpts = svc.query(hours=24, limit=1000)["points"]
check("抽稀结果的最后一点 == 全量数据的最后一点（最新点）",
      pts[-1]["ts"] == allpts[-1]["ts"],
      f"抽稀末点 ts={pts[-1]['ts']} vs 全量末点 ts={allpts[-1]['ts']}")
check("抽稀结果按时间升序", all(pts[i]["ts"] <= pts[i + 1]["ts"]
                            for i in range(len(pts) - 1)))

print("\n" + "=" * 64)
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