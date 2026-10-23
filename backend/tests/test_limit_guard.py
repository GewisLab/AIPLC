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
  - limit=10**9    → range(limit) 让抽稀结果列表膨胀到十亿元素

对答辩现场来说，这意味着「URL 里手滑改个数字，监控页整页白屏」。

【修复】
入口统一 `limit = _normalize_limit(limit)`，夹到 [1, 50000]；
非数字（None / "abc"）退化为 1 而不是抛异常。

运行：
    cd <项目根目录>
    .venv\\Scripts\\python.exe -m backend.tests.test_limit_guard
"""

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

import backend.app.services.storage as storage_mod  # noqa: E402
from backend.app.services.storage import (  # noqa: E402
    StorageService, _normalize_limit, QUERY_LIMIT_MIN, QUERY_LIMIT_MAX)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def build(tmpdir: str) -> StorageService:
    """
    造 50 条样本，保证 total > 任何被测 limit，抽稀分支必被走到。

    ⚠️ 这里**不碰 os.environ["AIPLC_DATA_DIR"]**，而是直接改写
    storage 模块的 DB_DIR / DB_PATH。
    原因：storage.py 的 DB_PATH 在 import 时就绑定了（storage.py:59），
    改环境变量只在「storage 尚未被导入」时才生效；若本模块被 import
    到一个已经加载了 storage 的进程里，改环境变量是**无效的**，
    50 条伪造样本就会写进真实的 data/samples.db。
    直接改模块属性则无论何时都生效，且可以在 finally 里精确还原。
    """
    storage_mod.DB_DIR = tmpdir
    storage_mod.DB_PATH = os.path.join(tmpdir, "samples.db")

    svc = StorageService()
    # StorageService 是单例，若此前已初始化则 __init__ 直接返回，
    # 不会建表 —— 这里显式补一次（CREATE TABLE IF NOT EXISTS，幂等）。
    svc._ensure_db()

    conn = svc._connect()
    try:
        now = time.time()
        conn.executemany(
            "INSERT INTO samples (ts, temp, volt, curr, alarm_worst, load_rate) "
            "VALUES (?,?,?,?,?,?)",
            [(now - 50 + i, 40 + i * 0.1, 220.0, 1.0, "NORMAL", 0.1)
             for i in range(50)],
        )
        conn.commit()
    finally:
        conn.close()
    return svc


def main() -> int:
    print("=" * 64)
    print("查询 limit 边界守护测试")
    print("=" * 64)

    tmpdir = tempfile.mkdtemp(prefix="aiplc_limit_guard_")
    # 备份模块级路径，结束时精确还原
    old_dir, old_path = storage_mod.DB_DIR, storage_mod.DB_PATH
    try:
        svc = build(tmpdir)
        print(f"样本条数：50（库位于临时目录 {tmpdir}）\n")

        # ---------- 1. _normalize_limit 本身 ----------
        print("--- 1. _normalize_limit 夹取行为 ---")
        check("limit=0     → 1", _normalize_limit(0) == QUERY_LIMIT_MIN,
              f"实得 {_normalize_limit(0)}")
        check("limit=-5    → 1", _normalize_limit(-5) == QUERY_LIMIT_MIN,
              f"实得 {_normalize_limit(-5)}")
        check("limit=10    → 10", _normalize_limit(10) == 10)
        check("limit=10**9 → 50000（防抽稀结果列表膨胀）",
              _normalize_limit(10**9) == QUERY_LIMIT_MAX,
              f"实得 {_normalize_limit(10**9)}")
        check("limit=None  → 1（不抛异常）",
              _normalize_limit(None) == QUERY_LIMIT_MIN)
        check("limit='abc' → 1（不抛异常）",
              _normalize_limit("abc") == QUERY_LIMIT_MIN)
        check("limit='50'  → 50（字符串数字可用）",
              _normalize_limit("50") == 50)

        # 浮点特殊值：int() 能通过但会抛 OverflowError，必须一并兜住
        for weird in (float("inf"), float("-inf"), float("nan")):
            try:
                got = _normalize_limit(weird)
                ok = (isinstance(got, int)
                      and QUERY_LIMIT_MIN <= got <= QUERY_LIMIT_MAX)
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
                r = svc.query_range(start_ts=now - 100, end_ts=now + 100,
                                    limit=lim)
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
    finally:
        # 还原模块级路径 + 清理临时目录（含 WAL/SHM 文件）
        storage_mod.DB_DIR, storage_mod.DB_PATH = old_dir, old_path
        shutil.rmtree(tmpdir, ignore_errors=True)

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
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())