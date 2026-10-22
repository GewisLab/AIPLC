"""
端到端鉴权验证 —— 用真实 HTTP 请求验证 issue #9 的验收标准。

【为什么必须做端到端验证】
单元测试用的是 FakeRequest，能验证**判定逻辑**，
但验证不了「中间件真的挂在 app 上」「Starlette 真的返回 401」。
这个项目有过「代码看着对、实际没生效」的教训，
所以验收标准必须用真实请求跑一遍。

【验证项（对齐 issue #9 验收标准）】
1. 非本机来源、无 token 调用任意非 GET 端点 → 401
2. 非本机无 token 的 WebSocket 握手 → 被拒
3. 非本机 + 正确 token → 放行
4. 本机 → 放行（答辩零摩擦）
5. 非本机 GET → 放行（只读）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.api.auth import get_session_token  # noqa: E402
from backend.app.api.server import app  # noqa: E402

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


def main() -> int:
    token = get_session_token()
    print("=" * 70)
    print("  鉴权端到端验证（issue #9 验收标准）")
    print("=" * 70)
    print()

    client = TestClient(app)

    # --------------------------------------------------------
    print("【一】非本机 + 无 token 调用写端点 → 必须 401")
    print("-" * 70)
    # TestClient 默认 client host 是 "testclient"（在 _LOCAL_HOSTS 里），
    # 所以要显式构造非本机 client 才能测到 401 路径。
    from starlette.testclient import TestClient as TC
    non_local = TC(app, client=("192.168.1.100", 51000))

    write_cases = [
        ("POST", "/api/command", {"action": "robot_on", "value": True}),
        ("POST", "/api/connection/connect", {}),
        ("POST", "/api/connection/disconnect", {}),
        ("POST", "/api/connection/profiles", {"name": "x", "host": "1.2.3.4"}),
        ("DELETE", "/api/connection/profiles/abc", None),
        ("POST", "/api/connection/profiles/abc/switch", None),
        ("POST", "/api/connection/twin", {}),
        ("POST", "/api/connection/peripheral", {}),
        ("POST", "/api/devices/coordinated", {}),
        ("POST", "/api/alarms/reset", {}),
        ("POST", "/api/kinematics/scene-ranges", {}),
        ("POST", "/api/speak", {"text": "启动机器人"}),
    ]
    for method, path, body in write_cases:
        r = non_local.request(method, path, json=body)
        check(f"{method:<7}{path:<42}→ 401", r.status_code == 401,
              f"实际 {r.status_code}")

    # --------------------------------------------------------
    print()
    print("【二】非本机 + 正确 token → 放行（不再 401）")
    print("-" * 70)
    r = non_local.post("/api/command", json={"action": "robot_on"},
                       headers={"X-Auth-Token": token})
    check("带正确 token 的写请求不再 401", r.status_code != 401,
          f"实际 {r.status_code}")

    r = non_local.post("/api/command", json={"action": "robot_on"},
                       headers={"X-Auth-Token": "wrong-token"})
    check("带错误 token 的写请求仍 401", r.status_code == 401,
          f"实际 {r.status_code}")

    # --------------------------------------------------------
    print()
    print("【三】非本机 + 无 token 的 WebSocket 握手 → 必须被拒")
    print("-" * 70)
    try:
        with non_local.websocket_connect("/ws") as ws:
            check("无 token 的 WS 握手被拒", False, "竟然连上了")
    except Exception as e:
        check("无 token 的 WS 握手被拒", True,
              f"（{type(e).__name__}）")

    try:
        with non_local.websocket_connect(f"/ws?token=wrong") as ws:
            check("错误 token 的 WS 握手被拒", False, "竟然连上了")
    except Exception as e:
        check("错误 token 的 WS 握手被拒", True,
              f"（{type(e).__name__}）")

    try:
        with non_local.websocket_connect(f"/ws?token={token}") as ws:
            check("正确 token 的 WS 握手放行", True)
    except Exception as e:
        check("正确 token 的 WS 握手放行", False,
              f"异常 {type(e).__name__}: {e}")

    # --------------------------------------------------------
    print()
    print("【四】本机访问 → 放行（答辩零摩擦）")
    print("-" * 70)
    r = client.post("/api/command", json={"action": "robot_on"})
    check("本机写操作不返回 401", r.status_code != 401,
          f"实际 {r.status_code}")

    r = client.get("/api/status")
    check("本机读操作 200", r.status_code == 200,
          f"实际 {r.status_code}")

    # --------------------------------------------------------
    print()
    print("【五】非本机只读 → 放行")
    print("-" * 70)
    r = non_local.get("/api/status")
    check("非本机 GET 放行", r.status_code == 200,
          f"实际 {r.status_code}")

    # --------------------------------------------------------
    print()
    print("【六】首页 token 注入：非本机不得拿到 token")
    print("-" * 70)
    r = non_local.get("/")
    body = r.text
    check("非本机首页不包含 token 明文", token not in body)
    check("非本机首页标记为只读模式",
          "__AUTH_REQUIRED__=true" in body)
    check("非本机首页不注入 token 变量",
          f"__AUTH_TOKEN__='{token}'" not in body
          and f'__AUTH_TOKEN__="{token}"' not in body)

    r = client.get("/")
    body = r.text
    check("本机首页注入 token（演示零摩擦）", token in body)
    check("本机首页标记为非只读",
          "__AUTH_REQUIRED__=false" in body)

    # --------------------------------------------------------
    print()
    print("【七】显式开放的只算端点：非本机无 token 也应放行")
    print("-" * 70)
    r = non_local.post("/api/agent/parse", json={"text": "移动到 A 点"})
    check("POST /api/agent/parse 非本机放行", r.status_code != 401,
          f"实际 {r.status_code}")

    r = non_local.post("/api/consistency/verify", json={})
    check("POST /api/consistency/verify 非本机放行", r.status_code != 401,
          f"实际 {r.status_code}")

    # --------------------------------------------------------
    print()
    print("=" * 70)
    passed = sum(1 for _, c in results if c)
    total = len(results)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 70)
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
