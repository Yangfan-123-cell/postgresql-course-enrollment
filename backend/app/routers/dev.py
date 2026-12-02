"""开发/压测辅助接口（A 负责，仅 ENV=dev 生效，其他环境 404）。

路由始终挂载以保持 openapi.json 契约稳定，运行时按 settings.env 拒绝。
无鉴权：k6 脚本需要一行调用；生产环境不可达。
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.core.errors import error_responses, not_found
from app.db.session import Database
from app.routers.admin import set_selection
from app.schemas.admin import SelectionState
from app.schemas.dev import PingResponse, StrategyName, StrategyState

router = APIRouter()


def ensure_dev(request: Request) -> None:
    if request.app.state.settings.env != "dev":
        raise not_found()


@router.post("/dev/selection/open", tags=["dev"], responses=error_responses(404))
async def dev_open_selection(request: Request, db: Database) -> SelectionState:
    ensure_dev(request)
    return await set_selection(db, True)


@router.post("/dev/selection/close", tags=["dev"], responses=error_responses(404))
async def dev_close_selection(request: Request, db: Database) -> SelectionState:
    ensure_dev(request)
    return await set_selection(db, False)


@router.post("/dev/strategy/{name}", tags=["dev"], responses=error_responses(404))
async def change_strategy(name: StrategyName, request: Request) -> StrategyState:
    # 运行时切换 V0–V3（仅当前进程生效）。用注释而非 docstring，避免改变契约快照
    ensure_dev(request)
    request.app.state.enrollment_strategy = name
    return StrategyState(strategy=name)


@router.get("/dev/ping", tags=["dev"], responses=error_responses(404))
async def ping(request: Request) -> PingResponse:
    ensure_dev(request)
    return PingResponse()
