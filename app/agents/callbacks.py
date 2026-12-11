"""에이전트 실행 1건의 메타데이터를 집계하는 LangChain 콜백.

메시지 내용(프롬프트, LLM 응답, 툴 인자/결과)은 다루지 않는다. 툴은 이름과 소요 시간만 기록한다.

모델 선택 기준(이슈 #71)을 재는 값도 여기서 모은다.
- 비용: 모델별 입력·캐시 입력·출력 토큰 × 단가(`MODEL_PRICING`) → `cost_usd`
  (단가 없는 모델이 있으면 null)
- 속도: 작업(`task:` tag)별 LLM 호출 수·소요 시간·토큰 → `tasks`
- 도구 호출 정확도: 툴 오류(처리된 `ToolException` 포함) → `tool_errors`,
  구조화 출력 파싱 실패 → `structured_errors`
"""

import logging
import time
from collections import defaultdict
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from pydantic import ValidationError

from app.agents.model_routing import task_of
from app.core.llm_models import ModelPrice

logger = logging.getLogger(__name__)

NO_TASK = "-"
"""`task:` tag가 없는 LLM 호출 (작업별 모델을 쓰지 않는 그래프)."""
UNKNOWN_MODEL = "unknown"
PER_MILLION = 1_000_000


class _Tokens:
    __slots__ = ("cached", "input", "output")

    def __init__(self) -> None:
        self.input = 0
        self.output = 0
        self.cached = 0

    def as_dict(self) -> dict[str, int]:
        return {"input": self.input, "output": self.output, "cached": self.cached}


class _TaskStats:
    __slots__ = ("calls", "duration_ms", "input_tokens", "output_tokens")

    def __init__(self) -> None:
        self.calls = 0
        self.duration_ms = 0.0
        self.input_tokens = 0
        self.output_tokens = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "duration_ms": round(self.duration_ms, 1),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }


def price_for(model: str, pricing: Mapping[str, ModelPrice]) -> ModelPrice | None:
    """응답의 모델 이름(`gpt-6-luna-2026-11-01`처럼 날짜가 붙기도 한다)에 맞는 단가."""
    for name, price in pricing.items():
        key = str(name)
        if model == key or model.startswith(f"{key}-"):
            return price
    return None


def estimate_cost(
    tokens_by_model: Mapping[str, Mapping[str, int]], pricing: Mapping[str, ModelPrice]
) -> float | None:
    """USD. 단가를 모르는 모델이 하나라도 있으면 None (일부만 더한 값은 비교에 쓸 수 없다)."""
    total = 0.0
    for model, tokens in tokens_by_model.items():
        price = price_for(model, pricing)
        if price is None:
            return None
        cached = min(tokens["cached"], tokens["input"])
        cached_rate = price.input if price.cached_input is None else price.cached_input
        total += (
            (tokens["input"] - cached) * price.input
            + cached * cached_rate
            + tokens["output"] * price.output
        ) / PER_MILLION
    return total  # 반올림하지 않는다 (작은 호출의 비용이 0이 되고 합계가 어긋난다)


class AgentRunLogger(AsyncCallbackHandler):
    def __init__(self, pricing: Mapping[str, ModelPrice] | None = None) -> None:
        self.llm_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.tool_calls = 0
        self.tool_errors = 0
        self.models: set[str] = set()
        self._pricing = pricing or {}
        self._tokens: defaultdict[str, _Tokens] = defaultdict(_Tokens)
        self._tasks: defaultdict[str, _TaskStats] = defaultdict(_TaskStats)
        self._structured_errors: defaultdict[str, int] = defaultdict(int)
        self._seen_errors: set[int] = set()
        self._llm_started: dict[UUID, tuple[str, float]] = {}
        self._tool_started: dict[UUID, tuple[str, float]] = {}

    def summary(self) -> dict[str, Any]:
        tokens_by_model = {m: t.as_dict() for m, t in sorted(self._tokens.items())}
        return {
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": sum(t.cached for t in self._tokens.values()),
            "tool_calls": self.tool_calls,
            "tool_errors": self.tool_errors,
            "models": ",".join(sorted(self.models)) or None,
            "tokens_by_model": tokens_by_model,
            "cost_usd": estimate_cost(tokens_by_model, self._pricing) if tokens_by_model else None,
            "tasks": {name: s.as_dict() for name, s in sorted(self._tasks.items())},
            "structured_errors": dict(sorted(self._structured_errors.items())),
        }

    # ── LLM ────────────────────────────────────────────────────────────────

    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self._llm_started[run_id] = (task_of(tags) or NO_TASK, time.perf_counter())

    async def on_llm_start(
        self,
        serialized: dict[str, Any],
        prompts: list[str],
        *,
        run_id: UUID,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self._llm_started[run_id] = (task_of(tags) or NO_TASK, time.perf_counter())

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        self.llm_calls += 1
        task, started = self._llm_started.pop(run_id, (NO_TASK, time.perf_counter()))
        stats = self._tasks[task]
        stats.calls += 1
        stats.duration_ms += (time.perf_counter() - started) * 1000
        for generations in response.generations:
            for generation in generations:
                if isinstance(generation, ChatGeneration):
                    self._add_usage(generation.message, stats)

    def _add_usage(self, message: BaseMessage, stats: _TaskStats) -> None:
        model = (message.response_metadata or {}).get("model_name")
        if model:
            self.models.add(model)
        usage = getattr(message, "usage_metadata", None)
        if not usage:
            return
        n_in, n_out = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
        self.input_tokens += n_in
        self.output_tokens += n_out
        stats.input_tokens += n_in
        stats.output_tokens += n_out
        tokens = self._tokens[model or UNKNOWN_MODEL]
        tokens.input += n_in
        tokens.output += n_out
        tokens.cached += (usage.get("input_token_details") or {}).get("cache_read", 0) or 0

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        self._llm_started.pop(run_id, None)
        logger.warning("LLM call failed", extra={"error_type": type(error).__name__})

    async def on_chain_error(
        self, error: BaseException, *, run_id: UUID, tags: list[str] | None = None, **kwargs: Any
    ) -> None:
        """구조화 출력 파싱 실패. 같은 예외가 상위 체인마다 올라오므로 한 번만 센다."""
        if not isinstance(error, OutputParserException | ValidationError):
            return
        if id(error) in self._seen_errors:
            return
        self._seen_errors.add(id(error))
        self._structured_errors[task_of(tags) or NO_TASK] += 1

    # ── 툴 ─────────────────────────────────────────────────────────────────

    async def on_tool_start(
        self, serialized: dict[str, Any], input_str: str, *, run_id: UUID, **kwargs: Any
    ) -> None:
        name = (serialized or {}).get("name") or kwargs.get("name") or "unknown"
        self._tool_started[run_id] = (name, time.perf_counter())

    async def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        # handle_tool_error=True인 툴의 ToolException은 예외가 아니라 status="error" 결과로 끝난다.
        if isinstance(output, ToolMessage) and output.status == "error":
            self.tool_errors += 1
            self._finish_tool(run_id, error_type="ToolException")
        else:
            self._finish_tool(run_id, error_type=None)

    async def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        self.tool_errors += 1
        self._finish_tool(run_id, error_type=type(error).__name__)

    def _finish_tool(self, run_id: UUID, error_type: str | None) -> None:
        self.tool_calls += 1
        name, started = self._tool_started.pop(run_id, ("unknown", time.perf_counter()))
        fields: dict[str, Any] = {
            "tool": name,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        if error_type is not None:
            fields["error_type"] = error_type
            logger.warning("tool failed", extra=fields)
        else:
            logger.debug("tool finished", extra=fields)
