"""退课 + 候选原子晋升；放弃候选（A 负责，docs/01 7.5）。

规则：
1. 减坑与晋升同一事务、同一 sections 行锁窗口内完成；
2. 锁顺序：sections → users（被晋升的学生）→ enrollments / waitlist_entries，
   与选课路径一致，避免死锁；对被晋升者加学生锁，与该生同时进行的选课互斥；
3. 队首候选者若与自己的已选课程时间冲突（入队后又选了别的课），
   标记 CANCELLED 并写 DROP_WAITLIST 审计（reason=TIME_CONFLICT_ON_PROMOTION），
   顺延给下一位，避免失效的队首把坑位卡死；退课本身不会因此失败；
4. 幂等：重复退课时记录已非 ACTIVE，返回 404。
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .conflict import section_conflicts
from .enrollment.common import lock_student, write_audit
from .enrollment.domain import DomainError


@dataclass(slots=True)
class DropOutcome:
    enrollment_id: int
    section_id: int
    promoted_student_id: int | None = None
    promoted_enrollment_id: int | None = None
    skipped: int = 0


async def drop_enrollment(session: AsyncSession, enrollment_id: int, student_id: int) -> DropOutcome:
    async with session.begin():
        section_id = (
            await session.execute(
                text("SELECT section_id FROM enrollments WHERE id = :eid AND student_id = :sid"),
                {"eid": enrollment_id, "sid": student_id},
            )
        ).scalar_one_or_none()
        if section_id is None:
            raise DomainError("NOT_FOUND", "选课记录不存在或已退课")

        # 锁顺序第一步：sections
        await session.execute(
            text("SELECT 1 FROM sections WHERE id = :sec FOR UPDATE"), {"sec": section_id}
        )
        status = (
            await session.execute(
                text("SELECT status FROM enrollments WHERE id = :eid FOR UPDATE"),
                {"eid": enrollment_id},
            )
        ).scalar_one()
        if status != "ACTIVE":
            raise DomainError("NOT_FOUND", "选课记录不存在或已退课")

        await session.execute(
            text("UPDATE enrollments SET status = 'DROPPED', dropped_at = now() WHERE id = :eid"),
            {"eid": enrollment_id},
        )
        await session.execute(
            text("UPDATE sections SET enrolled_count = enrolled_count - 1, version = version + 1 "
                 "WHERE id = :sec"),
            {"sec": section_id},
        )
        await write_audit(
            session, actor_id=student_id, section_id=section_id, action="DROP",
            before={"enrollment_id": enrollment_id, "status": "ACTIVE"},
            after={"enrollment_id": enrollment_id, "status": "DROPPED"},
        )

        outcome = DropOutcome(enrollment_id=enrollment_id, section_id=section_id)
        await _promote_head(session, section_id, outcome)
        return outcome


async def promote_waitlist(session: AsyncSession, section_id: int, limit: int) -> int:
    """已持有 sections 行锁。按队列顺序最多晋升 limit 人，返回实际晋升人数。"""
    promoted = 0
    while promoted < limit:
        outcome = DropOutcome(enrollment_id=0, section_id=section_id)
        await _promote_head(session, section_id, outcome)
        if outcome.promoted_student_id is None:
            break
        promoted += 1
    return promoted


async def _promote_head(session: AsyncSession, section_id: int, outcome: DropOutcome) -> None:
    """已持有 sections 行锁。从队首起找到第一位可晋升的候选者。"""
    while True:
        head = (
            await session.execute(
                text("""
                    SELECT id, student_id, position FROM waitlist_entries
                    WHERE section_id = :sec AND status = 'WAITING'
                    ORDER BY position LIMIT 1 FOR UPDATE
                """),
                {"sec": section_id},
            )
        ).one_or_none()
        if head is None:
            return

        # 与普通选课共用学生锁：锁顺序 sections（已持有）→ users，和选课路径一致
        await lock_student(session, head.student_id)
        if await section_conflicts(session, head.student_id, section_id):
            await _cancel(session, head, section_id, reason="TIME_CONFLICT_ON_PROMOTION")
            outcome.skipped += 1
            continue

        try:
            async with session.begin_nested():
                eid = (
                    await session.execute(
                        text("INSERT INTO enrollments (student_id, section_id) "
                             "VALUES (:sid, :sec) RETURNING id"),
                        {"sid": head.student_id, "sec": section_id},
                    )
                ).scalar_one()
        except IntegrityError:
            # 极端情况：候选者已另有 ACTIVE 记录（数据被外部改动）。跳过它，不卡住队列。
            await _cancel(session, head, section_id, reason="ALREADY_ENROLLED_ON_PROMOTION")
            outcome.skipped += 1
            continue

        await session.execute(
            text("UPDATE waitlist_entries SET status = 'PROMOTED' WHERE id = :wid"), {"wid": head.id}
        )
        await session.execute(
            text("UPDATE sections SET enrolled_count = enrolled_count + 1, version = version + 1 "
                 "WHERE id = :sec"),
            {"sec": section_id},
        )
        await write_audit(
            session, actor_id=head.student_id, section_id=section_id, action="PROMOTE",
            before={"waitlist_id": head.id, "position": head.position, "status": "WAITING"},
            after={"enrollment_id": eid, "student_id": head.student_id, "status": "ENROLLED"},
        )
        outcome.promoted_student_id = head.student_id
        outcome.promoted_enrollment_id = eid
        return


async def _cancel(session: AsyncSession, head, section_id: int, *, reason: str) -> None:
    await session.execute(
        text("UPDATE waitlist_entries SET status = 'CANCELLED' WHERE id = :wid"), {"wid": head.id}
    )
    await write_audit(
        session, actor_id=head.student_id, section_id=section_id, action="DROP_WAITLIST",
        before={"waitlist_id": head.id, "position": head.position, "status": "WAITING"},
        after={"status": "CANCELLED", "reason": reason},
    )


async def cancel_waitlist(session: AsyncSession, waitlist_id: int, student_id: int) -> None:
    """学生主动放弃候选位（不触发晋升）。已被晋升 → 409 ALREADY_ENROLLED。"""
    async with session.begin():
        row = (
            await session.execute(
                text("SELECT id, section_id, position, status FROM waitlist_entries "
                     "WHERE id = :wid AND student_id = :sid FOR UPDATE"),
                {"wid": waitlist_id, "sid": student_id},
            )
        ).one_or_none()
        if row is None or row.status == "CANCELLED":
            raise DomainError("NOT_FOUND", "候选记录不存在")
        if row.status == "PROMOTED":
            raise DomainError("ALREADY_ENROLLED", "该候选已晋升为正式选课，请到「我的课程」查看")
        await session.execute(
            text("UPDATE waitlist_entries SET status = 'CANCELLED' WHERE id = :wid"), {"wid": waitlist_id}
        )
        await write_audit(
            session, actor_id=student_id, section_id=row.section_id, action="DROP_WAITLIST",
            before={"waitlist_id": waitlist_id, "position": row.position, "status": "WAITING"},
            after={"status": "CANCELLED", "reason": "USER_CANCELLED"},
        )
