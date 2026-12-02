"""V3 原子条件更新（生产方案，docs/01 7.4）。

    UPDATE sections SET enrolled_count = enrolled_count + 1, version = version + 1
     WHERE id = :sec AND enrolled_count < capacity

PostgreSQL 在行锁上重评估 WHERE，"判断 + 占坑"在同一临界区；行锁持有到事务结束，
后续收尾（冲突检测、INSERT）都在锁内。rowcount=0 ⇒ 已满，确定性结果，不重试。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .common import reserve_slot
from .domain import DomainError, SlotOutcome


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
                     RETURNING capacity
                    """),
                    {"sec": section_id},
                )
            ).one_or_none()
            if row is not None:
                capacity, got_slot = row.capacity, True
            else:
                capacity = (
                    await session.execute(
                        text("SELECT capacity FROM sections WHERE id = :sec"), {"sec": section_id}
                    )
                ).scalar_one_or_none()
                if capacity is None:
                    raise DomainError("NOT_FOUND", "教学班不存在")
                got_slot = False

            return await reserve_slot(
                session, student_id=student_id, section_id=section_id,
                capacity=capacity, has_slot=got_slot, allow_waitlist=allow_waitlist,
            )
