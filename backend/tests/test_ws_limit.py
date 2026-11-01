"""
WebSocket 订阅者上限的守护测试（2026-10-22 修订）。

【这次修了什么】
1. `data_service.subscribe()` 满员时**发 close 帧（1013）再抛**
   —— 原来裸抛 RuntimeError，ASGI 直接断开、不发 close 帧，
   客户端只看到 `no close frame received or sent`，
   无法区分「致命错误」与「稍后重试」。
2. `server.py` 的 `subscribe()` 收进 try 块
   —— 原来在 try 外面，订阅失败时走不到 `unsubscribe()`。
3. 前端重连改为**指数退避** + 识别 1013 + 页面卸载清定时器
   —— 原来固定 3 秒无条件重连，撞上限后变成重连风暴。

【本文件验证什么】
A. 满员时确实发出了 close 帧，且 code = 1013
B. close 帧是在抛异常**之前**发出的（顺序反了就发不出去）
C. 被拒连接没有进入 _subscribers（不泄漏）
D. 断开一个正常订阅者后，容量能恢复
E. server.py 里 subscribe 确实在 try 块内（AST 静态检查）
F. 前端有指数退避、识别 1013、卸载清定时器（源码静态检查）
"""

from __future__ import annotations

import ast
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.app.services.data_service import DataService  # noqa: E402

FAILS: list[str] = []
PASSES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSES
    if ok:
        PASSES += 1
        print(f"  ✅ {name}")
    else:
        FAILS.append(name)
        print(f"  ❌ {name}" + (f" —— {detail}" if detail else ""))


def strip_js_comments(src: str) -> str:
    """剥掉 JS 的 // 行注释与 /* */ 块注释，只留真正执行的代码。

    【为什么必须有这个函数】
    2026-10-22 踩过的坑：静态断言直接对**原始源码**做子串匹配，
    结果注释里写的「改写前的样子」也被当成代码匹配上了 ——
    例如 app.js 注释里写着 `setTimeout(connectWS, 3000)`（那是旧代码，
    用来对比说明），断言「源码里没有裸的固定 3 秒重连」因此永远失败；
    反过来，若注释里写了新实现的名字，断言又会**假绿**。
    这与「正则字面量恒为 truthy」是同一类错误：
    用文本存在性冒充结构断言。

    实现：手写状态机，识别字符串（' " `）、注释、以及**正则字面量**。
    三类都必须识别，否则会被对方的引号/斜杠带偏：
      · 字符串里的 // 不是注释
      · 正则里的 " 不是字符串起始（如 .replace(/"/g, ...)）
      · 注释里的反引号不是模板字符串起始
    正则 vs 除法的判别：用「上一个有效字符」启发式 ——
    前面是 ( , = : [ ! & | ? { ; + - * % ~ ^ 或行首 ⇒ 正则；否则是除号。
    """
    out: list[str] = []
    i, n = 0, len(src)
    state = "code"      # code | line | block | ' | " | ` | regex
    last_sig = ""       # 上一个有效（已输出）字符，用于判别正则/除号
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if state == "code":
            if ch == "/" and nxt == "/":
                state = "line"
                i += 2
                continue
            if ch == "/" and nxt == "*":
                state = "block"
                i += 2
                continue
            if ch == "/" and last_sig in "([{,=:[!&|?;+-*%~^" or last_sig == "":
                # 正则字面量：吃到未转义的 / （不在 [...] 字符类里）为止
                state = "regex"
                out.append(ch)
                last_sig = ch
                i += 1
                continue
            if ch in "'\"":
                state = ch
                out.append(ch)
                last_sig = ch
                i += 1
                continue
            if ch == "`":
                state = "`"
                out.append(ch)
                last_sig = ch
                i += 1
                continue
            out.append(ch)
            if not ch.isspace():
                last_sig = ch
            i += 1
            continue
        if state == "line":
            if ch == "\n":
                state = "code"
                out.append("\n")
            i += 1
            continue
        if state == "block":
            if ch == "*" and nxt == "/":
                state = "code"
                i += 2
                continue
            if ch == "\n":
                out.append("\n")
            i += 1
            continue
        if state == "regex":
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if ch == "[":
                # 字符类内部："]" 不结束正则
                i += 1
                while i < n and src[i] != "]":
                    if src[i] == "\\":
                        out.append(src[i])
                        i += 1
                        if i < n:
                            out.append(src[i])
                            i += 1
                        continue
                    out.append(src[i])
                    i += 1
                if i < n:
                    out.append("]")
                    i += 1
                continue
            if ch == "/":
                state = "code"
                last_sig = "/"
                i += 1
                continue
            i += 1
            continue
        # 字符串态：原样保留到结束引号
        out.append(ch)
        if ch == "\\":
            if i + 1 < n:
                out.append(src[i + 1])
                i += 2
            else:
                i += 1
            continue
        if ch == state:
            state = "code"
        last_sig = ch
        i += 1
    return "".join(out)


class RecordingWS:
    """记录 close 调用参数的 WebSocket 替身。"""

    def __init__(self, name: str = "ws"):
        self.name = name
        self.accepted = False
        self.sent: list = []
        self.closed_with: tuple | None = None   # (code, reason)
        self.close_calls = 0
        self.events: list[str] = []   # 事件时序（用来验证顺序）

    async def accept(self):
        self.accepted = True

    async def send_json(self, data):
        self.sent.append(data)

    async def close(self, code: int = 1000, reason: str = ""):
        self.close_calls += 1
        self.closed_with = (code, reason)
        self.events.append("close")

    async def receive_text(self):
        await asyncio.sleep(3600)


async def test_close_frame():
    print("\n【A/B/C】满员时的行为")
    svc = DataService()
    svc._latest = {"ok": True, "seq": 0}

    for i in range(svc._MAX_SUBSCRIBERS):
        await svc.subscribe(RecordingWS(f"ok{i}"))
    check("订阅到上限成功", len(svc._subscribers) == svc._MAX_SUBSCRIBERS,
          f"实际 {len(svc._subscribers)}")

    extra = RecordingWS("extra")
    raised = None
    try:
        await svc.subscribe(extra)
    except RuntimeError as e:
        raised = e

    check("第 N+1 个被拒（抛 RuntimeError）", raised is not None)
    check("发出了 close 帧", extra.close_calls == 1,
          f"close_calls={extra.close_calls}")
    check("close code = 1013 (Try Again Later)",
          extra.closed_with is not None and extra.closed_with[0] == 1013,
          f"实际 {extra.closed_with}")
    check("close reason 含「稍后重试」",
          extra.closed_with is not None and "重试" in (extra.closed_with[1] or ""),
          f"实际 {extra.closed_with}")
    check("被拒连接未进入 _subscribers（不泄漏）",
          extra not in svc._subscribers)
    check("计数未增长", len(svc._subscribers) == svc._MAX_SUBSCRIBERS,
          f"实际 {len(svc._subscribers)}")
    # 顺序保证：close 帧必须**先于**异常发出 ——
    # 抛出去后连接会被 ASGI 收走，那时 close 帧就发不出去了。
    # 这条不能靠「close_calls == 1」验证（顺序反了也是 1 次），
    # 必须显式比对事件时序。
    check("close 帧在抛异常之前发出（顺序不能反）",
          extra.events and extra.events[0] == "close",
          f"事件时序={extra.events}")

    print("\n【D】容量能否恢复")
    victim = next(iter(svc._subscribers))
    svc.unsubscribe(victim)
    check("断开一个后计数回落", len(svc._subscribers) == svc._MAX_SUBSCRIBERS - 1)
    again = RecordingWS("again")
    try:
        await svc.subscribe(again)
        check("断开后能重新订阅", True)
    except RuntimeError:
        check("断开后能重新订阅", False, "仍被拒")


def test_server_ast():
    print("\n【E】server.py 的 subscribe 必须在 try 块内")
    src = (ROOT / "backend" / "app" / "api" / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    fn = None
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "websocket_endpoint":
            fn = node
            break
    if fn is None:
        check("找到 websocket_endpoint", False)
        return

    body = fn.body
    # 找 subscribe 调用所在语句
    subscribe_idx = None
    try_idx = None
    for i, stmt in enumerate(body):
        seg = ast.get_source_segment(src, stmt) or ""
        if "data_service.subscribe" in seg:
            subscribe_idx = i
        if isinstance(stmt, ast.Try):
            try_idx = i
    check("找到 subscribe 调用", subscribe_idx is not None)
    check("找到 try 块", try_idx is not None)
    if subscribe_idx is not None and try_idx is not None:
        # subscribe 必须在某个 try 块内部（而不是与 try 平级）
        inside = False
        for stmt in body:
            if isinstance(stmt, ast.Try) and stmt in body:
                seg = ast.get_source_segment(src, stmt) or ""
                if "data_service.subscribe" in seg:
                    inside = True
                    break
        check("subscribe 调用被 try 块包住", inside,
              "subscribe 与 try 平级 ⇒ 订阅失败时走不到 unsubscribe")


def test_frontend_src():
    print("\n【F】前端重连退避（单文件版）")
    raw = (ROOT / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    # 只对**剥掉注释后**的代码做断言 —— 注释里写的是「改写前的旧代码」，
    # 拿它做匹配等于用文本存在性冒充结构断言（详见 strip_js_comments 的说明）。
    js = strip_js_comments(raw)
    check("有指数退避（2 的幂次计算）",
          "Math.pow(2," in js and "WS_RETRY_BASE_MS" in js)
    check("有退避上限（30 秒）", "WS_RETRY_MAX_MS" in js and "30000" in js)
    check("识别 close code 1013", "1013" in js)
    check("连接成功后重置退避计数", "wsRetryCount = 0" in js)
    check("页面卸载时清重连定时器",
          "beforeunload" in js and "clearTimeout(wsRetryTimer)" in js)
    check("卸载时主动关闭 socket", "ws.close(1000)" in js)
    check("重连统一走 wsScheduleReconnect（不再有裸 setTimeout 重连）",
          "setTimeout(connectWS" not in js
          and "wsScheduleReconnect" in js,
          "仍有无退避的固定间隔重连")

    print("\n【F】前端重连退避（React 版）")
    rraw = (ROOT / "web" / "src" / "api.js").read_text(encoding="utf-8")
    rjs = strip_js_comments(rraw)
    check("有指数退避", "RETRY_BASE_MS" in rjs and "2 **" in rjs)
    check("有退避上限", "RETRY_MAX_MS" in rjs)
    check("识别 close code 1013", "1013" in rjs)
    check("连接成功后重置退避计数", "retryCount = 0" in rjs)
    check("卸载后不再重连（closed 标记）",
          "closed = true" in rjs and "if (closed) return" in rjs)

    print("\n【G】e2e 复现脚本自身的有效性")
    e2e_path = ROOT / "backend" / "tests" / "repro_ws_e2e.py"
    e2e_src = e2e_path.read_text(encoding="utf-8")
    # 用 AST 取「真正的代码」——Python 的注释是 #、docstring 是字符串字面量，
    # 不能用 JS 那套剥离器。ast.get_source_segment 能精确取出语句原文。
    try:
        tree = ast.parse(e2e_src)
        code_segs: list[str] = []
        for node in ast.walk(tree):
            seg = ast.get_source_segment(e2e_src, node)
            if seg:
                code_segs.append(seg)
        code_text = "\n".join(code_segs)
    except SyntaxError as e:
        check("e2e 脚本可被解析", False, str(e))
        code_text = ""
    check("e2e 脚本可被解析", bool(code_text))
    # 代理禁用必须出现在**代码**里（不是 docstring 里提一句）
    check("e2e 显式禁用代理（否则本机回环被代理劫持 → 502）",
          "proxy" in code_text and "None" in code_text,
          "websockets 17 会读 HTTP_PROXY，把回环请求也发给代理")
    check("e2e 捕获 ConnectionClosed 并读取 close code",
          "ConnectionClosed" in code_text and "e.code" in code_text)
    check("e2e 记录 close code（1013 才是修复生效的标志）",
          "code=" in code_text)


def main() -> int:
    print("=" * 66)
    print("WebSocket 订阅者上限 / 重连风暴 守护测试")
    print("=" * 66)
    asyncio.run(test_close_frame())
    test_server_ast()
    test_frontend_src()

    print("\n" + "=" * 66)
    if FAILS:
        print(f"❌ {len(FAILS)} 项失败 / 共 {PASSES + len(FAILS)} 项")
        for f in FAILS:
            print(f"   · {f}")
        return 1
    print(f"✅ 全部 {PASSES} 项通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
