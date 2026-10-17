"""
前端页面模块 —— React 构建产物托管 + 单文件页面回退

【两种前端形态，按优先级自动选择】
本项目的 Web 端有两种形态，同一套 FastAPI 后端都能托管：

  1. **React 版**（web/，Vite 构建产物）
     开发：cd web && npm run dev  → http://localhost:5173（热更新）
     构建：cd web && npm run build → 产出 web/dist
     交付：FastAPI 直接托管 web/dist，浏览器只访问 :8000

  2. **单文件版**（web/templates/index.html + web/static/）
     一个 HTML + 一个 CSS + 一个 JS，无构建、无依赖。
     用于「仓库刚克隆、还没执行 npm run build」时也能立刻看到页面。

本模块在 import 时检测 web/dist 是否存在，决定本次运行用哪一套。
检测逻辑只跑一次并缓存，避免每次请求都碰文件系统。

【为什么要保留单文件回退】
答辩现场最怕「后端起来了，页面 404」。新人克隆仓库后直接双击
AIPLC.bat，此时他还没执行 npm run build —— 有回退就能看到完整功能页面，
只是交互不如 React 版。这是可用性兜底，不是冗余。

【鉴权 token 注入】
后端把本次启动的 token 注入页面（React 版注入 index.html 的 </head> 前），
前端 fetch 拦截器自动带上，操作员无需手动输入任何 token。
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: web 资源根目录（<项目根>/web）
WEB_ROOT = Path(__file__).resolve().parents[3] / "web"
TEMPLATE_DIR = WEB_ROOT / "templates"
STATIC_DIR = WEB_ROOT / "static"
DIST_DIR = WEB_ROOT / "dist"

#: 单文件版模板中的脚本占位标记，加载时替换为内联 <script>
SCRIPT_PLACEHOLDER = "<!--AIPLC:SCRIPT-->"


def _read(path: Path) -> str:
    """读取一个文本资源，文件缺失时给出明确错误。"""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"前端资源缺失: {path}\n"
            f"请确认 web/ 目录完整（templates/index.html、"
            f"static/css/app.css、static/js/app.js）。"
        ) from exc


def _build_single_file_page() -> str:
    """组装单文件版页面：模板 + 内联样式 + 内联脚本。"""
    template = _read(TEMPLATE_DIR / "index.html")
    css = _read(STATIC_DIR / "css" / "app.css")
    js = _read(STATIC_DIR / "js" / "app.js")

    html = template
    if SCRIPT_PLACEHOLDER in html:
        html = html.replace(SCRIPT_PLACEHOLDER, f"<script>\n{js}\n</script>")
    else:
        logger.warning("模板缺少 %s，脚本将追加到页面末尾", SCRIPT_PLACEHOLDER)
        html = html.replace("</body>", f"<script>\n{js}\n</script>\n</body>")

    # 样式改为内联，使页面本身自包含（静态文件仍可通过 /static 访问）
    html = html.replace(
        '<link rel="stylesheet" href="/static/css/app.css">',
        f"<style>\n{css}\n</style>")
    return html


def _read_dist_index() -> str:
    """读取 React 构建产物的 index.html。"""
    index = DIST_DIR / "index.html"
    if not index.is_file():
        raise RuntimeError(
            f"React 构建产物不完整: {index} 不存在。\n"
            f"请在 web/ 目录执行 npm run build，或删除 web/dist "
            f"以回退到单文件版页面。"
        )
    return index.read_text(encoding="utf-8")


def single_file_page() -> str:
    """
    组装单文件版页面（内联样式 + 内联脚本，自包含）。

    React 版上线后仍保留这个入口，两个用途：
      1. web/dist 被误删时，可直接取这份内容降级展示；
      2. XSS 防护测试（backend/tests/test_xss.py）对内联脚本的断言
         需要针对这份真实源码 —— React 产物是打包后的，
         没有 esc()/addLog() 这些原始函数可供静态检查。
    """
    return _build_single_file_page()


# ============================================================
# 前端形态检测（import 时执行一次）
# ============================================================
_USES_REACT = (DIST_DIR / "index.html").is_file()

if _USES_REACT:
    logger.info("前端形态：React 构建产物（%s）", DIST_DIR)
else:
    logger.info(
        "前端形态：单文件版（%s）。如需 React 版，请在 web/ 执行 npm run build",
        TEMPLATE_DIR,
    )

#: 页面 HTML。导入时即组装完成，语义与两套前端各自的入口一致。
#: 单文件版为内联自包含页面；React 版为 dist/index.html（含哈希资源引用）。
PAGE_HTML = _read_dist_index() if _USES_REACT else _build_single_file_page()


def uses_react() -> bool:
    """本次运行是否使用 React 构建产物（供测试与诊断用）。"""
    return _USES_REACT


def mount_static(app) -> None:
    """
    把前端静态资源挂载到 FastAPI。

    - React 版：/assets → web/dist/assets（Vite 产物）
    - 单文件版：/static → web/static（css 与 js 源文件）
    """
    from fastapi.staticfiles import StaticFiles

    mounted = []
    if _USES_REACT:
        assets = DIST_DIR / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")
            mounted.append(f"/assets -> {assets}")
    else:
        if STATIC_DIR.is_dir():
            app.mount("/static", StaticFiles(directory=str(STATIC_DIR)),
                      name="static")
            mounted.append(f"/static -> {STATIC_DIR}")

    if mounted:
        logger.info("静态资源已挂载: %s", "; ".join(mounted))
    else:
        logger.warning("未找到可挂载的前端静态资源目录")
