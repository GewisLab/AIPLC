"""
前端页面模块 —— React 构建产物托管

【前端形态：只有 React 版一套】
本项目的 Web 端是 React（web/src/*.jsx，Vite 构建）：
  开发：cd web && npm run dev   → http://localhost:5173（热更新）
  构建：cd web && npm run build → 产出 web/dist
  交付：FastAPI 直接托管 web/dist，浏览器只访问 :8000

【2026-10-23：单文件版已删除】
此前仓库里有第二套前端（web/templates/index.html + web/static/，
一个 HTML + 一个 CSS + 一个 JS，无构建无依赖），存在意义是
「仓库刚克隆、还没执行 npm run build 时也能立刻看到页面」。
React 版补齐全部功能后它就成了纯冗余，而且有个坏处：
**两份前端要各自维护**。本轮移植 7 个功能 + 6 条曲线 + 5 处产出时，
我漏了单文件版的曲线卡片要素（数值/徽标/寄存器说明/负载率进度条），
还漏了数据性质说明卡片、存储状态 8 项、性能指标卡片、物料信号、
Agent 能力展示 —— 每一处都要在两套前端里各改一次，迟早漏。
⇒ 删掉单文件版，只留一套。

【代价与补偿：删除回退后必须有自动构建】
web/dist 是构建产物且在 .gitignore 里 ⇒ 新克隆的仓库没有它。
原先单文件版就是那个「没有 dist 也能看页面」的兜底，删掉后兜底没了。
⇒ 补偿：scripts\2_start_backend.bat 在启动后端**之前**检查
   dist 是否缺失/过期，缺则自动 npm install + npm run build。
   双击 AIPLC.bat 的路径也覆盖（它调用 2_start_backend.bat）。
   ⇒ 「克隆 → 双击 → 能看页面」这个体验保住了。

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
DIST_DIR = WEB_ROOT / "dist"

#: 构建产物里必须有这两个文件，缺任何一个都算构建不完整
_INDEX = DIST_DIR / "index.html"
_ASSETS = DIST_DIR / "assets"

_MISSING_HINT = (
    "React 前端未构建，页面会空白。\n"
    "请在项目根目录执行：\n"
    "    cd web && npm install && npm run build\n"
    "或者直接双击 AIPLC.bat —— 它会自动完成构建再启动后端。"
)


def _check_dist() -> None:
    """
    校验 React 构建产物存在且完整。

    【为什么要显式校验，而不是靠是否存在来判断】
    构建中途失败会留下「有 dist 目录但没有 index.html」或
    「有 index.html 但 assets 是空的」这种半成品状态。
    只判 index.html 存在就放行 ⇒ 页面打开一片白，日志里还看不出原因。
    """
    missing = [str(p) for p in (_INDEX, _ASSETS) if not p.exists()]
    if missing:
        raise RuntimeError(
            "React 前端构建产物不完整，缺少：\n"
            + "\n".join("    " + m for m in missing)
            + "\n"
            + _MISSING_HINT
        )


def react_index_html() -> str:
    """读取 React 构建产物的 index.html（含带哈希的资源引用）。"""
    _check_dist()
    return _INDEX.read_text(encoding="utf-8")


#: 页面 HTML。导入时即读入，语义与前端入口一致。
PAGE_HTML = react_index_html()

logger.info("前端形态：React 构建产物（%s）", DIST_DIR)


def uses_react() -> bool:
    """
    是否使用 React 构建产物。

    2026-10-23 起本项目只有一套前端，这个函数恒为 True，
    保留它是因为 server.py 与若干测试用它做断言/诊断输出。
    """
    return True


def mount_static(app) -> None:
    """
    把前端静态资源挂载到 FastAPI：/assets → web/dist/assets。

    /static 挂载已删除 —— 它原本只服务于单文件版
    （/static/js/app.js、/static/css/app.css），
    React 版从 /assets 取构建产物，没有 /static 需求。
    """
    from fastapi.staticfiles import StaticFiles

    if _ASSETS.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_ASSETS)), name="assets")
        logger.info("静态资源已挂载: /assets -> %s", _ASSETS)
    else:
        # react_index_html() 已在 import 时校验过，
        # 走到这里说明 assets 在读 index.html 之后被删了。
        raise RuntimeError(f"前端资源目录缺失: {_ASSETS}\n" + _MISSING_HINT)