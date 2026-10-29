"""
校验器注册表 —— 统一入口

{family: 校验器类} 映射。校验器族标识：
  fx5u_il  —— 三菱 FX5U 指令表
  h3u_il   —— 汇川 H3U 指令表
  scl      —— 西门子 SCL
  rapid    —— ABB RAPID
  krl      —— 库卡 KRL（.SRC + .DAT）
  tp       —— 发那科 TP
  efort    —— 埃夫特 ESTAR

统一接口：
  validate_code(family, code, **kwargs) -> Report
"""

from .base import Validator, Report
from .il_validator import FX5UValidator, H3UValidator
from .scl_validator import SCLValidator
from .rapid_validator import RAPIDValidator
from .krl_validator import KRLValidator
from .tp_validator import TPValidator
from .efort_validator import EFORTValidator

VALIDATORS = {
    "fx5u_il": FX5UValidator,
    "h3u_il": H3UValidator,
    "scl": SCLValidator,
    "rapid": RAPIDValidator,
    "krl": KRLValidator,
    "tp": TPValidator,
    "efort": EFORTValidator,
}


def get_validator(family: str) -> Validator:
    cls = VALIDATORS.get(family)
    if cls is None:
        raise KeyError(f"未知校验器族: {family}，可选 {list(VALIDATORS)}")
    return cls()


def validate_code(family: str, code: str, dat: str = None, **kwargs) -> Report:
    """
    统一校验入口。

    family: 校验器族标识
    code  : 待校验程序文本（KRL 为 .SRC）
    dat   : KRL 的 .DAT 文本（仅 krl 族使用）
    返回 Report（含 overall 与 items）。
    """
    v = get_validator(family)
    if family == "krl":
        return v.validate(code, dat=dat, **kwargs)
    return v.validate(code, **kwargs)


def list_families() -> list[str]:
    return list(VALIDATORS)


def coverage() -> dict:
    """各校验器族的「指令覆盖数」（从白名单真实统计）。"""
    out = {}
    for fam, cls in VALIDATORS.items():
        out[fam] = cls().coverage_count()
    return out
