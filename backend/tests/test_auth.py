"""
接口鉴权测试 —— 验证非本机写操作被拒（Step53H4）

【为什么这个测试必须有】
鉴权代码「看起来对」不代表真的拦得住。
本项目有过三次「静默失效」的教训：
  - Step42 加速度差分基准不一致（20 算成 37.08）
  - Step47 _broadcast 的 RuntimeError 被静默吞掉（推送 0Hz 一天多）
  - Step50 验证脚本把巧合误判成跟随
所以鉴权必须用**真实请求**验证放行与拒绝两个方向。

【测试要点】
1. 非本机写操作 → 必须 401
2. 非本机读操作 → 必须放行（否则页面打不开）
3. 携带正确 token → 放行
4. 携带错误 token → 拒绝
5. 本机写操作 → 放行（答辩零摩擦）
6. X-Forwarded-For 伪造 → **必须仍然拒绝**（关键安全测试）

【2026-10-22 安全整改 · issue #9】
本测试原先断言「关键端点在 WRITE_PREFIXES 白名单内」。
白名单机制已废弃，改为**默认拒绝**（非 GET 一律要求 token，
仅 OPEN_WRITE_ENDPOINTS 显式开放）。
因此：
  - 原「【七】未保护路径确认」改为断言这些端点**已被默认覆盖**
  - 路由全覆盖检查移交给 test_auth_coverage.py
    （它枚举真实 app.routes，新增端点会自动纳入检查）

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_auth.py
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.api.auth import (   # noqa: E402
    AUTH_DISABLED,
    OPEN_WRITE_ENDPOINTS,
    _has_valid_token,
    _is_local_request,
    auth_middleware,
    describe_auth,
    get_session_token,
    needs_auth,
)

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


# ============================================================
# 假请求对象（避免起真实服务，测试判定逻辑本身）
# ============================================================
class FakeURL:
    def __init__(self, path: str):
        self.path = path


class FakeQueryParams(dict):
    pass


class CaseInsensitiveHeaders(dict):
    """
    仿真 Starlette 的 ``Headers``：键大小写不敏感。

    ⚠️ Step53 踩的坑：最初这里直接用普通 ``dict``，
    而 ``dict.get('x-auth-token')`` 取不到 ``{'X-Auth-Token': ...}``，
    导致 4 项「带正确 token 仍被拒」的**假失败**。

    **生产代码是对的**（Starlette 真实 Headers 不区分大小写），
    是测试替身没仿真到位 —— 这类「测试替身不保真」
    会让人误以为代码有bug，白白改半天。
    """

    def __init__(self, data: dict = None):
        super().__init__()
        for k, v in (data or {}).items():
            self[k.lower()] = v

    def get(self, key, default=None):
        return super().get(key.lower(), default)

    def __getitem__(self, key):
        return super().__getitem__(key.lower())


class FakeRequest:
    """模拟 Starlette Request 的必要属性。"""

    def __init__(self, path: str, method: str = "POST",
                 host: str = "127.0.0.1", headers: dict = None,
                 query: dict = None, cookies: dict = None):
        self.url = FakeURL(path)
        self.method = method
        self.client = type("C", (), {"host": host})()
        self.headers = CaseInsensitiveHeaders(headers)
        self.query_params = FakeQueryParams(query or {})
        self.cookies = cookies or {}


def main() -> int:
    token = get_session_token()

    print("=" * 70)
    print("  接口鉴权测试（Step53 H4）")
    print("=" * 70)
    print()
    print(f"  鉴权启用状态 : {'已关闭（AUTH_DISABLED）' if AUTH_DISABLED else '已启用'}")
    print(f"  token 长度   : {len(token)}")
    print(f"  显式开放端点 : {len(OPEN_WRITE_ENDPOINTS)} 个")
    print()

    if AUTH_DISABLED:
        print("  ⚠️ 当前鉴权被环境变量关闭，以下测试结果无意义。")
        print("     请先取消 AUTH_DISABLED 再跑。")
        return 1

    # --------------------------------------------------------
    print("【一】非本机写操作必须被拒")
    print("-" * 70)
    for path in ("/api/command", "/api/connection/connect",
                 "/api/connection/disconnect", "/api/alarms/reset",
                 "/api/diagnostics/simulate", "/api/connection/twin"):
        req = FakeRequest(path, method="POST", host="192.168.1.100")
        check(f"非本机 POST {path} 被拦截", needs_auth(req))

    print()
    print("【二】非本机读操作必须放行（否则页面打不开）")
    print("-" * 70)
    for path in ("/", "/api/connection/status", "/api/ai-status",
                 "/api/alarms/history", "/api/connection/profiles"):
        req = FakeRequest(path, method="GET", host="192.168.1.100")
        check(f"非本机 GET {path} 放行", not needs_auth(req))

    print()
    print("【三】token 校验")
    print("-" * 70)
    # ⚠️ 需要区分两个概念（Step53 测试自身踩的坑）：
    #   needs_auth()      只回答「这个请求要不要鉴权」
    #   _has_valid_token() 才回答「token 对不对」
    # 之前用 needs_auth() 测 token 有效性，等于问错了函数。
    check("Header 带正确 token 有效",
          _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100",
              headers={"X-Auth-Token": token})))

    check("Header 带错误 token 无效",
          not _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100",
              headers={"X-Auth-Token": "wrong-token"})))

    check("无 token 无效",
          not _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100")))

    check("Authorization: Bearer 形式有效",
          _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100",
              headers={"Authorization": f"Bearer {token}"})))

    check("Authorization: bearer 小写也有效",
          _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100",
              headers={"Authorization": f"bearer {token}"})))

    check("查询参数形式有效",
          _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100",
              query={"token": token})))

    check("Cookie 形式有效",
          _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100",
              cookies={"auth_token": token})))

    check("token 前缀相同但不全等→ 无效",
          not _has_valid_token(FakeRequest(
              "/api/command", "POST", "192.168.1.100",
              headers={"X-Auth-Token": token[:-1]})))

    # 组合判定：需要鉴权 且 token 有效 → 中间件放行
    req_ok = FakeRequest("/api/command", "POST", "192.168.1.100",
                         headers={"X-Auth-Token": token})
    req_bad = FakeRequest("/api/command", "POST", "192.168.1.100",
                          headers={"X-Auth-Token": "bad"})
    check("组合判定：有鉴权需求+正确token → 最终放行",
          needs_auth(req_ok) and _has_valid_token(req_ok))
    check("组合判定：有鉴权需求+错误token → 最终拒绝",
          needs_auth(req_bad) and not _has_valid_token(req_bad))

    print()
    print("【四】本机写操作放行（答辩零摩擦）")
    print("-" * 70)
    req = FakeRequest("/api/command", method="POST", host="127.0.0.1")
    check("本机 127.0.0.1 写操作放行", not needs_auth(req))

    req = FakeRequest("/api/command", method="POST", host="::1")
    check("本机 IPv6 ::1 写操作放行", not needs_auth(req))

    print()
    print("【五】🔴 伪造 X-Forwarded-For 必须无效（关键安全测试）")
    print("-" * 70)
    # 攻击者伪造 X-Forwarded-For: 127.0.0.1 想骗过本机判定
    req = FakeRequest("/api/command", method="POST", host="192.168.1.100",
                      headers={"X-Forwarded-For": "127.0.0.1",
                               "X-Real-IP": "127.0.0.1"})
    check("伪造 X-Forwarded-For 仍被拦截",
          needs_auth(req),
          "（必须用 TCP 层 client.host，不能信客户端自填的头）")

    req = FakeRequest("/api/command", method="POST", host="10.0.0.5",
                      headers={"X-Forwarded-For": "127.0.0.1"})
    check("内网 IP + 伪造头 仍被拦截", needs_auth(req))

    print()
    print("【六】本机判定函数直接验证")
    print("-" * 70)
    for h, expect in [("127.0.0.1", True), ("::1", True),
                      ("localhost", True), ("testclient", True),
                      ("192.168.1.100", False), ("10.0.0.5", False),
                      ("172.16.0.1", False)]:
        req = FakeRequest("/api/command", host=h)
        got = _is_local_request(req)
        check(f"本机判定 {h:<15} = {expect}", got == expect)

    print()
    print("【七】关键控制端点必须已被鉴权覆盖")
    print("-" * 70)
    # 【2026-10-22 改动】原来是断言「在 WRITE_PREFIXES 白名单内」，
    # 现在白名单已废弃 → 改为断言「非本机无 token 时会被要求鉴权」。
    # 这才是真正要保证的性质，与实现机制解耦。
    for path in ("/api/command", "/api/connection/connect",
                 "/api/connection/disconnect", "/api/alarms/reset",
                 "/api/connection/profiles",
                 "/api/connection/profiles/somepid/switch",
                 "/api/connection/peripheral", "/api/devices/coordinated"):
        req = FakeRequest(path, method="POST", host="192.168.1.100")
        check(f"{path} 非本机写入需鉴权", needs_auth(req))

    print()
    print("【八】状态描述不含 token 本身")
    print("-" * 70)
    desc = describe_auth()
    check("describe_auth 不含 token 字段",
          "token" not in desc or desc.get("token") is None)
    check("状态里标明策略", "本机绑定" in desc.get("strategy", ""))
    check("状态里标明答辩兜底开关",
          "AUTH_DISABLED" in desc.get("disable_switch", ""))
    check("状态里标明 WebSocket 已鉴权",
          desc.get("websocket_auth") is True)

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