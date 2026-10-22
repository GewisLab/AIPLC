"""
鉴权覆盖回归测试 —— issue #9（High · 越权控制真机）

【为什么必须有这个测试】
issue #9 报的根本问题不是「漏了某几个端点」，而是**鉴权模型本身默认放行**：
旧实现是「路径在白名单里才要 token」，不在白名单的直接放行。
后果是**任何新增的写端点，只要没人记得同步白名单，就天然裸奔**。

真实踩坑已经发生过两轮：
  - Step53 首版：写端点全部零鉴权
  - 2026-10-19：补齐了一轮白名单（Q7）
  - 2026-10-22：上游新增 POST /api/agent/verify-execution，
    没人记得同步白名单 → 再次裸奔 → 被 issue #9 抓到

所以**光靠「补端点」永远补不完**。必须有一个测试，
在新增端点时**立刻报错**，而不是等到安全审计才发现。

【本测试的断言】
1. **默认拒绝**：枚举 app 的**真实路由表**，断言每个非 GET 路由
   都会被 needs_auth 判为「需要鉴权」（或已在显式开放清单中）。
   —— 这条是防回归的核心。
2. WebSocket 握手鉴权：非本机无 token 必须被拒，有 token 必须放行。
3. token 熵：长度 ≥ 32 字节等效。
4. token 不出现在日志/状态描述中。
5. 首页 token 注入：非本机不注入，本机注入。

【为什么用真实 app 路由表而不是手写端点清单】
手写清单会随代码演进而腐化 —— 这正是原 bug 的成因。
直接枚举 app.routes，新增端点自动纳入检查。

运行：
    .venv\\Scripts\\python.exe backend\\tests\\test_auth_coverage.py
"""

import os
import re
import sys
from typing import List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from backend.app.api.auth import (  # noqa: E402
    AUTH_DISABLED,
    OPEN_WRITE_ENDPOINTS,
    _has_valid_token,
    _has_valid_token_ws,
    _is_local_request,
    auth_middleware,
    describe_auth,
    get_session_token,
    needs_auth,
    needs_auth_ws,
)
from backend.app.api.server import app  # noqa: E402

PASS = "\033[92m PASS \033[0m"
FAIL = "\033[91m FAIL \033[0m"
results: List[Tuple[str, bool]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((name, cond))
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  {extra}" if extra else ""))


# ============================================================
# 假请求对象
# ============================================================
class FakeURL:
    def __init__(self, path: str):
        self.path = path


class FakeQueryParams(dict):
    pass


class CaseInsensitiveHeaders(dict):
    """仿真 Starlette Headers：键大小写不敏感。"""

    def __init__(self, data: dict = None):
        super().__init__()
        for k, v in (data or {}).items():
            self[k.lower()] = v

    def get(self, key, default=None):
        return super().get(key.lower(), default)

    def __getitem__(self, key):
        return super().__getitem__(key.lower())


class FakeRequest:
    def __init__(self, path: str, method: str = "POST",
                 host: str = "127.0.0.1", headers: dict = None,
                 query: dict = None, cookies: dict = None):
        self.url = FakeURL(path)
        self.method = method
        self.client = type("C", (), {"host": host})()
        self.headers = CaseInsensitiveHeaders(headers)
        self.query_params = FakeQueryParams(query or {})
        self.cookies = cookies or {}


class FakeWebSocket:
    """模拟 Starlette WebSocket 的必要属性。"""

    def __init__(self, host: str = "127.0.0.1", query: dict = None):
        self.client = type("C", (), {"host": host})()
        self.query_params = FakeQueryParams(query or {})


# ============================================================
# 路由枚举：从**真实 app** 里取出所有路由
# ============================================================
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def enumerate_routes() -> List[Tuple[str, str]]:
    """
    枚举 app 的全部路由，返回 [(method, path)]。

    只关心业务 API（/api/ 开头）和 WebSocket，
    静态资源挂载（/static）不参与 —— 那是只读的。

    ⚠️ 为什么要从 app.routes 取，而不是解析源码：
    源码正则会漏掉 router 挂载进来的路由，
    而 app.routes 是**运行时真实生效**的路由表。
    """
    out: List[Tuple[str, str]] = []
    for r in app.routes:
        path = getattr(r, "path", None)
        if not path:
            continue
        if not (path.startswith("/api/") or path == "/ws"):
            continue
        methods = getattr(r, "methods", None)
        if methods:
            for m in methods:
                if m.upper() not in SAFE_METHODS:
                    out.append((m.upper(), path))
        elif type(r).__name__ == "APIWebSocketRoute":
            # WebSocket 路由：FastAPI 把它建成 APIWebSocketRoute，
            # 它**没有** methods 属性，也不叫 websocket_endpoint。
            # ⚠️ 一开始这里用 getattr(r, "websocket_endpoint", None) 去找，
            # 结果永远取不到 → 测试误报「不存在 WebSocket 路由」。
            # 教训：判定类型要看实际类名，别凭印象写属性名。
            out.append(("WEBSOCKET", path))
    return out


def normalize_path(path: str) -> str:
    """
    把含路径参数的路由归一化成匹配用的形态。

    /api/connection/profiles/{pid}/switch
      → /api/connection/profiles/*/switch

    路径参数段（花括号）统一替换成 *，
    这样「模板路由」与「实际请求路径」能对上。
    """
    return re.sub(r"\{[^}]+\}", "*", path)


def actual_path_for(template: str) -> str:
    """
    给模板路由造一个「实际请求路径」样例。
    带路径参数的用固定值填充，便于构造 FakeRequest。
    """
    return re.sub(r"\{[^}]+\}", "sample", template)


def main() -> int:
    token = get_session_token()

    print("=" * 70)
    print("  鉴权覆盖回归测试（issue #9 · High）")
    print("=" * 70)
    print()
    print(f"  鉴权启用状态 : {'已关闭（AUTH_DISABLED）' if AUTH_DISABLED else '已启用'}")
    print(f"  token 长度   : {len(token)}")
    print(f"  显式开放清单 : {len(OPEN_WRITE_ENDPOINTS)} 个")
    print()

    if AUTH_DISABLED:
        print("  ⚠️ 当前鉴权被环境变量关闭，以下测试结果无意义。")
        print("     请先取消 AUTH_DISABLED 再跑。")
        return 1

    routes = enumerate_routes()
    write_routes = [(m, p) for m, p in routes if m != "WEBSOCKET"]
    ws_routes = [(m, p) for m, p in routes if m == "WEBSOCKET"]

    # --------------------------------------------------------
    print("【一】🔴 核心回归：所有非 GET 路由都必须在鉴权覆盖内")
    print("-" * 70)
    print(f"  枚举到 {len(write_routes)} 个非 GET 路由")
    print()

    uncovered: List[Tuple[str, str]] = []
    for method, path in sorted(write_routes, key=lambda x: x[1]):
        # 用「实际请求路径」构造（路径参数已填充）
        actual = actual_path_for(path)
        req = FakeRequest(actual, method=method, host="192.168.1.100")
        is_open = actual in OPEN_WRITE_ENDPOINTS
        needs = needs_auth(req)

        if is_open:
            # 显式开放是刻意取舍，只要确实被识别为开放即可
            check(f"{method:<7}{path:<44}显式开放", not needs)
        else:
            ok = needs
            if not ok:
                uncovered.append((method, path))
            check(f"{method:<7}{path:<44}默认拒绝", ok)

    print()
    if uncovered:
        print(f"  🔴 仍有 {len(uncovered)} 个非 GET 路由未被鉴权覆盖：")
        for m, p in uncovered:
            print(f"     {m} {p}")
        print("     → 这些端点非本机无 token 即可调用，必须处理。")
    else:
        print(f"  ✅ 全部 {len(write_routes)} 个非 GET 路由均已覆盖"
              "（默认拒绝或显式开放）")

    # --------------------------------------------------------
    print()
    print("【二】默认拒绝模型自检（不依赖具体端点）")
    print("-" * 70)
    # 一个从来不存在过的路径，也必须要求鉴权
    # —— 这正是旧模型的漏洞：不在白名单 = 放行
    req = FakeRequest("/api/totally-new-endpoint-that-does-not-exist",
                      method="POST", host="192.168.1.100")
    check("未知新端点默认被要求鉴权（旧模型此处会漏）", needs_auth(req))

    req = FakeRequest("/api/another/unknown/write", method="DELETE",
                      host="192.168.1.100")
    check("未知 DELETE 端点默认被要求鉴权", needs_auth(req))

    # 显式开放的必须真的开放
    for p in OPEN_WRITE_ENDPOINTS:
        req = FakeRequest(p, method="POST", host="192.168.1.100")
        check(f"显式开放 {p}", not needs_auth(req))

    # --------------------------------------------------------
    print()
    print("【三】WebSocket 握手鉴权")
    print("-" * 70)
    check("存在 WebSocket 路由", len(ws_routes) > 0,
          f"（{len(ws_routes)} 个）")

    ws = FakeWebSocket(host="192.168.1.100", query={"token": token})
    check("非本机 + 正确 token → 需要鉴权（交由端点校验）",
          needs_auth_ws(ws))
    check("非本机 + 正确 token → token 校验通过", _has_valid_token_ws(ws))

    ws_bad = FakeWebSocket(host="192.168.1.100", query={"token": "wrong"})
    check("非本机 + 错误 token → token 校验不通过",
          not _has_valid_token_ws(ws_bad))

    ws_none = FakeWebSocket(host="192.168.1.100")
    check("非本机 + 无 token → token 校验不通过",
          not _has_valid_token_ws(ws_none))

    ws_local = FakeWebSocket(host="127.0.0.1")
    check("本机 WS 握手放行（答辩零摩擦）", not needs_auth_ws(ws_local))

    # --------------------------------------------------------
    print()
    print("【四】token 强度与泄露面")
    print("-" * 70)
    check("token 长度 ≥ 32 字符（token_urlsafe(32) ≈ 43）",
          len(token) >= 32, f"实际 {len(token)}")

    desc = describe_auth()
    check("describe_auth 不含 token 明文字段",
          not any(v == token for v in desc.values()))
    check("describe_auth 声明了 websocket_auth",
          desc.get("websocket_auth") is True)
    check("describe_auth 声明了默认拒绝模型",
          "默认拒绝" in desc.get("model", ""))

    # 源码级检查：server.py 不得明文打印 token
    srv = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "app", "api", "server.py"),
        encoding="utf-8").read()
    # ⚠️ 必须**剔除注释行**再扫描。
    # 第一版直接扫全文，把「原来这里直接 logger.info(...token...)」这句
    # 【历史说明注释】当成了真实代码 → 误报。
    # 教训：源码字符串检查要区分「注释」与「可执行代码」，
    # 否则测试本身就成了假阳性来源。
    code_lines = []
    for i, line in enumerate(srv.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        code_lines.append((i, line))
    bad_lines = []
    for i, line in code_lines:
        if "get_session_token()" in line and "logger" in line:
            bad_lines.append(f"L{i}: {line.strip()}")
        if re.search(r'logger\.\w+\([^)]*token\s*=\s*%s', line):
            bad_lines.append(f"L{i}: {line.strip()}")
    check("server.py 不再把 token 明文交给 logger", not bad_lines,
          ("；".join(bad_lines)) if bad_lines else "")

    # --------------------------------------------------------
    print()
    print("【五】本机判定与 token 校验（基础能力不回归）")
    print("-" * 70)
    for h, expect in [("127.0.0.1", True), ("::1", True),
                      ("localhost", True), ("testclient", True),
                      ("192.168.1.100", False), ("10.0.0.5", False)]:
        req = FakeRequest("/api/command", host=h)
        check(f"本机判定 {h:<15} = {expect}",
              _is_local_request(req) == expect)

    req = FakeRequest("/api/command", "POST", "192.168.1.100",
                      headers={"X-Auth-Token": token})
    check("Header 携带正确 token 有效", _has_valid_token(req))
    req = FakeRequest("/api/command", "POST", "192.168.1.100",
                      headers={"X-Auth-Token": "bad"})
    check("Header 携带错误 token 无效", not _has_valid_token(req))

    req = FakeRequest("/api/command", "POST", "192.168.1.100",
                      headers={"X-Forwarded-For": "127.0.0.1",
                               "X-Real-IP": "127.0.0.1"})
    check("伪造 X-Forwarded-For 仍被拦截", needs_auth(req),
          "（必须用 TCP 层 client.host）")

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
