"""V3 原子条件更新（生产方案，docs/01 7.4）。

    UPDATE sections SET enrolled_count = enrolled_count + 1, version = version + 1
     WHERE id = :sec AND enrolled_count < capacity

命中时"判断 + 占坑"在同一行锁临界区内完成，锁持有到事务结束。
未命中（看起来已满）时本事务**没有**拿到行锁，因此交给 reserve_slot 加锁后重新判断：
期间若有人退课，会直接选上空出的名额，而不是错误地进入候补。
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
            taken = (
                await session.execute(
                    text("""
                        UPDATE sections
                           SET enrolled_count = enrolled_count + 1, version = version + 1
                         WHERE id = :sec AND enrolled_count < capacity
                     RETURNING id
                    """),
                    {"sec": section_id},
                )
            ).one_or_none() is not None
            return await reserve_slot(
                session, student_id=student_id, section_id=section_id,
                allow_waitlist=allow_waitlist, slot_taken=taken,
            )
