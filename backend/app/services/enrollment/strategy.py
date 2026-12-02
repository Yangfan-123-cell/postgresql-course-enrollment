"""策略注册与选择（A 负责）。

对外名称与契约一致：V0/V1/V2/V3（app.schemas.dev.StrategyName）；
同时兼容 docker-compose 里 ENROLLMENT_STRATEGY=atomic 这类长名。

选择顺序：/dev/strategy/{name} 写入的 app.state.enrollment_strategy
         > 环境变量 ENROLLMENT_STRATEGY > 默认 V3。
注意 /dev 覆盖只作用于当前进程；多 worker 压测时请用环境变量统一配置。
"""
from __future__ import annotations

import os
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from .atomic import AtomicStrategy
from .domain import SlotOutcome
from .naive import NaiveStrategy
from .optimistic import OptimisticStrategy
from .pessimistic import PessimisticStrategy


class EnrollmentStrategy(Protocol):
    name: str
    code: str

    async def enroll(self, session: AsyncSession, student_id: int, section_id: int,
                     allow_waitlist: bool) -> SlotOutcome: ...


STRATEGIES: dict[str, EnrollmentStrategy] = {
    s.code: s for s in (NaiveStrategy(), PessimisticStrategy(), OptimisticStrategy(), AtomicStrategy())
}
ALIASES = {s.name: code for code, s in STRATEGIES.items()}
DEFAULT_CODE = "V3"


def normalize(name: str | None) -> str | None:
    """'V3' / 'v3' / 'atomic' → 'V3'；无法识别返回 None。"""
    if not name:
        return None
    upper = name.strip().upper()
    if upper in STRATEGIES:
        return upper
    return ALIASES.get(name.strip().lower())


def default_code() -> str:
    return normalize(os.getenv("ENROLLMENT_STRATEGY")) or DEFAULT_CODE


def get_strategy(code: str | None = None) -> EnrollmentStrategy:
    resolved = normalize(code) or default_code()
    return STRATEGIES[resolved]
