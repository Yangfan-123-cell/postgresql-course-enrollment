"""V2 乐观锁：version CAS + 指数退避重试（docs/01 7.3）。

只有一个事务能 CAS 成功，其余 rowcount=0 后整体重试；热点行上重试上限会被打穿，
返回 409 OPTIMISTIC_CONFLICT —— 这是"重试风暴"的反例数据。
"""
from __future__ import annotations

import asyncio
import random

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .common import reserve_slot
from .domain import DomainError, SlotOutcome

MAX_RETRIES = 3
BASE_DELAY_S = 0.005


class _CasConflict(Exception):
    """内部信号：CAS 失败，事务已随 with 块回滚，需要整体重试。"""


class OptimisticStrategy:
    name = "optimistic"
    code = "V2"

    async def enroll(self, session: AsyncSession, student_id: int, section_id: int,
                     allow_waitlist: bool) -> SlotOutcome:
        for attempt in range(MAX_RETRIES):
            if attempt:
                await asyncio.sleep(BASE_DELAY_S * 2 ** (attempt - 1) * (0.5 + random.random()))
            try:
                return await self._attempt(session, student_id, section_id, allow_waitlist)
            except _CasConflict:
                continue
        raise DomainError(
            "OPTIMISTIC_CONFLICT", "选课冲突，请稍后重试（乐观锁重试耗尽）",
            {"section_id": section_id, "retries": MAX_RETRIES},
        )

    async def _attempt(self, session: AsyncSession, student_id: int, section_id: int,
                       allow_waitlist: bool) -> SlotOutcome:
        async with session.begin():
            row = (
                await session.execute(
                    text("SELECT capacity, enrolled_count, version FROM sections WHERE id = :sec"),
                    {"sec": section_id},
                )
            ).one_or_none()
            if row is None:
                raise DomainError("NOT_FOUND", "教学班不存在")

            if row.enrolled_count >= row.capacity:
                # 无锁读到"已满"：交给 reserve_slot 加锁后重新判断（期间可能有人退课）。
                # 已满是确定性结果，不当作冲突重试。
                return await reserve_slot(
                    session, student_id=student_id, section_id=section_id,
                    allow_waitlist=allow_waitlist, slot_taken=False,
                )

            cas = await session.execute(
                text("UPDATE sections SET enrolled_count = enrolled_count + 1, version = version + 1 "
                     "WHERE id = :sec AND version = :v AND enrolled_count < capacity"),
                {"sec": section_id, "v": row.version},
            )
            if cas.rowcount == 0:
                raise _CasConflict()

            return await reserve_slot(
                session, student_id=student_id, section_id=section_id,
                allow_waitlist=allow_waitlist, slot_taken=True,
            )
