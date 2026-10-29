"""方言层包：FX5U 与 H3U 共享同一套指令表主体，仅头部注释与软元件校验范围不同。"""
from .h3u import Dialect, FX5UDialect, H3UDialect, get_dialect, DIALECTS

__all__ = ["Dialect", "FX5UDialect", "H3UDialect", "get_dialect", "DIALECTS"]
