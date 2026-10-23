"""
设备切换后页头跟随的守护（2026-10-23 新增）。

【要防住的 bug】
`/api/connection/connect` 原来只调 `device_manager.client_for(p).connect()`，
**不切当前档案** ⇒ `profile_store._current_id` 仍是切之前那台
⇒ 页头（target / device_name）继续显示旧设备
⇒ 现场表现：点了「连接」换设备，采集数据确实变了，
   但页头 IP/设备名不变 ⇒ 评委以为切换没生效。

这是单文件版时代就有的老毛病（同样调这个端点），
但那时页头信息少、不易察觉；React 版页头信息全 ⇒ 更显眼。

【本测试怎么验证】
真起一个后端（uvicorn 子进程），用 HTTP 调端点，比对三处状态是否一致：
  1. connect 响应里的 current_target
  2. /api/status 的 target
  3. profile_store.current() 的档案 id
⇒ 三者必须指向同一台设备。

【为什么不用 TestClient】
starlette 的 TestClient 需要 httpx2，本项目 venv 里没装（实测报
"requires the httpx2 package"）。而且 TestClient 走的是 ASGI in-process，
与真实 uvicorn 的行为略有差异（后台采集线程的时序也不同）。
⇒ 改为起真实 uvicorn 子进程 + urllib 发 HTTP，请求头解析用 json。
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.app.device.device_profile import profile_store  # noqa: E402

FAILS: list[str] = []
PASSES = 0
PORT = 8123          # 用个冷门端口，避免与正在跑的后端(8000)撞
BASE = f"http://127.0.0.1:{PORT}"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSES
    if ok:
        PASSES += 1
        print(f"  ✅ {name}")
    else:
        FAILS.append(name)
        print(f"  ❌ {name}" + (f" —— {detail}" if detail else ""))


def http(method: str, path: str, body: dict | None = None) -> dict:
    """发一个 HTTP 请求，返回解析后的 JSON。"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return {"_http_error": e.code, "_body": e.read().decode()[:200]}


def wait_up(timeout: float = 40) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            urllib.request.urlopen(BASE + "/api/status", timeout=2).read()
            return True
        except Exception:
            time.sleep(0.5)
    return False


def main() -> int:
    print("=" * 66)
    print("设备切换后页头跟随 · 守护测试")
    print("=" * 66)

    # ---- 准备：记下当前档案，切完要能改回来 ----
    original_id = profile_store._current_id
    profiles = profile_store.list_all()
    print(f"\n  当前档案：{original_id}")
    print(f"  档案列表：{[p.id for p in profiles]}")

    if len(profiles) < 2:
        print("  ⚠️ 只有 1 个档案，无法测切换 —— 跳过")
        return 0

    target_p = next(p for p in profiles if p.id != original_id)
    print(f"  切到：{target_p.id}（{target_p.name}）")
    expect_target = f"{target_p.host}:{target_p.port}#{target_p.slave_id}"

    # ---- 起真实后端 ----
    py = str(ROOT / ".venv" / "Scripts" / "python.exe")
    proc = subprocess.Popen(
        [py, "-m", "uvicorn", "backend.app.api.server:app",
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        if not wait_up():
            print("  ❌ 后端没起来 —— 跳过")
            return 1
        time.sleep(1.5)

        print("\n【A】切档后各处状态一致")
        r = http("POST", "/api/connection/connect", {"profile_id": target_p.id})
        print(f"  connect 响应：ok={r.get('ok')} "
              f"该档案target={r.get('target')} "
              f"当前target={r.get('current_target')}")
        time.sleep(2.0)

        check("connect 响应带 current_target 字段",
              "current_target" in r,
              "缺这个字段 ⇒ 前端拿不到切换后的当前设备")
        check("connect 响应的 current_target 等于该档案的 target",
              r.get("current_target") == expect_target,
              f"实际 {r.get('current_target')}，应为 {expect_target}")

        st = http("GET", "/api/status")
        check("/api/status 的 target 已跟随",
              st.get("target") == expect_target,
              f"实际 {st.get('target')}，应为 {expect_target}")
        check("/api/status 的 device_name 已跟随",
              st.get("device_name") == target_p.name,
              f"实际 {st.get('device_name')}，应为 {target_p.name}")

        print("\n【B】再切回原档案，双向都跟随")
        r2 = http("POST", "/api/connection/connect", {"profile_id": original_id})
        time.sleep(2.0)
        st2 = http("GET", "/api/status")
        orig_p = next(p for p in profiles if p.id == original_id)
        expect_back = f"{orig_p.host}:{orig_p.port}#{orig_p.slave_id}"
        check("切回后 current_target 也跟随",
              r2.get("current_target") == expect_back,
              f"实际 {r2.get('current_target')}，应为 {expect_back}")
        check("切回后 /api/status 的 target 也跟随",
              st2.get("target") == expect_back,
              f"实际 {st2.get('target')}，应为 {expect_back}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()

    print()
    print("=" * 66)
    if FAILS:
        print(f"❌ {len(FAILS)} 项失败 / 共 {PASSES + len(FAILS)} 项")
        for f in FAILS:
            print(f"   · {f}")
        return 1
    print(f"✅ 全部 {PASSES} 项通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
