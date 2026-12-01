"""요청 로깅 미들웨어 (순수 ASGI).

BaseHTTPMiddleware를 쓰지 않는 이유: SSE(StreamingResponse)를 감싸며 문제를 일으키고
contextvar 전달이 불안정하다.
"""

import asyncio
import logging
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging_config import bind_log_context, clear_log_context

logger = logging.getLogger("app.access")

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
# K8s probe 노이즈. 5xx일 때는 기록한다.
_QUIET_PATHS = frozenset({"/health"})


def _resolve_request_id(scope: Scope) -> str:
    for name, value in scope.get("headers", []):
        if name == b"x-request-id":
            candidate = value.decode("latin-1")
            if _REQUEST_ID_PATTERN.match(candidate):
                return candidate
            break
    return uuid.uuid4().hex


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _resolve_request_id(scope)
        clear_log_context()
        bind_log_context(request_id=request_id)

        status_code: int | None = None
        started = time.perf_counter()
        finished_at: float | None = None

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, finished_at
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                finished_at = time.perf_counter()
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except asyncio.CancelledError:
            self._log(scope, status_code, started, finished_at, client_disconnected=True)
            raise
        except Exception:
            self._log(scope, status_code or 500, started, finished_at, exc_info=True)
            raise
        else:
            # StreamingResponse는 클라이언트가 끊기면 예외 없이 마지막 body를 보내지 않고 끝난다.
            disconnected = status_code is not None and finished_at is None
            self._log(scope, status_code, started, finished_at, client_disconnected=disconnected)

    @staticmethod
    def _log(
        scope: Scope,
        status_code: int | None,
        started: float,
        finished_at: float | None,
        *,
        client_disconnected: bool = False,
        exc_info: bool = False,
    ) -> None:
        path = scope["path"]
        status = status_code or 0
        if path in _QUIET_PATHS and status < 500 and not exc_info:
            return

        duration_ms = round(((finished_at or time.perf_counter()) - started) * 1000, 1)
        client = scope.get("client")
        fields = {
            "method": scope["method"],
            "path": path,
            "status": status,
            "duration_ms": duration_ms,
            "client_ip": client[0] if client else None,
        }
        if client_disconnected:
            fields["client_disconnected"] = True

        level = logging.ERROR if status >= 500 or exc_info else logging.INFO
        logger.log(
            level,
            "%s %s %s %.1fms",
            fields["method"],
            path,
            status,
            duration_ms,
            extra=fields,
            exc_info=exc_info,
        )
