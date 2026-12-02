"""四方案共享的收尾逻辑与审计写入（A 负责）。

锁顺序纪律（全组硬规则，docs/04 第 5 节）：先 sections，后 enrollments / waitlist_entries。
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..conflict import section_conflicts
from .domain import DomainError, SlotOutcome


async def write_audit(
    session: AsyncSession,
    *,
    actor_id: int,
    section_id: int,
    action: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    """写 audit_log。E 的统计（enrollment-series）按 ENROLL/PROMOTE 计数，
    C 的名单按 PROMOTE.after.enrollment_id 识别晋升来源，因此 after 字段需带上 id。"""
    await session.execute(
        text(
            "INSERT INTO audit_log (actor_id, section_id, action, before, after) "
            "VALUES (:a, :s, :act, CAST(:b AS jsonb), CAST(:af AS jsonb))"
        ),
        {
            "a": actor_id,
            "s": section_id,
            "act": action,
            "b": json.dumps(before, ensure_ascii=False) if before is not None else None,
            "af": json.dumps(after, ensure_ascii=False) if after is not None else None,
        },
    )


async def reserve_slot(
    session: AsyncSession,
    *,
    student_id: int,
    section_id: int,
    capacity: int,
    has_slot: bool,
    allow_waitlist: bool,
) -> SlotOutcome:
    """在【已持有 sections 行锁 / 已原子占坑】的事务内完成收尾。

    has_slot=True  → 重复检查 → 冲突检测 → INSERT enrollment + ENROLL 审计
    has_slot=False → 重复检查 → 入队（加 sections 行锁串行化 position）或 409 SECTION_FULL

    任何 DomainError 都会让调用方的 `async with session.begin()` 整体回滚，
    因此 V2/V3 先占的坑位会自动"自愈"。
    """
    dup = await session.execute(
        text(
            "SELECT 1 FROM enrollments "
            "WHERE student_id = :sid AND section_id = :sec AND status = 'ACTIVE'"
        ),
        {"sid": student_id, "sec": section_id},
    )
    if dup.first():
        raise DomainError("ALREADY_ENROLLED", "已选过该教学班", {"section_id": section_id})

    if has_slot:
        conflicts = await section_conflicts(session, student_id, section_id)
        if conflicts:
            raise DomainError(
                "TIME_CONFLICT",
                f"与已选课程《{conflicts[0]['with_course_name']}》时间冲突",
                {"conflicts": conflicts},
            )
        try:
            async with session.begin_nested():
                row = await session.execute(
                    text(
                        "INSERT INTO enrollments (student_id, section_id) "
                        "VALUES (:sid, :sec) RETURNING id, created_at"
                    ),
                    {"sid": student_id, "sec": section_id},
                )
                eid, created = row.one()
        except IntegrityError as exc:
            if "uq_enrollments_active" in str(exc.orig):
                raise DomainError("ALREADY_ENROLLED", "已选过该教学班", {"section_id": section_id}) from exc
            raise
        await write_audit(
            session, actor_id=student_id, section_id=section_id, action="ENROLL",
            after={"enrollment_id": eid, "student_id": student_id},
        )
        return SlotOutcome(kind="ENROLLED", enrollment_id=eid, enrolled_at=created)

    if not allow_waitlist:
        raise DomainError(
            "SECTION_FULL", "该教学班已满，可选择加入候选队列",
            {"section_id": section_id, "capacity": capacity},
        )

    dup_w = await session.execute(
        text(
            "SELECT 1 FROM waitlist_entries "
            "WHERE student_id = :sid AND section_id = :sec AND status = 'WAITING'"
        ),
        {"sid": student_id, "sec": section_id},
    )
    if dup_w.first():
        raise DomainError("ALREADY_ENROLLED", "已在该教学班的候选队列中", {"section_id": section_id})

    # position = MAX+1 是"读后写"，必须串行化。V3/V2 的满员分支此时并未持锁，
    # 50 并发同时算 MAX 会撞 uq_waitlist_position。V1 已持锁，重入无害。
    await session.execute(
        text("SELECT 1 FROM sections WHERE id = :sec FOR UPDATE"), {"sec": section_id}
    )
    try:
        async with session.begin_nested():
            row = await session.execute(
                text(
                    "INSERT INTO waitlist_entries (student_id, section_id, position) "
                    "SELECT :sid, :sec, COALESCE(MAX(position), 0) + 1 "
                    "FROM waitlist_entries WHERE section_id = :sec "
                    "RETURNING id, position, created_at"
                ),
                {"sid": student_id, "sec": section_id},
            )
            wid, pos, created = row.one()
    except IntegrityError as exc:
        # 两个索引名前缀相同，必须精确区分：
        #   uq_waitlist_active   → 本人已在队列（业务语义）
        #   uq_waitlist_position → 位次冲突，说明串行化失效，直接上抛暴露问题
        if "uq_waitlist_active" in str(exc.orig):
            raise DomainError("ALREADY_ENROLLED", "已在该教学班的候选队列中", {"section_id": section_id}) from exc
        raise

    # 返回"当前排在第几位"（与 C 的 /me/waitlist 口径一致：WAITING 中的名次）
    rank = (
        await session.execute(
            text(
                "SELECT count(*) FROM waitlist_entries "
                "WHERE section_id = :sec AND status = 'WAITING' AND position <= :pos"
            ),
            {"sec": section_id, "pos": pos},
        )
    ).scalar_one()
    return SlotOutcome(kind="WAITLISTED", waitlist_id=wid, position=rank, joined_at=created)
