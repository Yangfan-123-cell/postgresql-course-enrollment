"""V3 原子条件更新（生产方案，docs/01 7.4）。

    UPDATE sections SET enrolled_count = enrolled_count + 1, version = version + 1
     WHERE id = :sec AND enrolled_count < capacity

PostgreSQL 在行锁上重评估 WHERE，"判断 + 占坑"在同一临界区；行锁持有到事务结束，
后续收尾（冲突检测、INSERT）都在锁内。未占到名额时，在教学班锁内复查。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .common import reserve_slot
from .domain import SlotOutcome


class AtomicStrategy:
    name = "atomic"
    code = "V3"

    async def enroll(self, session: AsyncSession, student_id: int, section_id: int,
                     allow_waitlist: bool) -> SlotOutcome:
        async with session.begin():
            row = (
                await session.execute(
                    text("""
                        UPDATE sections
                           SET enrolled_count = enrolled_count + 1, version = version + 1
                         WHERE id = :sec AND enrolled_count < capacity
                     RETURNING id
                    """),
                    {"sec": section_id},
                )
            ).one_or_none()
            return await reserve_slot(
                session, student_id=student_id, section_id=section_id,
                has_slot=row is not None, allow_waitlist=allow_waitlist,
            )
