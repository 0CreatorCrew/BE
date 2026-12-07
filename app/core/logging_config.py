"""구조화 로깅 설정.

- 요청/에이전트 실행 단위 컨텍스트(request_id, agent_id, thread_id, run_id)를
  contextvar로 들고 있다가 모든 로그 레코드에 자동으로 붙인다 (uvicorn 로그 포함).
- LOG_FORMAT=text(로컬) | json(EKS, 한 줄 JSON).
"""

import json
import logging
import logging.config
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings

_log_context: ContextVar[dict[str, Any]] = ContextVar("log_context", default={})  # noqa: B039

# LogRecord 기본 속성. 이 외의 속성은 extra=로 넘긴 필드로 보고 JSON에 그대로 싣는다.
_RESERVED_ATTRS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "taskName",
    "color_message",  # uvicorn이 붙이는 ANSI 색상 메시지
}


def bind_log_context(**fields: Any) -> None:
    """현재 요청(또는 태스크) 컨텍스트에 로그 필드를 추가한다. 하위 asyncio 태스크로 전파된다."""
    _log_context.set({**_log_context.get(), **fields})


def get_log_context() -> dict[str, Any]:
    return dict(_log_context.get())


def clear_log_context() -> None:
    _log_context.set({})


class LogContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in _log_context.get().items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in vars(record).items() if k not in _RESERVED_ATTRS}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            **_extra_fields(record),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """`2026-12-01 10:00:00 INFO  [req=ab12cd34] app.x: message key=value ...`"""

    # access 로그 메시지("GET /path 200 12.3ms")에 이미 들어 있는 필드는 텍스트에서 생략한다.
    _ACCESS_LOGGER = "app.access"
    _ACCESS_OMIT = frozenset({"method", "path", "status", "duration_ms"})

    def format(self, record: logging.LogRecord) -> str:
        extra = _extra_fields(record)
        if record.name == self._ACCESS_LOGGER:
            extra = {k: v for k, v in extra.items() if k not in self._ACCESS_OMIT}
        request_id = extra.pop("request_id", None)
        prefix = f"[req={str(request_id)[:8]}] " if request_id else ""
        line = (
            f"{self.formatTime(record)} {record.levelname:<5} {prefix}{record.name}: "
            f"{record.getMessage()}"
        )
        if extra:
            line += " " + " ".join(f"{k}={v}" for k, v in extra.items())
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


def configure_logging(settings: Settings) -> None:
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {"context": {"()": LogContextFilter}},
            "formatters": {
                "text": {"()": TextFormatter},
                "json": {"()": JsonFormatter},
            },
            "handlers": {
                "stdout": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stdout",
                    "formatter": settings.LOG_FORMAT,
                    "filters": ["context"],
                }
            },
            "root": {"level": settings.LOG_LEVEL, "handlers": ["stdout"]},
            "loggers": {
                # uvicorn이 붙인 핸들러를 떼고 root 포맷으로 통일
                "uvicorn": {"handlers": [], "propagate": True},
                "uvicorn.error": {"handlers": [], "propagate": True},
                # 요청 로그는 RequestLoggingMiddleware가 남긴다 (중복 방지)
                "uvicorn.access": {"handlers": [], "level": "WARNING", "propagate": True},
                "httpx": {"level": "WARNING"},
                "httpcore": {"level": "WARNING"},
                "openai": {"level": "WARNING"},
            },
        }
    )
