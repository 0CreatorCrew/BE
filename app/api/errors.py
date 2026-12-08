"""도메인 예외 → HTTP 응답 매핑."""

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app.core.exceptions import (
    AgentNotFoundError,
    AgentNotReadyError,
    AppError,
    AuthenticationError,
    CampaignInputError,
    CapaConflictError,
    CapaInputError,
    ChatThreadBusyError,
    ContextLookupError,
    DatabaseNotConfiguredError,
    DemoConflictError,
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
from app.schemas.error import ErrorResponse, FieldError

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
    DemoConflictError: status.HTTP_409_CONFLICT,
    ReportConflictError: status.HTTP_409_CONFLICT,
    ReportIncompleteError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ReportInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    RcaInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    CapaInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    NotificationInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    CampaignInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    VectorStoreNotConfiguredError: status.HTTP_503_SERVICE_UNAVAILABLE,
    VectorStoreUnavailableError: status.HTTP_503_SERVICE_UNAVAILABLE,
}


def _status_for(exc: Exception) -> int:
    for cls in type(exc).__mro__:
        if cls in _STATUS_BY_ERROR:
            return _STATUS_BY_ERROR[cls]
    return status.HTTP_500_INTERNAL_SERVER_ERROR


def _response(status_code: int, body: ErrorResponse) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=body.model_dump(exclude_none=True))


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    body = ErrorResponse(
        detail=str(exc),
        code=getattr(exc, "code", None),
        missing_fields=exc.missing_fields if isinstance(exc, ReportIncompleteError) else None,
    )
    return _response(_status_for(exc), body)


async def _handle_db_operational_error(request: Request, exc: Exception) -> JSONResponse:
    # 접속 실패·연결 끊김 등 일시적 DB 장애. 내부 메시지(호스트 등)는 응답에 노출하지 않는다.
    logger.warning("Database operational error on %s %s", request.method, request.url.path)
    return _response(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        ErrorResponse(detail="데이터베이스에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요."),
    )


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    """입력 검증 실패. 입력값(`input`·`ctx`)은 비밀번호일 수 있어 응답에 담지 않는다."""
    assert isinstance(exc, RequestValidationError)
    errors = [FieldError.model_validate(e, extra="ignore") for e in exc.errors()]
    if any(e.type == "json_invalid" for e in errors):
        detail = "요청 본문이 올바른 JSON이 아닙니다."
    else:
        # 첫 원소(body·query·path)는 빼고 칸 이름만. 본문 전체가 문제면 칸 이름이 없다.
        names = dict.fromkeys(".".join(map(str, e.loc[1:] or e.loc)) for e in errors)
        detail = f"입력값이 올바르지 않습니다: {', '.join(names)}"
    return _response(
        status.HTTP_422_UNPROCESSABLE_CONTENT, ErrorResponse(detail=detail, errors=errors)
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(OperationalError, _handle_db_operational_error)
