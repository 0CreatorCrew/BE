"""에이전트 실행 1건의 메타데이터를 집계하는 LangChain 콜백.

메시지 내용(프롬프트, LLM 응답, 툴 인자/결과)은 다루지 않는다. 툴은 이름과 소요 시간만 기록한다.
"""

import logging
import time
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, LLMResult

logger = logging.getLogger(__name__)


class AgentRunLogger(AsyncCallbackHandler):
    def __init__(self) -> None:
        self.llm_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.tool_calls = 0
        self.tool_errors = 0
        self.models: set[str] = set()
        self._tool_started: dict[UUID, tuple[str, float]] = {}

    def summary(self) -> dict[str, Any]:
        return {
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "tool_calls": self.tool_calls,
            "tool_errors": self.tool_errors,
            "models": ",".join(sorted(self.models)) or None,
        }

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        self.llm_calls += 1
        for generations in response.generations:
            for generation in generations:
                if isinstance(generation, ChatGeneration):
                    self._add_usage(generation.message)

    def _add_usage(self, message: BaseMessage) -> None:
        usage = getattr(message, "usage_metadata", None)
        if usage:
            self.input_tokens += usage.get("input_tokens", 0)
            self.output_tokens += usage.get("output_tokens", 0)
        model = (message.response_metadata or {}).get("model_name")
        if model:
            self.models.add(model)

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        logger.warning("LLM call failed", extra={"error_type": type(error).__name__})

    async def on_tool_start(
        self, serialized: dict[str, Any], input_str: str, *, run_id: UUID, **kwargs: Any
    ) -> None:
        name = (serialized or {}).get("name") or kwargs.get("name") or "unknown"
        self._tool_started[run_id] = (name, time.perf_counter())

    async def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        self._finish_tool(run_id, error=None)

    async def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        self.tool_errors += 1
        self._finish_tool(run_id, error=error)

    def _finish_tool(self, run_id: UUID, error: BaseException | None) -> None:
        self.tool_calls += 1
        name, started = self._tool_started.pop(run_id, ("unknown", time.perf_counter()))
        fields: dict[str, Any] = {
            "tool": name,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        if error is not None:
            fields["error_type"] = type(error).__name__
            logger.warning("tool failed", extra=fields)
        else:
            logger.debug("tool finished", extra=fields)
