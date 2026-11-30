"""도메인 예외 → HTTP 응답 매핑."""

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.core.exceptions import (
    AgentNotFoundError,
    AgentNotReadyError,
    AppError,
    ModelNotAvailableError,
    ReservedConfigKeyError,
)

_STATUS_BY_ERROR: dict[type[AppError], int] = {
    AgentNotFoundError: status.HTTP_404_NOT_FOUND,
    AgentNotReadyError: status.HTTP_503_SERVICE_UNAVAILABLE,
    ModelNotAvailableError: status.HTTP_400_BAD_REQUEST,
    ReservedConfigKeyError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    status_code = _STATUS_BY_ERROR.get(type(exc), status.HTTP_500_INTERNAL_SERVER_ERROR)
    return JSONResponse(status_code=status_code, content={"detail": str(exc)})


def register_exception_handlers(app: FastAPI) -> None:
    for error_cls in _STATUS_BY_ERROR:
        app.add_exception_handler(error_cls, _handle_app_error)
