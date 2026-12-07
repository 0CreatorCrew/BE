"""도메인 예외 → HTTP 응답 매핑."""

import logging

from fastapi import FastAPI, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app.api.v1.auth import login
from app.core.exceptions import (
    AgentNotFoundError,
    AgentNotReadyError,
    AppError,
    AuthenticationError,
    CapaConflictError,
    CapaInputError,
    ChatThreadBusyError,
    ContextLookupError,
    DatabaseNotConfiguredError,
    ModelNotAvailableError,
    NotFoundError,
    NotificationInputError,
    PermissionDeniedError,
    RcaConflictError,
    RcaInputError,
    ReportConflictError,
    ReportIncompleteError,
    ReportInputError,
    ReservedConfigKeyError,
    StatsInputError,
    VectorStoreNotConfiguredError,
    VectorStoreUnavailableError,
)

logger = logging.getLogger(__name__)

# 하위 클래스는 MRO를 따라 가장 가까운 상위 클래스의 status를 쓴다 (예: ProductNotFoundError → 404).
_STATUS_BY_ERROR: dict[type[AppError], int] = {
    AuthenticationError: status.HTTP_401_UNAUTHORIZED,
    PermissionDeniedError: status.HTTP_403_FORBIDDEN,
    NotFoundError: status.HTTP_404_NOT_FOUND,
    AgentNotFoundError: status.HTTP_404_NOT_FOUND,
    AgentNotReadyError: status.HTTP_503_SERVICE_UNAVAILABLE,
    DatabaseNotConfiguredError: status.HTTP_503_SERVICE_UNAVAILABLE,
    ModelNotAvailableError: status.HTTP_400_BAD_REQUEST,
    ReservedConfigKeyError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    StatsInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ContextLookupError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    RcaConflictError: status.HTTP_409_CONFLICT,
    CapaConflictError: status.HTTP_409_CONFLICT,
    ChatThreadBusyError: status.HTTP_409_CONFLICT,
    ReportConflictError: status.HTTP_409_CONFLICT,
    ReportIncompleteError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ReportInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    RcaInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    CapaInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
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
    content: dict[str, object] = {"detail": str(exc)}
    if isinstance(exc, ReportIncompleteError):
        content["missing_fields"] = exc.missing_fields
    return JSONResponse(status_code=_status_for(exc), content=content)


async def _handle_db_operational_error(request: Request, exc: Exception) -> JSONResponse:
    # 접속 실패·연결 끊김 등 일시적 DB 장애. 내부 메시지(호스트 등)는 응답에 노출하지 않는다.
    logger.warning("Database operational error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Database unavailable"},
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(OperationalError, _handle_db_operational_error)


async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # 누락 필드나 잘못된 JSON의 기본 오류에는 비밀번호를 포함한 입력이 담길 수 있다.
    if request.scope.get("endpoint") is login:
        return JSONResponse(
            status_code=422, content={"detail": "로그인 요청 형식이 올바르지 않습니다."}
        )
    return await request_validation_exception_handler(request, exc)
