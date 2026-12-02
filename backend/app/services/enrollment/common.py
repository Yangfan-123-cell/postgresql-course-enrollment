"""四方案共享的收尾逻辑、加锁原语与审计写入（A 负责）。

锁顺序纪律（全组硬规则，docs/04 第 5 节）：
    sections（目标教学班） → users（学生） → enrollments / waitlist_entries
选课、入队、退课晋升三条路径都按这个顺序加锁，因此不会互相死锁。

两把锁各自保护的不变量：
- sections 行锁：容量判断、计数修改、候补位次分配、退课晋升在同一临界区；
- 学生锁（lock_student）：同一学生的"冲突检查 + 写入"串行化，
  防止一个学生同时选上两门时间冲突的课（两个请求写的是不同的 sections 行，
  sections 锁挡不住，部分唯一索引也只约束同一教学班）。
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


async def lock_section(session: AsyncSession, section_id: int):
    """给教学班加行锁，并返回锁内读到的 (capacity, enrolled_count)；不存在返回 None。

    READ COMMITTED：锁释放后重读最新版本；
    REPEATABLE READ / SERIALIZABLE：若该行已被并发事务修改，直接报 40001（路由层转 409 请重试），
    不会基于旧快照做容量判断。
    """
    return (
        await session.execute(
            text("SELECT capacity, enrolled_count FROM sections WHERE id = :sec FOR UPDATE"),
            {"sec": section_id},
        )
    ).one_or_none()


async def lock_student(session: AsyncSession, student_id: int) -> None:
    """学生级串行化：对 users 行做一次不改变数据的更新（只写非键列）。

    为什么不用 SELECT ... FOR UPDATE：在 REPEATABLE READ 下，等待别人"仅加锁"后
    拿到锁不会报错，而本事务的快照仍是旧的，冲突检查依然看不到对方刚提交的选课。
    真正修改一次行版本后，RR/SERIALIZABLE 下后到的事务会得到 40001；
    RC 下后到者排队等锁，之后每条语句都用新快照，冲突检查能看到最新数据。
    只更新非键列 → 取的是 FOR NO KEY UPDATE 级别的锁，不阻塞其他表对 users 的外键检查。
    """
    await session.execute(
        text("UPDATE users SET major = major WHERE id = :sid"), {"sid": student_id}
    )


async def reserve_slot(
    session: AsyncSession,
    *,
    student_id: int,
    section_id: int,
    allow_waitlist: bool,
    slot_taken: bool = False,
    naive_snapshot: tuple[int, int] | None = None,
) -> SlotOutcome:
    """选课事务的公共收尾。调用方负责 `async with session.begin()`，任何异常整体回滚。

    slot_taken=True：调用方已原子占坑（V2 CAS 成功 / V3 条件更新命中），
        此时本事务已持有 sections 行锁，计数已 +1。
    slot_taken=False：在这里加 sections 行锁，并在锁内重新判断容量与队列——
        即使调用方之前（无锁时）看到的是"已满"，期间若有人退课空出名额，
        这里会直接选上，而不是错误地进入候补。
    naive_snapshot=(capacity, enrolled_count)：仅 V0 使用。不加任何锁、直接信任
        调用方读到的旧值，用来演示竞态（对照组）。
    """
    if naive_snapshot is not None:
        capacity, enrolled = naive_snapshot
        has_room, increment = enrolled < capacity, True
    elif slot_taken and not await _has_waiting(session, section_id):
        capacity, has_room, increment = None, True, False
    else:
        if slot_taken:
            # 原子占坑成功（已持有行锁），但队列里有人在等：把名额先还回去，
            # 走下面"锁内重判 + 按队列补位"的统一路径，新请求不能插队。
            await session.execute(
                text("UPDATE sections SET enrolled_count = enrolled_count - 1 WHERE id = :sec"),
                {"sec": section_id},
            )
        row = await lock_section(session, section_id)
        if row is None:
            raise DomainError("NOT_FOUND", "教学班不存在")
        capacity = row.capacity
        has_room, increment = row.enrolled_count < row.capacity, True
        if has_room:
            # 锁内仍有空位、队列却不空：只会发生在空位不是由退课产生时（例如管理员调大容量，
            # 退课路径会在同一把锁内晋升）。先按队列顺序补位，再看新请求还有没有名额，避免插队。
            has_room = await _fill_from_waitlist(session, section_id, row.capacity - row.enrolled_count)

    if naive_snapshot is None:
        await lock_student(session, student_id)

    dup = await session.execute(
        text(
            "SELECT 1 FROM enrollments "
            "WHERE student_id = :sid AND section_id = :sec AND status = 'ACTIVE'"
        ),
        {"sid": student_id, "sec": section_id},
    )
    if dup.first():
        raise DomainError("ALREADY_ENROLLED", "已选过该教学班", {"section_id": section_id})

    if has_room:
        conflicts = await section_conflicts(session, student_id, section_id)
        if conflicts:
            raise DomainError(
                "TIME_CONFLICT",
                f"与已选课程《{conflicts[0]['with_course_name']}》时间冲突",
                {"conflicts": conflicts},
            )
        try:
            async with session.begin_nested():
                eid, created = (
                    await session.execute(
                        text(
                            "INSERT INTO enrollments (student_id, section_id) "
                            "VALUES (:sid, :sec) RETURNING id, created_at"
                        ),
                        {"sid": student_id, "sec": section_id},
                    )
                ).one()
        except IntegrityError as exc:
            if "uq_enrollments_active" in str(exc.orig):
                raise DomainError("ALREADY_ENROLLED", "已选过该教学班", {"section_id": section_id}) from exc
            raise
        if increment:
            # V0 的超卖尝试会在这里撞上 ck_sections_count_bounds（23514）整体回滚
            await session.execute(
                text("UPDATE sections SET enrolled_count = enrolled_count + 1, "
                     "version = version + 1 WHERE id = :sec"),
                {"sec": section_id},
            )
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

    # 位次直接取 waitlist_entries 的 id 序列值，不再读 MAX(position)+1：
    # - 序列在任何隔离级别下都不会发重复值，避免 REPEATABLE READ 下旧快照算出相同位次；
    # - 我们在 sections 行锁内取号，同一教学班的取号顺序 = 加锁顺序，排队先后不变；
    # - position 只作排序键，"第几位"由 WAITING 中 position 更小者的数量算出（与 /me/waitlist 一致）。
    for attempt in range(2):
        try:
            async with session.begin_nested():
                wid, pos, created = (
                    await session.execute(
                        text(
                            "WITH n AS (SELECT nextval(pg_get_serial_sequence('waitlist_entries', 'id')) AS v) "
                            "INSERT INTO waitlist_entries (id, student_id, section_id, position) "
                            "SELECT v, :sid, :sec, v FROM n "
                            "RETURNING id, position, created_at"
                        ),
                        {"sid": student_id, "sec": section_id},
                    )
                ).one()
            break
        except IntegrityError as exc:
            msg = str(exc.orig)
            if "uq_waitlist_active" in msg:
                raise DomainError("ALREADY_ENROLLED", "已在该教学班的候选队列中",
                                  {"section_id": section_id}) from exc
            if attempt == 0 and ("uq_waitlist_position" in msg or "waitlist_entries_pkey" in msg):
                # 表里有不是经由本路径写入的行（手写 SQL / 导入数据），其 id 或 position
                # 超过了序列当前值。把序列推过两者的最大值后重试一次。
                await session.execute(text(
                    "SELECT setval(pg_get_serial_sequence('waitlist_entries', 'id'), "
                    "GREATEST((SELECT COALESCE(max(id), 0) FROM waitlist_entries), "
                    "         (SELECT COALESCE(max(position), 0) FROM waitlist_entries)))"
                ))
                continue
            raise

    rank = await waitlist_rank(session, section_id, pos)
    return SlotOutcome(kind="WAITLISTED", waitlist_id=wid, position=rank, joined_at=created)


async def _has_waiting(session: AsyncSession, section_id: int) -> bool:
    return (
        await session.execute(
            text("SELECT EXISTS (SELECT 1 FROM waitlist_entries "
                 "WHERE section_id = :sec AND status = 'WAITING')"),
            {"sec": section_id},
        )
    ).scalar_one()


async def _fill_from_waitlist(session: AsyncSession, section_id: int, free: int) -> bool:
    """已持有 sections 行锁。按队列顺序最多晋升 free 人，返回是否还剩空位给新请求。"""
    if not await _has_waiting(session, section_id):
        return True
    from ..promotion import promote_waitlist  # 延迟导入：promotion 依赖本模块

    promoted = await promote_waitlist(session, section_id, limit=free)
    return promoted < free


async def waitlist_rank(session: AsyncSession, section_id: int, position: int) -> int:
    """当前排第几位（只数 WAITING）。与 C 的 /me/waitlist 口径一致。"""
    return (
        await session.execute(
            text(
                "SELECT count(*) FROM waitlist_entries "
                "WHERE section_id = :sec AND status = 'WAITING' AND position <= :pos"
            ),
            {"sec": section_id, "pos": position},
        )
    ).scalar_one()
