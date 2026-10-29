"""
校验基础构件：报告、条目、校验器基类

【设计目标】
- 统一返回结构，前端直接渲染「校验明细表」，不再只显示 "通过" 两个字。
- 每条检查项都有 通过/未通过、细节说明、修复建议（未通过时）。
- overall 三态：passed（全过）/ warning（仅警告项未过）/ failed（有错误项未过）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ItemResult:
    """单条校验项结果。"""
    item: str                # 校验项名称，如 "RAPID 语法合法性"
    passed: bool             # 是否通过
    detail: str              # 细节说明，如 "28/28 行通过"
    suggestion: Optional[str] = None   # 未通过时的修复建议
    severity: str = "error"  # "error" | "warn"：error 未过 → failed；warn 未过 → warning


class Report:
    """一次校验的完整结果。"""

    def __init__(self, brand_id: str = "", category: str = ""):
        self.brand_id = brand_id      # 校验器族，如 "rapid"
        self.category = category      # "plc" | "robot"
        self.items: list[ItemResult] = []

    def add(self, item: str, passed: bool, detail: str,
            suggestion: Optional[str] = None, severity: str = "error") -> "Report":
        """追加一条校验项。返回 self 便于链式调用。"""
        self.items.append(ItemResult(item, passed, detail, suggestion, severity))
        return self

    @property
    def overall(self) -> str:
        """passed | warning | failed。"""
        if not self.items:
            return "passed"
        failed = [i for i in self.items if not i.passed]
        if not failed:
            return "passed"
        if any(i.severity == "error" for i in failed):
            return "failed"
        return "warning"

    @property
    def passed_count(self) -> int:
        return sum(1 for i in self.items if i.passed)

    @property
    def failed_count(self) -> int:
        return sum(1 for i in self.items if not i.passed)

    def to_dict(self) -> dict:
        return {
            "brand_id": self.brand_id,
            "category": self.category,
            "overall": self.overall,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "items": [
                {
                    "item": i.item,
                    "passed": i.passed,
                    "detail": i.detail,
                    "suggestion": i.suggestion,
                    "severity": i.severity,
                }
                for i in self.items
            ],
        }


class Validator:
    """所有品牌校验器的抽象基类。"""

    brand_id: str = ""        # 族标识，如 "fx5u_il"
    category: str = ""        # "plc" | "robot"
    whitelist: tuple = ()     # 指令/关键字白名单（用于覆盖率统计）

    def validate(self, code: str, **kwargs) -> Report:
        raise NotImplementedError

    def coverage_count(self) -> int:
        """从白名单真实统计「指令覆盖数」，供前端展示。"""
        return len(self.whitelist)
