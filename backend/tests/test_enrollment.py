"""A 的测试：四方案并发正确性 + 晋升 + 冲突 + HTTP 契约（A 负责）。

- 使用真实的 sql/01_schema.sql（含 ENUM、CHECK、部分唯一索引），每个测试一个独立 schema；
- 与 test_postgres_routes.py 一致：同步测试 + asyncio.run，不额外引入 pytest-asyncio；
- 未设置 TEST_DATABASE_URL 时只运行纯函数测试。
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import main
from app.core.config import Settings
from app.core.security import sign_token
from app.routers.enrollments import retryable
from app.services import promotion
from app.services.conflict import meetings_overlap, overlapping_meetings
from app.services.enrollment import (
    STRATEGIES, DomainError, atomic, common, get_strategy, normalize, optimistic,
)
from app.services.promotion import cancel_waitlist, drop_enrollment

ROOT = Path(__file__).resolve().parents[2]
SECRET = "enrollment-core-test-secret-at-least-32-bytes"
DB_URL = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB_URL, reason="Set TEST_DATABASE_URL to run PostgreSQL tests")


# ---------------------------------------------------------------- 纯函数

def m(wd, s, e):
    return {"weekday": wd, "start_period": s, "end_period": e}


@pytest.mark.parametrize("a,b,expected", [
    (m(1, 1, 2), m(1, 2, 3), True),
    (m(1, 1, 2), m(1, 3, 4), False),   # 相邻节次不冲突（最易写错的边界）
    (m(1, 1, 4), m(2, 1, 4), False),   # 不同星期
    (m(1, 1, 6), m(1, 3, 4), True),    # 包含
    (m(3, 5, 5), m(3, 5, 5), True),    # 单节自身
    (m(5, 1, 2), m(5, 2, 4), True),    # 共享边界节
])
def test_meetings_overlap(a, b, expected):
    assert meetings_overlap(a, b) is expected
    assert meetings_overlap(b, a) is expected


def test_overlapping_meetings_pairs():
    pairs = overlapping_meetings([m(1, 1, 2), m(3, 3, 4)], [m(1, 2, 3), m(4, 1, 2)])
    assert pairs == [(m(1, 1, 2), m(1, 2, 3))]


def test_strategy_names():
    assert sorted(STRATEGIES) == ["V0", "V1", "V2", "V3"]
    assert normalize("atomic") == normalize("v3") == "V3"
    assert normalize("pessimistic") == "V1"
    assert normalize("bogus") is None
    assert get_strategy(None).code in STRATEGIES


# ---------------------------------------------------------------- 数据库夹具

class Env:
    """一个独立 schema 的数据库环境。"""

    def __init__(self):
        self.schema = f"enroll_test_{uuid4().hex}"
        self.driver_url = DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

    def engine(self, pool_size=60):
        return create_async_engine(
            DB_URL, pool_size=pool_size, max_overflow=10,
            connect_args={"server_settings": {"search_path": self.schema}},
        )

    async def sql(self, statement: str, *args):
        conn = await asyncpg.connect(self.driver_url, server_settings={"search_path": self.schema})
        try:
            if args:
                return await conn.fetch(statement, *args)
            return await conn.execute(statement)
        finally:
            await conn.close()

    async def setup(self):
        conn = await asyncpg.connect(self.driver_url)
        try:
            await conn.execute(f'CREATE SCHEMA "{self.schema}"')
            await conn.execute(f'SET search_path TO "{self.schema}"')
            await conn.execute((ROOT / "sql" / "01_schema.sql").read_text(encoding="utf-8"))
        finally:
            await conn.close()

    async def teardown(self):
        conn = await asyncpg.connect(self.driver_url)
        try:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
        finally:
            await conn.close()

    async def seed(self, students: int, capacity: int) -> tuple[list[int], int]:
        """N 个学生 + 1 门课 1 个教学班（周一 1-2 节）。返回 (学生 id 列表, section_id)。"""
        await self.sql(f"""
            INSERT INTO users (student_no, name, password_hash)
            SELECT 'S' || lpad(g::text, 4, '0'), '学生' || g, 'x' FROM generate_series(1, {students}) g;
            INSERT INTO users (student_no, name, password_hash, role) VALUES ('admin', '管理员', 'x', 'admin');
            INSERT INTO courses (code, name, credits, dept) VALUES ('CS301', '操作系统', 4, '计算机');
            INSERT INTO sections (course_id, term, teacher, capacity) VALUES (1, '2026-FALL', '赵老师', {capacity});
            INSERT INTO section_meetings (section_id, weekday, start_period, end_period) VALUES (1, 1, 1, 2);
            UPDATE system_config SET value = 'true' WHERE key = 'selection_open';
        """)
        return list(range(1, students + 1)), 1

    async def add_conflicting_section(self) -> int:
        """再开一个与 section 1 时间重叠（周一 1-2 节）的教学班，返回其 id。"""
        await self.sql("""
            INSERT INTO courses (code, name, credits, dept) VALUES ('MA101', '高等数学', 4, '数学');
            INSERT INTO sections (course_id, term, teacher, capacity) VALUES (2, '2026-FALL', '王老师', 30);
            INSERT INTO section_meetings (section_id, weekday, start_period, end_period) VALUES (2, 1, 1, 2);
        """)
        return 2

    async def counts(self, section_id: int = 1) -> tuple[int, int]:
        rows = await self.sql(
            "SELECT s.enrolled_count, (SELECT count(*) FROM enrollments e "
            "WHERE e.section_id = s.id AND e.status = 'ACTIVE') AS actual "
            "FROM sections s WHERE s.id = $1", section_id,
        )
        return rows[0]["enrolled_count"], rows[0]["actual"]


@pytest.fixture
def env():
    e = Env()
    asyncio.run(e.setup())
    try:
        yield e
    finally:
        asyncio.run(e.teardown())


def run_with_sessions(env: Env, coro_factory):
    """在一个事件循环里创建 engine、执行、销毁（engine 不跨事件循环复用）。"""
    async def runner():
        engine = env.engine()
        Session = async_sessionmaker(engine, expire_on_commit=False)
        try:
            return await coro_factory(Session)
        finally:
            await engine.dispose()
    return asyncio.run(runner())


async def enroll_one(Session, strategy, student_id, section_id=1, allow_waitlist=True):
    async with Session() as s:
        return await strategy.enroll(s, student_id, section_id, allow_waitlist)


SAFE = ["V1", "V2", "V3"]


# ---------------------------------------------------------------- 四方案并发

@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_no_oversell_under_concurrency(env, code):
    students, sec = asyncio.run(env.seed(50, capacity=3))
    strategy = STRATEGIES[code]

    async def body(Session):
        async def one(sid):
            return await enroll_one(Session, strategy, sid)
        return await asyncio.gather(*[one(s) for s in students], return_exceptions=True)

    results = run_with_sessions(env, body)
    ok = [r for r in results if getattr(r, "kind", None) == "ENROLLED"]
    waiting = [r for r in results if getattr(r, "kind", None) == "WAITLISTED"]
    errors = [r for r in results if isinstance(r, BaseException)]

    assert len(ok) == 3, f"[{code}] 应恰好 3 人成功，实际 {len(ok)}；errors={errors[:3]}"
    if code == "V2":
        # 已知错误形态：热点行重试被打穿（docs/01 7.3）。正确性不受影响。
        assert {getattr(e, "code", None) for e in errors} <= {"OPTIMISTIC_CONFLICT"}, errors[:3]
    else:
        assert not errors, f"[{code}] 不应出现异常: {errors[:3]}"
        assert len(waiting) == 47
    assert len(ok) + len(waiting) + len(errors) == 50
    # 候补位次唯一且连续（验证入队串行化）
    assert sorted(w.position for w in waiting) == list(range(1, len(waiting) + 1))
    assert asyncio.run(env.counts(sec)) == (3, 3)


@needs_db
def test_naive_race_is_caught_by_check_constraint(env):
    """V0 对照组：应用层判断失效，但 CHECK 约束保证库里不超卖、计数无漂移。"""
    students, sec = asyncio.run(env.seed(50, capacity=3))
    strategy = STRATEGIES["V0"]

    async def body(Session):
        return await asyncio.gather(
            *[enroll_one(Session, strategy, s) for s in students], return_exceptions=True,
        )

    results = run_with_sessions(env, body)
    blocked = [r for r in results if getattr(getattr(r, "orig", None), "sqlstate", None) == "23514"]
    count, actual = asyncio.run(env.counts(sec))
    assert count == actual <= 3
    # 记录错误形态而非强断言：通常 40+ 次超卖尝试被 CHECK 拦下（调度相关）
    print(f"\nV0: enrolled={count}, check_violations={len(blocked)}")


# ---------------------------------------------------------------- 业务规则

@needs_db
def test_concurrent_enrollments_cannot_create_a_schedule_conflict(env, monkeypatch):
    students, first = asyncio.run(env.seed(1, capacity=5))
    other = asyncio.run(env.add_conflicting_section())
    original_lock = common.lock_student_schedule

    async def body(Session):
        ready = asyncio.Barrier(2)

        async def synchronize_schedule_writes(session, student_id):
            await ready.wait()
            await original_lock(session, student_id)

        monkeypatch.setattr(common, "lock_student_schedule", synchronize_schedule_writes)
        return await asyncio.wait_for(asyncio.gather(
            enroll_one(Session, STRATEGIES["V3"], students[0], first),
            enroll_one(Session, STRATEGIES["V3"], students[0], other),
            return_exceptions=True,
        ), timeout=10)

    results = run_with_sessions(env, body)
    assert sum(getattr(r, "kind", None) == "ENROLLED" for r in results) == 1
    assert [r.code for r in results if isinstance(r, DomainError)] == ["TIME_CONFLICT"]
    counts = [asyncio.run(env.counts(section_id)) for section_id in (first, other)]
    assert sorted(counts) == [(0, 0), (1, 1)]


@needs_db
def test_promotion_and_direct_enrollment_share_the_schedule_lock(env, monkeypatch):
    students, first = asyncio.run(env.seed(2, capacity=1))
    other = asyncio.run(env.add_conflicting_section())
    strategy = STRATEGIES["V3"]
    original_lock = common.lock_student_schedule

    async def body(Session):
        holder = await enroll_one(Session, strategy, students[0], first)
        queued = await enroll_one(Session, strategy, students[1], first)
        assert queued.kind == "WAITLISTED"
        ready = asyncio.Barrier(2)

        async def synchronize_schedule_writes(session, student_id):
            await ready.wait()
            await original_lock(session, student_id)

        async def drop_holder():
            async with Session() as session:
                return await drop_enrollment(session, holder.enrollment_id, students[0])

        monkeypatch.setattr(common, "lock_student_schedule", synchronize_schedule_writes)
        monkeypatch.setattr(promotion, "lock_student_schedule", synchronize_schedule_writes)
        return await asyncio.wait_for(asyncio.gather(
            drop_holder(), enroll_one(Session, strategy, students[1], other),
            return_exceptions=True,
        ), timeout=10)

    dropped, direct = run_with_sessions(env, body)
    assert not isinstance(dropped, BaseException), dropped
    if dropped.promoted_student_id == students[1]:
        assert isinstance(direct, DomainError) and direct.code == "TIME_CONFLICT"
    else:
        assert dropped.skipped == 1 and direct.kind == "ENROLLED"
    counts = [asyncio.run(env.counts(section_id)) for section_id in (first, other)]
    assert sorted(counts) == [(0, 0), (1, 1)]


@needs_db
@pytest.mark.parametrize("code,strategy_module", [("V2", optimistic), ("V3", atomic)])
def test_recheck_capacity_if_drop_commits_before_waitlist_lock(env, monkeypatch, code, strategy_module):
    students, section_id = asyncio.run(env.seed(2, capacity=1))
    original_reserve = strategy_module.reserve_slot
    strategy = STRATEGIES[code]

    async def body(Session):
        first = await enroll_one(Session, strategy, students[0], section_id)

        async def drop_after_full_check(session, **kwargs):
            assert kwargs["has_slot"] is False
            async with Session() as drop_session:
                await drop_enrollment(drop_session, first.enrollment_id, students[0])
            return await original_reserve(session, **kwargs)

        monkeypatch.setattr(strategy_module, "reserve_slot", drop_after_full_check)
        return await asyncio.wait_for(
            enroll_one(Session, strategy, students[1], section_id), timeout=10,
        )

    outcome = run_with_sessions(env, body)
    assert outcome.kind == "ENROLLED"
    assert asyncio.run(env.counts(section_id)) == (1, 1)


@needs_db
def test_waitlist_position_collision_requires_fresh_snapshot(env):
    students, section_id = asyncio.run(env.seed(3, capacity=1))
    strategy = STRATEGIES["V3"]

    async def body(Session):
        await enroll_one(Session, strategy, students[0], section_id)
        async with Session() as stale:
            with pytest.raises(DBAPIError) as failure:
                async with stale.begin():
                    await stale.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                    await stale.execute(text("SELECT id FROM sections WHERE id = :id"), {"id": section_id})
                    first = await enroll_one(Session, strategy, students[1], section_id)
                    assert first.position == 1
                    await common.reserve_slot(
                        stale, student_id=students[2], section_id=section_id,
                        has_slot=False, allow_waitlist=True,
                    )
            assert failure.value.orig.sqlstate == "40001"
            mapped = retryable(failure.value)
            assert mapped is not None and mapped.status == 409
        return await enroll_one(Session, strategy, students[2], section_id)

    assert run_with_sessions(env, body).position == 2


@needs_db
def test_schedule_conflict_check_ignores_previous_terms(env):
    students, first = asyncio.run(env.seed(2, capacity=1))
    other = asyncio.run(env.add_conflicting_section())
    asyncio.run(env.sql("UPDATE sections SET term = '2027-SPRING', capacity = 1 WHERE id = 2"))
    strategy = STRATEGIES["V3"]

    async def body(Session):
        await enroll_one(Session, strategy, students[0], first)
        holder = await enroll_one(Session, strategy, students[1], other)
        queued = await enroll_one(Session, strategy, students[0], other)
        assert queued.kind == "WAITLISTED"
        async with Session() as session:
            promoted = await drop_enrollment(session, holder.enrollment_id, students[1])
        return promoted.promoted_student_id

    assert run_with_sessions(env, body) == students[0]
    assert asyncio.run(env.counts(first)) == (1, 1)
    assert asyncio.run(env.counts(other)) == (1, 1)


@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_duplicate_and_time_conflict(env, code):
    students, sec = asyncio.run(env.seed(2, capacity=5))
    other = asyncio.run(env.add_conflicting_section())
    strategy = STRATEGIES[code]

    async def body(Session):
        first = await enroll_one(Session, strategy, students[0])
        with pytest.raises(DomainError) as dup:
            await enroll_one(Session, strategy, students[0])
        with pytest.raises(DomainError) as clash:
            await enroll_one(Session, strategy, students[0], section_id=other)
        return first, dup.value, clash.value

    first, dup, clash = run_with_sessions(env, body)
    assert first.kind == "ENROLLED"
    assert dup.code == "ALREADY_ENROLLED" and dup.http_status == 409
    assert clash.code == "TIME_CONFLICT"
    assert clash.details["conflicts"][0]["with_course_name"] == "操作系统"
    # 冲突请求在 V2/V3 中已先占坑，回滚后计数必须自愈
    assert asyncio.run(env.counts(other)) == (0, 0)
    assert asyncio.run(env.counts(sec)) == (1, 1)


@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_full_without_waitlist_and_enroll_audit(env, code):
    students, sec = asyncio.run(env.seed(2, capacity=1))
    strategy = STRATEGIES[code]

    async def body(Session):
        await enroll_one(Session, strategy, students[0])
        with pytest.raises(DomainError) as full:
            await enroll_one(Session, strategy, students[1], allow_waitlist=False)
        return full.value

    assert run_with_sessions(env, body).code == "SECTION_FULL"
    rows = asyncio.run(env.sql(
        "SELECT action::text AS action, after->>'student_id' AS sid "
        "FROM audit_log WHERE section_id = $1 ORDER BY id", sec,
    ))
    assert [(r["action"], r["sid"]) for r in rows] == [("ENROLL", str(students[0]))]


@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_drop_promotes_head_of_waitlist(env, code):
    students, sec = asyncio.run(env.seed(4, capacity=1))
    strategy = STRATEGIES[code]

    async def body(Session):
        first = await enroll_one(Session, strategy, students[0])
        w1 = await enroll_one(Session, strategy, students[1])
        w2 = await enroll_one(Session, strategy, students[2])
        async with Session() as s:
            outcome = await drop_enrollment(s, first.enrollment_id, students[0])
        async with Session() as s:
            with pytest.raises(DomainError) as again:
                await drop_enrollment(s, first.enrollment_id, students[0])
        return w1, w2, outcome, again.value

    w1, w2, outcome, again = run_with_sessions(env, body)
    assert (w1.kind, w1.position, w2.position) == ("WAITLISTED", 1, 2)
    assert outcome.promoted_student_id == students[1]
    assert again.code == "NOT_FOUND"  # 幂等
    assert asyncio.run(env.counts(sec)) == (1, 1)
    rows = asyncio.run(env.sql(
        "SELECT (after->>'enrollment_id')::bigint AS eid FROM audit_log "
        "WHERE action = 'PROMOTE' AND section_id = $1", sec,
    ))
    assert [r["eid"] for r in rows] == [outcome.promoted_enrollment_id]


@needs_db
@pytest.mark.parametrize("code", SAFE)
def test_promotion_skips_conflicting_head(env, code):
    students, sec = asyncio.run(env.seed(4, capacity=1))
    other = asyncio.run(env.add_conflicting_section())
    strategy = STRATEGIES[code]

    async def body(Session):
        first = await enroll_one(Session, strategy, students[0])
        await enroll_one(Session, strategy, students[1])          # 队首 B
        await enroll_one(Session, strategy, students[2])          # 第二位 C
        await enroll_one(Session, strategy, students[1], section_id=other)  # B 又选了冲突课
        async with Session() as s:
            return await drop_enrollment(s, first.enrollment_id, students[0])

    outcome = run_with_sessions(env, body)
    assert outcome.skipped == 1
    assert outcome.promoted_student_id == students[2]
    states = {r["student_id"]: r["status"] for r in asyncio.run(env.sql(
        "SELECT student_id, status::text AS status FROM waitlist_entries WHERE section_id = $1", sec))}
    assert states == {students[1]: "CANCELLED", students[2]: "PROMOTED"}
    assert asyncio.run(env.counts(sec)) == (1, 1)
    reasons = asyncio.run(env.sql(
        "SELECT after->>'reason' AS reason FROM audit_log WHERE action = 'DROP_WAITLIST' AND section_id = $1", sec))
    assert [r["reason"] for r in reasons] == ["TIME_CONFLICT_ON_PROMOTION"]


@needs_db
def test_cancel_waitlist(env):
    students, sec = asyncio.run(env.seed(3, capacity=1))
    strategy = STRATEGIES["V3"]

    async def body(Session):
        first = await enroll_one(Session, strategy, students[0])
        w = await enroll_one(Session, strategy, students[1])
        async with Session() as s:
            await cancel_waitlist(s, w.waitlist_id, students[1])
        async with Session() as s:
            with pytest.raises(DomainError) as gone:
                await cancel_waitlist(s, w.waitlist_id, students[1])
        w2 = await enroll_one(Session, strategy, students[2])
        async with Session() as s:
            await drop_enrollment(s, first.enrollment_id, students[0])
        async with Session() as s:
            with pytest.raises(DomainError) as promoted:
                await cancel_waitlist(s, w2.waitlist_id, students[2])
        return gone.value, promoted.value

    gone, promoted = run_with_sessions(env, body)
    assert gone.code == "NOT_FOUND"
    assert promoted.code == "ALREADY_ENROLLED"


# ---------------------------------------------------------------- HTTP 契约

@pytest.fixture
def api(env, monkeypatch):
    students, sec = asyncio.run(env.seed(6, capacity=2))
    asyncio.run(env.sql("UPDATE system_config SET value = 'false' WHERE key = 'selection_open'"))

    def test_engine(settings):
        engine = env.engine(pool_size=10)
        return engine, async_sessionmaker(engine, expire_on_commit=False)

    monkeypatch.setattr(main, "create_database", test_engine)
    settings = Settings(database_url=DB_URL, jwt_secret=SECRET, redis_url=None)
    with TestClient(main.create_app(settings), base_url="http://testserver/api/v1/") as client:
        client.settings = settings
        yield client


def bearer(client, user_id, role="student"):
    return {"Authorization": f"Bearer {sign_token(user_id, role, client.settings)}"}


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


@needs_db
def test_http_enrollment_flow(api):
    s1, s2, s3 = (bearer(api, i) for i in (1, 2, 3))
    probe = bearer(api, 5)  # 错误探测单独用一个学生，避免触发 C 的写限流（5 次/秒/人）
    admin = bearer(api, 7, "admin")

    err(api.post("enrollments", json={"section_id": 1}, headers=probe), 423, "SELECTION_CLOSED")
    assert api.post("dev/selection/open").json() == {"selection_open": True}
    err(api.post("enrollments", json={"section_id": 999}, headers=probe), 404, "NOT_FOUND")
    err(api.post("enrollments", json={"section_id": 1}, headers=admin), 403, "FORBIDDEN")
    err(api.post("enrollments", json={"section_id": 1}), 401, "UNAUTHORIZED")

    created = api.post("enrollments", json={"section_id": 1}, headers=s1)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "ENROLLED"
    assert body["enrollment"]["course_name"] == "操作系统"
    assert body["enrollment"]["teacher"] == "赵老师"
    assert body["enrollment"]["meetings"] == [{"weekday": 1, "start_period": 1, "end_period": 2}]
    err(api.post("enrollments", json={"section_id": 1}, headers=s1), 409, "ALREADY_ENROLLED")

    assert api.post("enrollments", json={"section_id": 1}, headers=s2).status_code == 201
    err(api.post("enrollments", json={"section_id": 1, "allow_waitlist": False}, headers=s3),
        409, "SECTION_FULL")
    queued = api.post("enrollments", json={"section_id": 1}, headers=s3)
    assert queued.status_code == 202, queued.text
    assert queued.json()["status"] == "WAITLISTED"
    assert queued.json()["waitlist"]["position"] == 1
    assert api.get("me/waitlist", headers=s3).json()["items"][0]["position"] == 1

    # s1 退课 → s3 自动晋升；C 的 me/enrollments 与名单来源都能看到
    eid = body["enrollment"]["id"]
    assert api.delete(f"enrollments/{eid}", headers=s1).status_code == 204
    err(api.delete(f"enrollments/{eid}", headers=s1), 404, "NOT_FOUND")
    mine = api.get("me/enrollments", headers=s3).json()
    assert mine["total"] == 1 and mine["items"][0]["section_id"] == 1
    assert api.get("me/waitlist", headers=s3).json()["total"] == 0
    roster = api.get("admin/sections/1/roster", headers=admin).json()
    sources = {row["student_no"]: row["source"] for row in roster["items"]}
    assert sources == {"S0002": "ENROLL", "S0003": "PROMOTED"}

    # E 的统计：对账无差异、时间序列计到 ENROLL/PROMOTE
    audit = api.get("stats/audit", headers=admin).json()
    assert audit["discrepancies"] == []
    series = api.get("stats/enrollment-series", params={"term": "2026-FALL"}, headers=admin).json()
    assert sum(p["count"] for p in series["points"]) == 3  # 2 次 ENROLL + 1 次 PROMOTE

    # 放弃候选
    s4 = bearer(api, 4)
    w = api.post("enrollments", json={"section_id": 1}, headers=s4).json()["waitlist"]
    assert api.delete(f"waitlist/{w['id']}", headers=s4).status_code == 204
    err(api.delete(f"waitlist/{w['id']}", headers=s4), 404, "NOT_FOUND")

    # 关闭后禁止退课
    api.post("dev/selection/close")
    sid3 = mine["items"][0]["enrollment_id"]
    err(api.delete(f"enrollments/{sid3}", headers=s3), 423, "SELECTION_CLOSED")


@needs_db
def test_http_dev_strategy_and_env_guard(api):
    assert api.get("dev/ping").json() == {"status": "ok"}
    for code in ("V0", "V1", "V2", "V3"):
        assert api.post(f"dev/strategy/{code}").json() == {"strategy": code}
    err(api.post("dev/strategy/V9"), 400, "VALIDATION_ERROR")

    api.post("dev/strategy/V1")
    api.post("dev/selection/open")
    assert api.post("enrollments", json={"section_id": 1}, headers=bearer(api, 1)).status_code == 201

    api.app.state.settings = api.settings.model_copy(update={"env": "prod"})
    err(api.get("dev/ping"), 404, "NOT_FOUND")
    err(api.post("dev/strategy/V0"), 404, "NOT_FOUND")
