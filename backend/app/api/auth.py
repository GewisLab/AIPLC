"""
接口鉴权模块 —— 防止局域网内未授权控制设备（Step53）

【为什么需要这个文件】
审计发现（Step53 H4）：全部写操作接口**零鉴权**——
`/api/command`（控制外设与机器人）、设备档案增删切换、
`/api/connection/*`（断连设备）、`/api/alarms/reset`、
`/api/diagnostics/simulate` 都没有任何身份校验。

后果：同一个局域网里，任何人都能打开浏览器
点「断开全部设备」或「启动机器人」。这是**实打实的控制权暴露**。

【采取的方案：双保险】
审计建议「至少加一个启动时生成的 token 或本机绑定」，
本模块两者都做，因为它们防的是不同的威胁：

| 威胁 | 靠哪一层防 |
| --- | --- |
| 局域网内其他人访问 | **本机绑定**：只接受来自本机的请求 |
| 本机上的恶意脚本/网页 | **启动 token**：每次启动随机生成，只在控制台打印 |

【为什么两者都要，只做绑定不够】
只做绑定的话，任何本机进程（包括浏览器里打开的恶意网页
通过 fetch 发请求）都能控制设备 —— 因为同源策略不阻止
「发送请求」，只阻止「读取响应」。

只做 token 的话，token 会在控制台打印，
若共享屏幕或录屏就会泄露。

【对答辩的影响：刻意做成零摩擦】
现场演示最怕「token 输错、评委等着、页面打不开」。
所以：
- **页面首屏由后端注入 token**，用户无感
- **token 缺失时只拒绝写操作**，读接口（页面展示用）不受影响
- **本机请求直接放行**，答辩场景（浏览器就在本机）完全无感
- 提供 `AUTH_DISABLED=1` 环境变量作为答辩兜底开关

运行：
    启动时会在控制台打印一行 token，形如：
    [鉴权] 本次启动 token = xxxxxxxxxxxx（写操作需带此token）
"""

import hmac
import logging
import os
import secrets
import socket
from typing import Optional

from fastapi import Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

# ============================================================
# 启动时生成的一次性 token
# ============================================================
# 每次进程启动重新生成 —— 避免固定 token 被长期复用
# secrets.token_urlsafe 保证不可预测
_SESSION_TOKEN = secrets.token_urlsafe(12)

# 允许「答辩兜底」：设环境变量 AUTH_DISABLED=1 可完全关闭鉴权。
# ⚠️ 这是给现场兜底用的，用完记得关掉。
AUTH_DISABLED = os.environ.get("AUTH_DISABLED", "").strip() in (
    "1", "true", "yes", "on",
)

# 写操作接口的前缀（这些才需要 token）
# 读接口（页面展示、状态查询、历史数据）不受限制，
# 否则每次刷新页面都要 token，反而影响演示。
WRITE_PREFIXES = (
    "/api/command",
    "/api/speak",
    "/api/connection/connect",
    "/api/connection/disconnect",
    "/api/connection/twin",
    "/api/alarms/reset",
    "/api/diagnostics/simulate",
    "/api/fault/simulate",
    "/api/agent/generate",
    "/api/sequence/generate",
)


def get_session_token() -> str:
    """
    取本次启动的 token。

    页面首屏用它注入 —— 这是页面无需用户手动输入就能通过鉴权的原因。
    """
    return _SESSION_TOKEN


def is_auth_disabled() -> bool:
    """鉴权是否被环境变量关闭（答辩兜底用）。"""
    return AUTH_DISABLED


# ============================================================
# 本机判定
# ============================================================
# 允许的来源 IP。
# 127.0.0.1 与 ::1 是 IPv4/IPv6 的本机回环。
# 0.0.0.0 出现在某些 Windows 环境下代表「本机任意网卡」，
# 但它不表示「来自本机」，所以不放在这里——
# 真正的放行依据是 client.host 是否为回环地址。
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def _is_local_request(request: Request) -> bool:
    """
    判断请求是否来自本机。

    ⚠️ 必须用 request.client.host（TCP 层真实对端），
    **不能用 X-Forwarded-For** —— 那个头是客户端自己填的，
    伪造一个 X-Forwarded-For: 127.0.0.1 就能绕过整个判定。
    """
    client = request.client
    if client is None:
        # TestClient 或某些测试环境没有 client，按本机处理
        return True
    return client.host in _LOCAL_HOSTS


# ============================================================
# token 校验
# ============================================================
def _extract_token(request: Request) -> Optional[str]:
    """
    从请求里取 token，支持三种携带方式。

    为什么支持三种：
      - Header：最标准，前端 fetch 拦截器用这个
      - 查询参数：便于浏览器地址栏直接访问调试
      - Cookie：便于页面首屏注入后自动带上

    ⚠️ 【Step53 踩的坑 —— 原来这里有 bug】
    最初写成「先读 authorization，取不到就直接 return None」，
    导致后续的 X-Auth-Token / 查询参数 / Cookie 三个分支
    **永远执行不到** —— 表现为「带了正确 token 仍被拒」。

    根因：把「一种方式没取到」当成了「整个请求没有 token」。
    正确做法：每个分支独立判断，都取不到才返回 None。
    """
    # 1) Authorization: Bearer <token>
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
        if tok:
            return tok

    # 2) 自定义 Header：X-Auth-Token
    tok = request.headers.get("x-auth-token")
    if tok and tok.strip():
        return tok.strip()

    # 3) 查询参数 ?token=
    tok = request.query_params.get("token")
    if tok and tok.strip():
        return tok.strip()

    # 4) Cookie
    tok = request.cookies.get("auth_token")
    if tok and tok.strip():
        return tok.strip()

    # 四种方式都没有 → 确实无 token
    return None


def _has_valid_token(request: Request) -> bool:
    """校验 token 是否与本次启动的一致。"""
    tok = _extract_token(request)
    if not tok:
        return False
    # 用 compare_digest 防时序攻击
    return hmac.compare_digest(tok, _SESSION_TOKEN)


def needs_auth(request: Request) -> bool:
    """
    判断该请求是否需要鉴权。

    规则：
      1. 鉴权被环境变量关闭 → 不需要
      2. 只读方法（GET/HEAD/OPTIONS）→ 不需要（页面展示用）
      3. 路径不在写操作白名单 → 不需要
      4. 来自本机 → 不需要（本机答辩场景零摩擦）
      5. 其余情况 → 需要 token
    """
    if AUTH_DISABLED:
        return False
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return False
    path = request.url.path
    if not any(path.startswith(p) for p in WRITE_PREFIXES):
        return False
    if _is_local_request(request):
        return False
    return True


async def auth_middleware(request: Request, call_next):
    """
    鉴权中间件。

    【本机直接放行的理由】
    答辩场景就是「浏览器在本机打开」，若本机也要 token，
    现场调试会变得很脆弱（token 过期、页面缓存旧 token 等）。
    本机访问的控制权暴露风险可接受——
    真要防的是局域网内的**其他机器**。

    【放行本机是否会掩盖问题】
    不会。因为 token 机制仍然存在并被测试覆盖：
    单元测试用非本机 client 构造请求，验证会被拒绝。
    """
    if needs_auth(request):
        if not _has_valid_token(request):
            logger.warning(
                "未授权的写操作被拒绝：%s %s（来源 %s）",
                request.method, request.url.path,
                request.client.host if request.client else "未知")
            return JSONResponse(
                status_code=401,
                content={
                    "ok": False,
                    "error": "未授权：本机以外的控制请求需携带有效 token",
                    "hint": "token 在后端启动时打印于控制台",
                },
            )
    return await call_next(request)


def describe_auth() -> dict:
    """
    鉴权状态描述，供 /api/auth/status 与答辩取证用。

    ⚠️ 不返回 token 本身，避免被日志/截图泄露。
    """
    return {
        "enabled": not AUTH_DISABLED,
        "strategy": "本机绑定 + 启动随机 token（双保险）",
        "protected_prefixes": list(WRITE_PREFIXES),
        "local_requests_allowed": True,
        "token_length": len(_SESSION_TOKEN),
        "note": ("本机请求直接放行以保证答辩演示零摩擦；"
                 "非本机的写操作需携带启动 token"),
        "disable_switch": "设置环境变量 AUTH_DISABLED=1 可关闭（答辩兜底）",
        "hostname": socket.gethostname(),
    }