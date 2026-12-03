"""컨텍스트 툴 공통 래퍼.

state에서 꺼낸 값 → InvestigationContext, 입력 오류 → ToolException, 결과 → JSON 문자열.
"""

import json
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from langchain_core.tools import ToolException

from app.core.exceptions import ContextLookupError, StatsInputError
from app.schemas.investigation import InvestigationContext

DEFAULT_CONTEXT_KEY = "context"

# LLM이 인자를 고치면 해결되는 오류. 그 밖의 예외는 버그라 그대로 올린다.
_INPUT_ERRORS = (StatsInputError, ContextLookupError)


def as_context(value: Any, context_key: str) -> InvestigationContext:
    if isinstance(value, InvestigationContext):
        return value
    if value is None:
        # 그래프 구성 오류 — LLM이 고칠 수 있는 문제가 아니므로 ToolException으로 감추지 않는다.
        raise RuntimeError(f"graph state has no '{context_key}' (InvestigationContext)")
    return InvestigationContext.model_validate(value)


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


async def run_tool(
    fn: Callable[..., Awaitable[dict[str, Any]]],
    ctx_value: Any,
    context_key: str,
    **kwargs: Any,
) -> str:
    ctx = as_context(ctx_value, context_key)
    try:
        result = await fn(ctx, **kwargs)
    except _INPUT_ERRORS as exc:
        raise ToolException(str(exc)) from exc
    return json.dumps(result, ensure_ascii=False, default=_json_default)
