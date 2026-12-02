"""课表冲突检测（A 负责）。

- `meetings_overlap` / `overlapping_meetings`：纯函数，无 IO
- `section_conflicts`：事务内查询"该生已选课程中与目标教学班时间重叠的段"

区间重叠：同一 weekday 且 n.start <= m.end AND m.start <= n.end。
相邻节次（1-2 与 3-4）不算冲突。
"""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def meetings_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a["weekday"] == b["weekday"]
        and a["start_period"] <= b["end_period"]
        and b["start_period"] <= a["end_period"]
    )


def overlapping_meetings(
    new_meetings: Iterable[dict[str, Any]],
    chosen_meetings: Iterable[dict[str, Any]],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    chosen = list(chosen_meetings)
    return [(n, m) for n in new_meetings for m in chosen if meetings_overlap(n, m)]


CONFLICT_SQL = text("""
    SELECT DISTINCT m1.weekday, m1.start_period, m1.end_period,
           c.name AS with_course_name
    FROM enrollments e
    JOIN section_meetings m1 ON m1.section_id = e.section_id
    JOIN section_meetings m2 ON m2.section_id = :target
    JOIN sections s1 ON s1.id = e.section_id
    JOIN courses  c  ON c.id  = s1.course_id
    WHERE e.student_id = :sid
      AND e.status = 'ACTIVE'
      AND e.section_id <> :target
      AND m1.weekday = m2.weekday
      AND m1.start_period <= m2.end_period
      AND m2.start_period <= m1.end_period
    ORDER BY m1.weekday, m1.start_period
""")


async def section_conflicts(
    session: AsyncSession, student_id: int, target_section_id: int
) -> list[dict[str, Any]]:
    """返回形如 docs/02 TIME_CONFLICT details.conflicts 的列表。

    选课流程在持有 sections 行锁（V1）或已原子占坑（V2/V3）后调用；
    冲突只取决于"本人"的已选集合，同一学生的并发写由 StudentWriter 限流 +
    uq_enrollments_active 兜底。
    """
    rows = await session.execute(CONFLICT_SQL, {"sid": student_id, "target": target_section_id})
    return [dict(r._mapping) for r in rows]
