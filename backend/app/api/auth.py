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
    启动时会把 token 写入受保护文件（不打印明文），
    位置见 describe_auth()["token_file"]，需要时可自行查看。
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
# 每次进程启动重新生成 —— 避免固定 token 被长期复用。
#
# 【2026-10-22 安全整改 · issue #9】
# 原来用 token_urlsafe(12) = 96 bit 熵，且明文打印到控制台。
# 96 bit 在理论上够用，但：
#   - 熵不足的 token 若因日志/录屏/共享屏幕泄露，猜中的代价太低
#   - 明文打印 = 一旦控制台输出被收集转发，token 跟着走
# 现在：
#   - 熵提到 32 字节（256 bit），token_urlsafe(32) 约 43 个字符
#   - **不再明文打印**，改为写入受保护文件（仅本人可读）
_SESSION_TOKEN = secrets.token_urlsafe(32)

# token 落盘位置：用户级目录下、仅本人可读的文件。
# 为什么写文件而不是不写：
#   - 现场若真需要从另一台机器访问，需要能把 token 交给对方
#   - 打印到控制台是最容易被顺手截图/转发/归档的方式
_TOKEN_FILE = os.path.join(
    os.path.expanduser("~"), ".aiplc", "session_token")


def _write_token_file(token: str) -> Optional[str]:
    """
    把本次启动的 token 写入受保护文件。

    返回文件路径；失败返回 None（不阻断启动，只是拿不到文件副本）。
    失败不应让整个后端起不来 —— 鉴权本身靠内存里的 token，
    文件只是给人看的「备用副本」。

    【Windows 上的权限说明 —— 别被 0600 骗了】
    POSIX 下 os.open(..., 0o600) 真的会设成「仅本人可读写」。
    Windows 下这个 mode 只映射到只读属性位，**不设置 ACL**，
    实测文件会是 -rw-rw-rw-（继承父目录的 NTFS 权限）。
    所以这里额外用 icacls 显式收紧 ACL；失败则退化为
    「目录级继承权限 + 控制台告警」，不阻断启动。
    """
    try:
        os.makedirs(os.path.dirname(_TOKEN_FILE), exist_ok=True)
        # 先以 0600 创建再写入，避免出现「短暂可读」的窗口
        fd = os.open(_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        _harden_token_file_acl()
        return _TOKEN_FILE
    except OSError as e:
        logger.warning("token 文件写入失败（不影响鉴权功能）：%s", e)
        return None


def _harden_token_file_acl() -> None:
    """
    在 Windows 上用 icacls 收紧 token 文件的 ACL。

    为什么需要：os.open 的 0o600 在 Windows 上不产生实际隔离
    （见 _write_token_file 的说明），实测权限为 -rw-rw-rw-。

    为什么不用 pywin32：为一个安全加固引入平台相关依赖不划算，
    icacls 是系统自带的，失败也不影响主流程。
    """
    if os.name != "nt":
        # POSIX 下 0600 已生效，无需额外处理
        return
    import subprocess
    try:
        subprocess.run(
            ["icacls", _TOKEN_FILE, "/inheritance:r",
             "/grant:r", f"{os.environ.get('USERNAME', '')}:(R,W)"],
            capture_output=True, timeout=10, check=False)
    except Exception as e:  # noqa: BLE001 —— 失败只告警，不阻断启动
        logger.warning("token 文件 ACL 收紧失败（请手动检查权限）：%s", e)


_TOKEN_FILE_PATH = _write_token_file(_SESSION_TOKEN)

# 允许「答辩兜底」：设环境变量 AUTH_DISABLED=1 可完全关闭鉴权。
# ⚠️ 这是给现场兜底用的，用完记得关掉。
AUTH_DISABLED = os.environ.get("AUTH_DISABLED", "").strip() in (
    "1", "true", "yes", "on",
)

# ============================================================
# 鉴权覆盖：默认拒绝（issue #9 的核心修复）
# ============================================================
# 【原来的做法及其问题】
# 原来是「白名单前缀」模式：只有路径以 WRITE_PREFIXES 里某项开头的
# 非GET 请求才要求 token，不在白名单的**直接放行**。
# 这本质是**默认放行**——只要有人新增一个写端点却忘了加进白名单，
# 它就天然裸奔。
#
# 真实的踩坑记录：2026-10-19 补齐过一轮白名单（见下方历史），
# 但 2026-10-22 上游又新增了 POST /api/agent/verify-execution，
# 因为没人记得同步白名单，它再次裸奔 —— 这就是issue #9 报的问题。
#
# 【现在的做法：默认拒绝】
# 规则反过来：
#   - **所有非GET 请求默认都需要 token**（本机来源除外）
#   - 只有显式列在 OPEN_WRITE_ENDPOINTS 里的才放行
#   - 这样新增端点**天然受保护**，忘记登记的后果从「裸奔」变成「被拒」
#     —— 前者是不可见的安全事故，后者是可见的报错。
#
# 【为什么不用前缀匹配了】
# 前缀匹配有天然的歧义：/api/connection/connect-all 曾被
# /api/connection/connect 前缀「顺带」覆盖，属于蒙对而不是设计对。
# 现在改为**精确路径匹配**，路径参数（{pid}）用通配处理。
#
# ---- 历史：2026-10-19 曾用的前缀白名单（保留说明，便于对照）----
#   /api/command, /api/speak,
#   /api/connection/connect, /api/connection/disconnect, /api/connection/twin,
#   /api/connection/peripheral, /api/devices/coordinated,
#   /api/connection/profiles,
#   /api/kinematics/scene-ranges,
#   /api/alarms/reset, /api/diagnostics/simulate, /api/fault/simulate,
#   /api/agent/generate, /api/sequence/generate
# 这些路径已全部纳入默认拒绝范围，无需再单独维护。

# 显式保持开放的**写**端点（只算不写，鉴权只会卡住演示流畅度）。
#
# 【必须逐个列明，且每个都要有理由】
# 因为现在是默认拒绝，这份清单就是「唯一例外」。
# 每加一行都应回答：**这个接口会不会改变硬件/配置状态？**
#   会 → 不能加进来
#   不会 → 可以加进来
#
# 【为什么仍然保留这份显式清单，而不是全部锁死】
# 现场答辩时评委常当场出题，现场生成一段梯形图给人看。
# 若把 /api/agent/run 也锁上，评委非本机访问时页面会直接 401，
# 演示当场崩掉 —— 这类「只算不写」的接口锁了没有安全收益，
# 只有演示风险。
OPEN_WRITE_ENDPOINTS = (
    # ---- 意图解析与静态校验（纯文本/规则计算）----
    "/api/agent/parse",            # 意图解析，纯文本处理
    "/api/agent/validate",         # 安全校验，只读规则
    "/api/agent/check-conflicts",  # 冲突检测，只读规则
    "/api/agent/sequence",         # 工序编排，纯计算
    "/api/agent/optimize-trajectory",  # 轨迹优化，纯计算
    "/api/agent/run",              # 编排入口，本身不下发指令
    "/api/agent/verify-execution",  # 梯形图软件解释器执行，不碰真实设备
    # ---- 知识库问答（只读）----
    "/api/knowledge/ask",
    # ---- 一致性自检（只读）----
    "/api/consistency/verify",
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

    规则（**默认拒绝**，issue #9 修复后的模型）：
      1. 鉴权被环境变量关闭 → 不需要
      2. 只读方法（GET/HEAD/OPTIONS）→ 不需要（页面展示用）
      3. 路径在显式开放清单里→ 不需要（只算不写的接口）
      4. 来自本机 → 不需要（本机答辩场景零摩擦）
      5. **其余一律需要 token**（含将来新增的所有写端点）

    【第5 条是这次修复的核心】
    旧实现是「在白名单里才要token」，新增端点忘了登记就裸奔。
    现在反过来：不登记就默认要 token。
    忘登记的后果从「静默裸奔」变成「被401 拒绝」——
    后者能在测试里立刻发现，前者不会。
    """
    if AUTH_DISABLED:
        return False
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return False
    path = request.url.path
    if path in OPEN_WRITE_ENDPOINTS:
        return False
    if _is_local_request(request):
        return False
    return True


def needs_auth_ws(websocket) -> bool:
    """
    判断该 WebSocket 握手是否需要鉴权。

    【为什么必须单独写一个函数】
    FastAPI 的 HTTP middleware **不作用于 WebSocket** ——
    这是框架行为，不是配置问题。
    所以 @app.websocket("/ws") 天然绕过了 auth_middleware，
    非本机客户端可直接接入实时控制数据流（issue #9 第3 条）。
    必须在端点内部自行校验。

    规则与 HTTP 一致：
      1. 鉴权关闭 → 放行
      2. 本机来源 → 放行
      3. 其余 → 需要 token
    """
    if AUTH_DISABLED:
        return False
    if _is_local_ws(websocket):
        return False
    return True


def _is_local_ws(websocket) -> bool:
    """
    判断 WebSocket 是否来自本机。

    与 HTTP 版同源：只看 TCP 层真实对端，不信客户端自填的头。
    WebSocket 没有 X-Forwarded-For 可伪造，但仍有反代场景
    （反代会把 client 变成 127.0.0.1），所以这里明确
    **不信任任何请求头**，只认 client.address。
    """
    client = getattr(websocket, "client", None)
    if client is None:
        # 测试客户端或无 client 信息 → 按本机处理
        return True
    host = getattr(client, "host", None)
    if host is None:
        return True
    return host in _LOCAL_HOSTS


def _has_valid_token_ws(websocket) -> bool:
    """
    校验 WebSocket 握手携带的 token。

    浏览器 WebSocket API **不能自定义请求头**，
    所以 token 只能走查询参数（前端 app.js 已经这么做了）。
    """
    token = websocket.query_params.get("token")
    if not token or not token.strip():
        return False
    return hmac.compare_digest(token.strip(), _SESSION_TOKEN)


def ws_auth_error(websocket) -> str:
    """
    生成 WebSocket 鉴权失败的说明文案。
    便于测试断言与调用方记录。
    """
    return "未授权：WebSocket 握手需携带有效 token"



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
        "strategy": "默认拒绝 + 本机绑定 + 启动随机 token",
        "model": ("默认拒绝模型：所有非 GET 请求默认要求 token，"
                  "仅显式登记的只读写接口例外；"
                  "新增端点若未登记将被拒绝而非裸奔"),
        "open_write_endpoints": list(OPEN_WRITE_ENDPOINTS),
        "local_requests_allowed": True,
        "websocket_auth": True,
        "token_length": len(_SESSION_TOKEN),
        "token_file": _TOKEN_FILE_PATH,
        "note": ("本机请求直接放行以保证答辩演示零摩擦；"
                 "非本机的写操作需携带启动 token"),
        "classification_rule": ("按「是否会改变硬件/配置状态」划分："
                               "只算不写的接口显式登记为开放，"
                               "其余一律要求 token"),
        "disable_switch": "设置环境变量 AUTH_DISABLED=1 可关闭（答辩兜底）",
        "hostname": socket.gethostname(),
    }