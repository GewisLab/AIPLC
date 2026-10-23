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

【⚠️ 前置条件：需要从站模拟器在 502 上跑着】
第一版假设「502 上已经有从站」；有一次模拟器被关掉后，
4 个档案全连不上 ⇒ connect 返回 ok=False ⇒ 断言全红。
**失败原因与被测代码无关，是环境前提不满足。**
⇒ 所以这里必须**先检查前提**：502 上有从站吗？
   没有就明确打印「需要先双击 scripts\1_start_slave.bat」并跳过，
   而不是让 6 个断言红着让人误以为代码坏了。

【为什么不用 starlette TestClient】
starlette 的 TestClient 需要 httpx2，本项目 venv 里没装（实测报
"requires the httpx2 package"）。而且 TestClient 走的是 ASGI in-process，
与真实 uvicorn 的行为略有差异（后台采集线程的时序也不同）。
⇒ 改为起真实 uvicorn 子进程 + urllib 发 HTTP。
"""
import json
import socket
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
PORT = 8123          # 后端端口（避开现场的 8000）
BASE = f"http://127.0.0.1:{PORT}"


def slave_online(port: int = 502) -> bool:
    """502 上有从站在监听吗？（只看端口，不发 Modbus 请求）"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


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

    # ---- 前提检查：502 上必须有从站，否则断言会假红 ----
    if not slave_online(502):
        print("\n  ⚠️ 跳过：502 端口没有从站在跑。")
        print("     请先双击 scripts\\1_start_slave.bat（Modbus 从站模拟器），再跑本测试。")
        print("     —— 否则 connect 会返回 ok=False，")
        print("        6 个断言会因「环境前提不满足」而红，与代码质量无关。")
        return 0

    # ---- 准备：记下当前档案，切完要能改回来 ----
    original_id = profile_store._current_id
    profiles = profile_store.list_all()
    print(f"\n  当前档案：{original_id}")
    print(f"  档案列表：{[p.id for p in profiles]}")

    # ⚠️ 必须挑一个**真的能连上**的档案当切档目标 ——
    #    档案里可能有离线设备（如 1502 的孪生产线，Sim IPT 没开时连不上），
    #    切到连不上的档案 ⇒ ok=False ⇒ 我的修复（if ok: 才切档）不执行
    #    ⇒ 断言全红，但那是环境问题不是代码问题。
    def connectable(p) -> bool:
        from backend.app.device.modbus_client import ModbusDeviceClient
        cli = ModbusDeviceClient(p)
        ok = cli.connect()
        # ⚠️ 用 disconnect() 而不是 close() ——
        #    ModbusDeviceClient 没有 close 方法（只有 disconnect）。
        if ok:
            cli.disconnect()
        return ok

    online = [p for p in profiles if p.id != original_id and connectable(p)]
    if not online:
        print("  ⚠️ 除当前档案外没有能连上的从站 —— 跳过")
        return 0

    target_p = online[0]
    print(f"  切到：{target_p.id}（{target_p.name}）—— 已实测可连")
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
