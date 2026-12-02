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
    FROM sections target
    JOIN section_meetings m2 ON m2.section_id = target.id
    JOIN enrollments e ON e.student_id = :sid AND e.status = 'ACTIVE' AND e.section_id <> target.id
    JOIN sections s1 ON s1.id = e.section_id AND s1.term = target.term   -- 只和同一学期比较
    JOIN section_meetings m1 ON m1.section_id = e.section_id
    JOIN courses c ON c.id = s1.course_id
    WHERE target.id = :target
      AND m1.weekday = m2.weekday
      AND m1.start_period <= m2.end_period
      AND m2.start_period <= m1.end_period
    ORDER BY m1.weekday, m1.start_period
""")


async def section_conflicts(
    session: AsyncSession, student_id: int, target_section_id: int
) -> list[dict[str, Any]]:
    """返回形如 docs/02 TIME_CONFLICT details.conflicts 的列表；只比较目标教学班所在学期。

    调用前必须已持有该学生的学生锁（common.lock_student），否则同一学生并发写
    不同教学班时，两边都可能读到"尚未选另一门"。
    """
    rows = await session.execute(CONFLICT_SQL, {"sid": student_id, "target": target_section_id})
    return [dict(r._mapping) for r in rows]
