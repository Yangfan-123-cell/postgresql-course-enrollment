"""选课/退课/放弃候选接口（A 独占，docs/02 5.3）。

签名、状态码、responses 与 app/openapi_contract.py 原先预留的契约完全一致，
因此 openapi.json 快照与前端类型不需要变化。
GET /me/* 由 C 的 routers/me.py 提供，这里不重复实现。
"""
from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, error_responses, sqlstate
from app.core.security import StudentWriter
from app.db.session import Database
from app.routers.sections import MEETINGS_JSON
from app.schemas.common import ErrorResponse, ResourceId
from app.schemas.enrollments import (
    Enrollment, EnrollmentCreated, EnrollmentRequest, TimeConflictResponse,
    WaitlistCreated, WaitlistReceipt,
)
from app.services.enrollment import DomainError, get_strategy
from app.services.promotion import cancel_waitlist as cancel_waitlist_entry
from app.services.promotion import drop_enrollment as drop_enrollment_record

router = APIRouter()
student_errors = error_responses(401, 403, 404, 409, 429)

# 并发类数据库错误 → 409 "请重试"：
#   40001 serialization_failure（RR/SERIALIZABLE 下的写冲突）
#   40P01 deadlock_detected
#   55P03 lock_not_available（V1 的 lock_timeout）
RETRYABLE_SQLSTATES = {"40001", "40P01", "55P03"}

PRECHECK = text("""
    SELECT COALESCE((SELECT value = 'true' FROM system_config WHERE key = 'selection_open'), false)
               AS selection_open,
           EXISTS (SELECT 1 FROM sections s JOIN courses c ON c.id = s.course_id
                   WHERE s.id = :sec AND NOT c.archived) AS section_exists
""")
SELECTION_OPEN = text("""
    SELECT COALESCE((SELECT value = 'true' FROM system_config WHERE key = 'selection_open'), false)
""")
WAITLIST_RANK = text("""
    SELECT (SELECT count(*) FROM waitlist_entries ahead
            WHERE ahead.section_id = w.section_id AND ahead.status = 'WAITING'
              AND ahead.position <= w.position)
    FROM waitlist_entries w WHERE w.id = :id AND w.status = 'WAITING'
""")
ENROLLMENT_VIEW = text(f"""
    SELECT e.id, e.section_id, c.name AS course_name, s.teacher,
           {MEETINGS_JSON} AS meetings, e.created_at AS enrolled_at
    FROM enrollments e
    JOIN sections s ON s.id = e.section_id
    JOIN courses c ON c.id = s.course_id
    WHERE e.id = :id
""")


def to_api_error(exc: DomainError) -> ApiError:
    return ApiError(exc.http_status, exc.code, exc.message, exc.details)


def retryable(exc: DBAPIError) -> ApiError | None:
    if sqlstate(exc) in RETRYABLE_SQLSTATES:
        return ApiError(409, "OPTIMISTIC_CONFLICT", "并发冲突，请稍后重试",
                        {"sqlstate": sqlstate(exc)})
    return None


async def end_request_transaction(db: AsyncSession) -> None:
    """鉴权依赖已在同一会话里读过 users，会话处于自动开启的只读事务中。
    策略/晋升代码需要自己用 session.begin() 控制事务边界，先把它结束掉。"""
    if db.in_transaction():
        await db.rollback()


def strategy_for(request: Request):
    return get_strategy(getattr(request.app.state, "enrollment_strategy", None))


@router.post(
    "/enrollments",
    tags=["enrollments"],
    status_code=201,
    responses={
        202: {"model": WaitlistCreated, "description": "已加入候选队列"},
        **student_errors,
        **error_responses(423),
        409: {
            "model": TimeConflictResponse | ErrorResponse,
            "description": "TIME_CONFLICT / ALREADY_ENROLLED / OPTIMISTIC_CONFLICT / SECTION_FULL",
        },
    },
)
async def create_enrollment(
    body: EnrollmentRequest, user: StudentWriter, request: Request, db: Database,
) -> EnrollmentCreated:
    check = (await db.execute(PRECHECK, {"sec": body.section_id})).one()
    if not check.selection_open:
        raise ApiError(423, "SELECTION_CLOSED", "当前不在选课开放时段")
    if not check.section_exists:
        raise ApiError(404, "NOT_FOUND", "教学班不存在")
    await end_request_transaction(db)

    try:
        outcome = await strategy_for(request).enroll(db, user.id, body.section_id, body.allow_waitlist)
    except DomainError as exc:
        raise to_api_error(exc) from exc
    except DBAPIError as exc:
        if (mapped := retryable(exc)) is not None:
            raise mapped from exc
        raise

    if outcome.kind == "WAITLISTED":
        # 事务已提交。用新快照重算排位：REPEATABLE READ 下事务内快照可能看不到
        # 刚好排在前面、在本事务开始后才提交的候补者。
        rank = (await db.execute(WAITLIST_RANK, {"id": outcome.waitlist_id})).scalar_one_or_none()
        receipt = WaitlistReceipt(
            id=outcome.waitlist_id, section_id=body.section_id,
            position=rank or outcome.position, joined_at=outcome.joined_at,
        )
        return JSONResponse(
            status_code=202, content=WaitlistCreated(waitlist=receipt).model_dump(mode="json"),
        )

    row = (await db.execute(ENROLLMENT_VIEW, {"id": outcome.enrollment_id})).mappings().one()
    return EnrollmentCreated(enrollment=Enrollment.model_validate(row))


@router.delete(
    "/enrollments/{id}", tags=["enrollments"], status_code=204, response_class=Response,
    responses={**student_errors, **error_responses(423)},
)
async def drop_enrollment(id: ResourceId, user: StudentWriter, db: Database) -> Response:
    if not (await db.execute(SELECTION_OPEN)).scalar_one():
        raise ApiError(423, "SELECTION_CLOSED", "当前不在选课开放时段")
    await end_request_transaction(db)
    try:
        await drop_enrollment_record(db, id, user.id)
    except DomainError as exc:
        raise to_api_error(exc) from exc
    except DBAPIError as exc:
        if (mapped := retryable(exc)) is not None:
            raise mapped from exc
        raise
    return Response(status_code=204)


@router.delete(
    "/waitlist/{id}", tags=["enrollments"], status_code=204, response_class=Response,
    responses=student_errors,
)
async def cancel_waitlist(id: ResourceId, user: StudentWriter, db: Database) -> Response:
    await end_request_transaction(db)
    try:
        await cancel_waitlist_entry(db, id, user.id)
    except DomainError as exc:
        raise to_api_error(exc) from exc
    except DBAPIError as exc:
        if (mapped := retryable(exc)) is not None:
            raise mapped from exc
        raise
    return Response(status_code=204)
