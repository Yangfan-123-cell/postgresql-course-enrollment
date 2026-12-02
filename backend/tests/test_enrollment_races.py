"""PR #4 复审要求的竞态回归测试（A 负责）。

每个用例都用确定性的交错点重现问题，而不是靠多跑几次碰运气：
- `intercept`：在会话执行到某条 SQL 之前插入一段动作（例如另一个事务先提交退课）；
- `Rendezvous`：让两个事务都停在同一条 SQL 之前，确认它们确实"同时"越过了前面的检查。
  修复后，后一个事务会被学生锁挡在检查之前，汇合点等待超时后各自继续，不会死锁。
"""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services.enrollment import STRATEGIES, DomainError
from app.services.promotion import drop_enrollment
from test_enrollment import SAFE, Env, enroll_one, env, needs_db  # noqa: F401  (env 是 fixture)

RR = "REPEATABLE READ"


def run(env: Env, coro_factory, isolation: str | None = None):
    async def runner():
        engine = env.engine()
        if isolation:
            engine = engine.execution_options(isolation_level=isolation)
        Session = async_sessionmaker(engine, expire_on_commit=False)
        try:
            return await coro_factory(Session)
        finally:
            await engine.dispose()
    return asyncio.run(runner())


def intercept(session, markers: tuple[str, ...], hook):
    """会话第一次执行包含全部 markers 的 SQL 之前，先 await hook()。"""
    original = session.execute
    fired = False

    async def execute(statement, *args, **kwargs):
        nonlocal fired
        sql = str(statement)
        if not fired and all(m in sql for m in markers):
            fired = True
            await hook()
        return await original(statement, *args, **kwargs)

    session.execute = execute
    return session


class Rendezvous:
    """两方汇合；任何一方最多等 timeout 秒（修复后另一方被锁挡住，不能无限等）。"""

    def __init__(self, parties: int = 2, timeout: float = 1.0):
        self.parties, self.timeout, self.arrived = parties, timeout, 0
        self.event = asyncio.Event()

    async def wait(self):
        self.arrived += 1
        if self.arrived >= self.parties:
            self.event.set()
        try:
            await asyncio.wait_for(self.event.wait(), self.timeout)
        except TimeoutError:
            pass


async def active_sections(env: Env, student_id: int) -> list[int]:
    rows = await env.sql(
        "SELECT section_id FROM enrollments WHERE student_id = $1 AND status = 'ACTIVE' "
        "ORDER BY section_id", student_id,
    )
    return [r["section_id"] for r in rows]


async def assert_reconciled(env: Env):
    rows = await env.sql("""
        SELECT s.id FROM sections s
        LEFT JOIN enrollments e ON e.section_id = s.id AND e.status = 'ACTIVE'
        WHERE $1::int = 1
        GROUP BY s.id, s.enrolled_count, s.capacity
        HAVING s.enrolled_count <> count(e.id) OR s.enrolled_count > s.capacity
    """, 1)
    assert rows == [], f"计数与记录不一致: {rows}"


# ---------------------------------------------------------------- [P1] 同一学生跨班并发

@needs_db
@pytest.mark.parametrize("isolation", [None, RR], ids=["RC", "RR"])
@pytest.mark.parametrize("code", SAFE)
def test_same_student_conflicting_sections_at_most_one(env, code, isolation):
    """同一学生同时选两门时间冲突的课：最多成功一门。"""
    students, a = asyncio.run(env.seed(1, capacity=10))
    b = asyncio.run(env.add_conflicting_section())
    strategy = STRATEGIES[code]

    async def body(Session):
        meet = Rendezvous()

        async def attempt(section_id):
            async with Session() as s:
                intercept(s, ("INSERT INTO enrollments",), meet.wait)
                try:
                    return await strategy.enroll(s, students[0], section_id, True)
                except Exception as exc:  # noqa: BLE001
                    return exc

        return await asyncio.gather(attempt(a), attempt(b))

    results = run(env, body, isolation)
    assert len(asyncio.run(active_sections(env, students[0]))) <= 1, results
    losers = [r for r in results if isinstance(r, Exception)]
    assert len(losers) == 1, results
    # RC 下后到者看到最新数据 → 时间冲突；RR 下快照陈旧 → 写冲突 40001（路由层转 409 请重试）
    loser = losers[0]
    if isinstance(loser, DomainError):
        assert loser.code == "TIME_CONFLICT", loser
    else:
        assert getattr(getattr(loser, "orig", None), "sqlstate", None) == "40001", loser
        assert isolation == RR
    asyncio.run(assert_reconciled(env))


@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_promotion_and_enroll_same_student_at_most_one(env, code):
    """X 在 A 班候补；Y 退 A 班（触发晋升 X）与 X 选冲突的 B 班同时发生：X 最多占一门。"""
    students, a = asyncio.run(env.seed(2, capacity=1))
    b = asyncio.run(env.add_conflicting_section())
    y, x = students
    strategy = STRATEGIES[code]

    async def body(Session):
        seat = await enroll_one(Session, strategy, y, a)
        assert (await enroll_one(Session, strategy, x, a)).kind == "WAITLISTED"
        meet = Rendezvous()

        async def drop():
            async with Session() as s:
                intercept(s, ("INSERT INTO enrollments",), meet.wait)
                return await drop_enrollment(s, seat.enrollment_id, y)

        async def enroll_b():
            async with Session() as s:
                intercept(s, ("INSERT INTO enrollments",), meet.wait)
                try:
                    return await strategy.enroll(s, x, b, True)
                except Exception as exc:  # noqa: BLE001
                    return exc

        return await asyncio.gather(drop(), enroll_b())

    dropped, enrolled_b = run(env, body)
    mine = asyncio.run(active_sections(env, x))
    assert len(mine) == 1, (mine, dropped, enrolled_b)
    if mine == [a]:   # 晋升先赢 → 选 B 必须因冲突失败
        assert getattr(enrolled_b, "code", None) == "TIME_CONFLICT", enrolled_b
    else:             # 选 B 先赢 → 晋升时跳过 X（冲突取消），A 班空出
        assert dropped.promoted_student_id is None and dropped.skipped == 1
    asyncio.run(assert_reconciled(env))


# ---------------------------------------------------------------- [P1] 满员入队与退课交错

@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_full_request_interleaved_with_drop_takes_freed_seat(env, code):
    """满员判断之后、入队之前有人退课：必须拿到空出的名额，不能出现"有空位 + 有人候补"。"""
    students, sec = asyncio.run(env.seed(2, capacity=1))
    holder, late = students
    strategy = STRATEGIES[code]

    async def body(Session):
        seat = await enroll_one(Session, strategy, holder, sec)

        async def drop_now():
            async with Session() as other:
                await drop_enrollment(other, seat.enrollment_id, holder)

        async with Session() as s:
            # 在本事务第一次给 sections 加 FOR UPDATE 之前，让退课先提交
            intercept(s, ("FROM sections", "FOR UPDATE"), drop_now)
            return await strategy.enroll(s, late, sec, True)

    outcome = run(env, body)
    assert outcome.kind == "ENROLLED", outcome
    waiting = asyncio.run(env.sql(
        "SELECT count(*) AS n FROM waitlist_entries WHERE section_id = $1 AND status = 'WAITING'", sec))
    assert waiting[0]["n"] == 0
    assert asyncio.run(env.counts(sec)) == (1, 1)


@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_new_request_does_not_jump_waitlist_after_capacity_increase(env, code):
    """满员 + 2 人候补时管理员把容量从 1 调到 2：新请求要先让队首补位，自己进候补，不能插队。"""
    students, sec = asyncio.run(env.seed(4, capacity=1))
    holder, w1, w2, newcomer = students
    strategy = STRATEGIES[code]

    async def body(Session):
        await enroll_one(Session, strategy, holder, sec)
        await enroll_one(Session, strategy, w1, sec)
        await enroll_one(Session, strategy, w2, sec)
        await env.sql("UPDATE sections SET capacity = 2 WHERE id = 1")  # 模拟 C 的 PATCH 调容量
        return await enroll_one(Session, strategy, newcomer, sec)

    outcome = run(env, body)
    assert outcome.kind == "WAITLISTED" and outcome.position == 2, outcome  # w2 第 1，新人第 2
    assert asyncio.run(active_sections(env, w1)) == [sec]
    assert asyncio.run(env.counts(sec)) == (2, 2)


# ---------------------------------------------------------------- [P2] 冲突检测限定学期

@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_same_timeslot_in_different_terms_is_not_a_conflict(env, code):
    students, fall = asyncio.run(env.seed(1, capacity=5))
    asyncio.run(env.sql("""
        INSERT INTO courses (code, name, credits, dept) VALUES ('CS302', '编译原理', 4, '计算机');
        INSERT INTO sections (course_id, term, teacher, capacity) VALUES (2, '2027-SPRING', '钱老师', 5);
        INSERT INTO section_meetings (section_id, weekday, start_period, end_period) VALUES (2, 1, 1, 2);
    """))
    spring = 2
    strategy = STRATEGIES[code]

    async def body(Session):
        return (await enroll_one(Session, strategy, students[0], fall),
                await enroll_one(Session, strategy, students[0], spring))

    first, second = run(env, body)
    assert first.kind == second.kind == "ENROLLED"
    assert asyncio.run(active_sections(env, students[0])) == [fall, spring]


@needs_db
def test_promotion_ignores_other_term_enrollment(env):
    """候补者在别的学期有同时段课程，不应在晋升时被当成冲突取消。"""
    students, fall = asyncio.run(env.seed(2, capacity=1))
    asyncio.run(env.sql("""
        INSERT INTO courses (code, name, credits, dept) VALUES ('CS302', '编译原理', 4, '计算机');
        INSERT INTO sections (course_id, term, teacher, capacity) VALUES (2, '2027-SPRING', '钱老师', 5);
        INSERT INTO section_meetings (section_id, weekday, start_period, end_period) VALUES (2, 1, 1, 2);
    """))
    y, x = students
    strategy = STRATEGIES["V3"]

    async def body(Session):
        seat = await enroll_one(Session, strategy, y, fall)
        await enroll_one(Session, strategy, x, fall)      # 候补
        await enroll_one(Session, strategy, x, 2)         # 下学期同时段
        async with Session() as s:
            return await drop_enrollment(s, seat.enrollment_id, y)

    outcome = run(env, body)
    assert outcome.promoted_student_id == x and outcome.skipped == 0


# ---------------------------------------------------------------- [P2] 高隔离级别并发入队

@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_concurrent_enqueue_under_repeatable_read(env, code):
    """RR 下 30 人同时进入同一满班的候补：不得出现位次唯一约束冲突（原来返回 500）。"""
    students, sec = asyncio.run(env.seed(31, capacity=1))
    strategy = STRATEGIES[code]

    async def body(Session):
        await enroll_one(Session, strategy, students[0], sec)

        async def one(sid):
            try:
                return await enroll_one(Session, strategy, sid, sec)
            except Exception as exc:  # noqa: BLE001
                return exc

        return await asyncio.gather(*[one(s) for s in students[1:]])

    results = run(env, body, RR)
    unexpected = [r for r in results if isinstance(r, Exception)]
    assert unexpected == [], unexpected[:3]
    assert all(r.kind == "WAITLISTED" for r in results)
    positions = asyncio.run(env.sql(
        "SELECT position FROM waitlist_entries WHERE section_id = $1 ORDER BY position", sec))
    assert len({p["position"] for p in positions}) == 30
    asyncio.run(assert_reconciled(env))


@needs_db
def test_enqueue_after_rows_written_outside_the_api(env):
    """手写 SQL 插入过位次较大的候补行后，经由 API 路径入队仍能成功且排在其后。"""
    students, sec = asyncio.run(env.seed(3, capacity=1))
    asyncio.run(env.sql(
        "INSERT INTO waitlist_entries (student_id, section_id, position) VALUES (2, 1, 5)"))
    strategy = STRATEGIES["V3"]

    async def body(Session):
        await enroll_one(Session, strategy, students[0], sec)
        return await enroll_one(Session, strategy, students[2], sec)

    outcome = run(env, body)
    assert outcome.kind == "WAITLISTED" and outcome.position == 2, outcome
