"""V0 朴素实现（对照组，故意保留竞态窗口，docs/01 7.1）。

应用层"读 → 判断 → 写"，判断与计数 +1 之间不持锁。并发下多个事务同时通过
容量判断，超出部分在 UPDATE 时撞上 CHECK 约束（SQLSTATE 23514）整体回滚——
数据库约束替应用兜了底；去掉约束就是静默超卖。仅用于实验，生产禁用。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .common import reserve_slot
from .domain import DomainError, SlotOutcome


class NaiveStrategy:
    name = "naive"
    code = "V0"

    async def enroll(self, session: AsyncSession, student_id: int, section_id: int,
                     allow_waitlist: bool) -> SlotOutcome:
        async with session.begin():
            row = (
                await session.execute(
                    text("SELECT capacity, enrolled_count FROM sections WHERE id = :sec"),
                    {"sec": section_id},
                )
            ).one_or_none()
            if row is None:
                raise DomainError("NOT_FOUND", "教学班不存在")

            # ——竞态窗口：读到的 enrolled_count 可能已过期——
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
