"""컨텍스트 툴 공통 래퍼.

state에서 꺼낸 값 → InvestigationContext, 입력 오류 → ToolException, 결과 → JSON 문자열.

툴 오류 메시지는 `[code] 설명` 형식이다. LLM은 설명을 읽고 인자를 고치고,
그래프(예: 물어보기 finalize)는 `parse_tool_error`로 code를 읽어 오류 종류를 구별한다.
"""

import json
import re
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
_ERROR_RE = re.compile(r"^\[(?P<code>[a-z_]+)\]\s*(?P<message>.*)$", re.DOTALL)


def format_tool_error(code: str, message: str) -> str:
    """툴 오류 메시지. `ToolException(format_tool_error(...))`로 LLM에 돌려준다."""
    return f"[{code}] {message}"


def tool_error_message(exc: Exception) -> str:
    """ToolNode(handle_tool_errors=…)용: 예상 못한 툴 예외 → LLM에 돌려줄 오류.
    내부 메시지는 넣지 않는다."""
    return format_tool_error(
        "tool_failed", f"도구 실행 중 오류가 났습니다 ({type(exc).__name__}). 다시 부르지 마세요."
    )


def parse_tool_error(content: str) -> tuple[str | None, str]:
    """`[code] 설명` → (code, 설명). 형식이 아니면 (None, 원문)."""
    match = _ERROR_RE.match(content.strip())
    if match is None:
        return None, content
    return match["code"], match["message"]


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


def as_contexts(value: Any, contexts_key: str) -> list[InvestigationContext]:
    """state의 컨텍스트 목록 (여러 제품·공정). 비어 있을 수 있다."""
    if value is None:
        raise RuntimeError(f"graph state has no '{contexts_key}' (list[InvestigationContext])")
    return [as_context(v, contexts_key) for v in value]


async def run_multi_tool(
    fn: Callable[..., Awaitable[dict[str, Any]]],
    ctx_values: Any,
    contexts_key: str,
    **kwargs: Any,
) -> str:
    """`run_tool`의 컨텍스트 목록판 (`compare_across_products`)."""
    contexts = as_contexts(ctx_values, contexts_key)
    try:
        result = await fn(contexts, **kwargs)
    except _INPUT_ERRORS as exc:
        raise ToolException(format_tool_error(exc.code, str(exc))) from exc
    return json.dumps(result, ensure_ascii=False, default=_json_default)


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
        raise ToolException(format_tool_error(exc.code, str(exc))) from exc
    return json.dumps(result, ensure_ascii=False, default=_json_default)
