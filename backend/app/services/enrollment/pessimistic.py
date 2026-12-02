"""V1 悲观锁：SELECT ... FOR UPDATE（docs/01 7.2）。

先锁 sections 行，再在锁内判断容量并写入（加锁与判断都在 reserve_slot 里完成）。
不超卖；代价是后继请求排队，P99 上升。
lock_timeout 防止压测时无限排队，超时由路由层转为 409 OPTIMISTIC_CONFLICT（请重试）。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .common import reserve_slot
from .domain import SlotOutcome

LOCK_TIMEOUT_MS = 3000


class PessimisticStrategy:
    name = "pessimistic"
    code = "V1"

    async def enroll(self, session: AsyncSession, student_id: int, section_id: int,
                     allow_waitlist: bool) -> SlotOutcome:
        async with session.begin():
            await session.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'"))
            return await reserve_slot(
                session, student_id=student_id, section_id=section_id,
                allow_waitlist=allow_waitlist, slot_taken=False,
            )
