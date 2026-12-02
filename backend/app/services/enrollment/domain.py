"""选课领域对象（A 负责）。

服务层只抛 DomainError，不依赖 FastAPI；路由层负责把它翻译成
app.core.errors.ApiError（docs/02 第 2 章的统一错误体）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

# DomainError.code → HTTP 状态码（docs/02 错误码表）
HTTP_STATUS = {
    "NOT_FOUND": 404,
    "TIME_CONFLICT": 409,
    "ALREADY_ENROLLED": 409,
    "SECTION_FULL": 409,
    "OPTIMISTIC_CONFLICT": 409,
    "SELECTION_CLOSED": 423,
}


class DomainError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def http_status(self) -> int:
        return HTTP_STATUS.get(self.code, 400)


@dataclass(slots=True)
class SlotOutcome:
    """一次选课请求的结果：ENROLLED（201）或 WAITLISTED（202）。"""

    kind: Literal["ENROLLED", "WAITLISTED"]
    enrollment_id: int = 0
    waitlist_id: int = 0
    position: int = 0
    enrolled_at: datetime | None = None
    joined_at: datetime | None = None
