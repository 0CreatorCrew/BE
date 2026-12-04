"""도메인 예외 → HTTP 응답 매핑."""

import logging

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app.core.exceptions import (
    AgentNotFoundError,
    AgentNotReadyError,
    AppError,
    ChatThreadBusyError,
    ContextLookupError,
    DatabaseNotConfiguredError,
    ModelNotAvailableError,
    NotFoundError,
    NotificationInputError,
    RcaConflictError,
    RcaInputError,
    ReservedConfigKeyError,
    StatsInputError,
    VectorStoreNotConfiguredError,
    VectorStoreUnavailableError,
)

logger = logging.getLogger(__name__)

# 하위 클래스는 MRO를 따라 가장 가까운 상위 클래스의 status를 쓴다 (예: ProductNotFoundError → 404).
_STATUS_BY_ERROR: dict[type[AppError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    AgentNotFoundError: status.HTTP_404_NOT_FOUND,
    AgentNotReadyError: status.HTTP_503_SERVICE_UNAVAILABLE,
    DatabaseNotConfiguredError: status.HTTP_503_SERVICE_UNAVAILABLE,
    ModelNotAvailableError: status.HTTP_400_BAD_REQUEST,
    ReservedConfigKeyError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    StatsInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ContextLookupError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    RcaConflictError: status.HTTP_409_CONFLICT,
    ChatThreadBusyError: status.HTTP_409_CONFLICT,
    RcaInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    NotificationInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    VectorStoreNotConfiguredError: status.HTTP_503_SERVICE_UNAVAILABLE,
    VectorStoreUnavailableError: status.HTTP_503_SERVICE_UNAVAILABLE,
}


def _status_for(exc: Exception) -> int:
    for cls in type(exc).__mro__:
        if cls in _STATUS_BY_ERROR:
            return _STATUS_BY_ERROR[cls]
    return status.HTTP_500_INTERNAL_SERVER_ERROR


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=_status_for(exc), content={"detail": str(exc)})


async def _handle_db_operational_error(request: Request, exc: Exception) -> JSONResponse:
    # 접속 실패·연결 끊김 등 일시적 DB 장애. 내부 메시지(호스트 등)는 응답에 노출하지 않는다.
    logger.warning("Database operational error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Database unavailable"},
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(OperationalError, _handle_db_operational_error)
