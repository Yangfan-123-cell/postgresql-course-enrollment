"""V1 悲观锁：SELECT ... FOR UPDATE（docs/01 7.2）。

判断与写在同一行锁临界区内，不超卖；代价是后继请求排队，P99 上升。
lock_timeout 防止压测时无限排队，超时由路由层转为 409 OPTIMISTIC_CONFLICT（请重试）。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .common import reserve_slot
from .domain import DomainError, SlotOutcome

LOCK_TIMEOUT_MS = 3000


class PessimisticStrategy:
    name = "pessimistic"
    code = "V1"

    async def enroll(self, session: AsyncSession, student_id: int, section_id: int,
                     allow_waitlist: bool) -> SlotOutcome:
        async with session.begin():
            await session.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'"))
            row = (
                await session.execute(
                    text("SELECT capacity, enrolled_count FROM sections "
                         "WHERE id = :sec FOR UPDATE"),
                    {"sec": section_id},
                )
            ).one_or_none()
            if row is None:
                raise DomainError("NOT_FOUND", "教学班不存在")

            outcome = await reserve_slot(
                session, student_id=student_id, section_id=section_id,
                capacity=row.capacity, has_slot=row.enrolled_count < row.capacity,
                allow_waitlist=allow_waitlist,
            )
            if outcome.kind == "ENROLLED":
                await session.execute(
                    text("UPDATE sections SET enrolled_count = enrolled_count + 1, "
                         "version = version + 1 WHERE id = :sec"),
                    {"sec": section_id},
                )
            return outcome
