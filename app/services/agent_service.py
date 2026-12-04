import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID, uuid4

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from app.agents import AgentGraph, AgentRegistry
from app.agents.callbacks import AgentRunLogger
from app.agents.messages import (
    convert_message_content_to_string,
    langchain_to_chat_message,
    remove_tool_calls,
)
from app.core.config import Settings
from app.core.exceptions import ModelNotAvailableError, ReservedConfigKeyError
from app.core.llm_models import AllModelEnum
from app.core.logging_config import bind_log_context, get_log_context
from app.schemas.agent import (
    AgentInfo,
    AgentsInfoResponse,
    ChatMessage,
    EndUser,
    StreamEvent,
    StreamInput,
    UserInput,
)

logger = logging.getLogger(__name__)

RESERVED_CONFIG_KEYS = {"thread_id", "user_id", "model"}
ANONYMOUS_USER_ID = "anonymous"

type RunStatus = Literal["ok", "interrupted", "error", "cancelled"]


@dataclass
class _PreparedRun:
    graph: AgentGraph
    input: Command | dict[str, Any]
    config: RunnableConfig
    run_id: UUID
    thread_id: str
    model: str
    run_logger: AgentRunLogger
    started: float = field(default_factory=time.perf_counter)


class AgentService:
    def __init__(
        self,
        registry: AgentRegistry,
        settings: Settings,
        callbacks: Sequence[BaseCallbackHandler] = (),
        tracing_callbacks: Callable[[], list[BaseCallbackHandler]] = list,
    ) -> None:
        """
        callbacks: 모든 실행에 붙일 고정 LangChain 콜백.
        tracing_callbacks: 실행마다 새 트레이서를 만드는 팩토리 (LangSmith: app.core.tracing).
        """
        self._registry = registry
        self._settings = settings
        self._callbacks = list(callbacks)
        self._tracing_callbacks = tracing_callbacks

    @staticmethod
    def resolve_end_user(authenticated_user_id: str | None, user_input: UserInput) -> EndUser:
        """인증된 ID > 요청 body의 user_id(검증 안 됨) > anonymous 순으로 사용자를 정한다."""
        if authenticated_user_id:
            return EndUser(id=authenticated_user_id, source="auth")
        if user_input.user_id:
            return EndUser(id=user_input.user_id, source="client")
        return EndUser(id=ANONYMOUS_USER_ID, source="anonymous")

    def list_agents(self) -> AgentsInfoResponse:
        return AgentsInfoResponse(
            agents=[
                AgentInfo(key=agent_id, description=agent.description)
                for agent_id, agent in self._registry.items(chat_only=True)
            ],
            models=sorted(self._settings.available_models),
            default_model=self._settings.DEFAULT_MODEL,
        )

    async def invoke(self, agent_id: str, user_input: UserInput, end_user: EndUser) -> ChatMessage:
        run = await self._prepare(agent_id, user_input, end_user)
        status: RunStatus = "error"
        error: BaseException | None = None
        try:
            events: list[tuple[str, Any]] = await run.graph.ainvoke(
                run.input, config=run.config, stream_mode=["updates", "values"]
            )
            _, last = events[-1]
            # interrupt로 멈춘 경우 마지막 이벤트에 __interrupt__가 실린다.
            if "__interrupt__" in last:
                status = "interrupted"
                message = langchain_to_chat_message(
                    AIMessage(content=last["__interrupt__"][0].value)
                )
            else:
                status = "ok"
                message = langchain_to_chat_message(last["messages"][-1])
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:
            error = exc
            raise
        finally:
            self._log_run(run, mode="invoke", status=status, error=error)
        message.run_id = str(run.run_id)
        message.thread_id = run.thread_id
        return message

    async def stream(
        self, agent_id: str, user_input: StreamInput, end_user: EndUser
    ) -> AsyncIterator[StreamEvent]:
        """검증(에이전트/모델/config)을 먼저 끝낸 뒤 이벤트 이터레이터를 돌려준다."""
        run = await self._prepare(agent_id, user_input, end_user)
        return self._stream_events(run, user_input)

    async def _stream_events(
        self, run: _PreparedRun, user_input: StreamInput
    ) -> AsyncIterator[StreamEvent]:
        status: RunStatus = "ok"
        error: BaseException | None = None
        try:
            async for _, mode, event in run.graph.astream(
                run.input,
                config=run.config,
                stream_mode=["updates", "messages", "custom"],
                subgraphs=True,
            ):
                if mode == "updates" and "__interrupt__" in event:
                    status = "interrupted"
                if mode in ("updates", "custom"):
                    messages = self._messages_from_updates(event) if mode == "updates" else [event]
                    for message in messages:
                        try:
                            chat_message = langchain_to_chat_message(message)
                        except ValueError:
                            logger.exception("Unsupported message in stream")
                            yield StreamEvent(type="error", content="Unexpected error")
                            continue
                        # LangGraph가 입력 메시지를 다시 내보내므로 제외
                        if chat_message.type == "human" and chat_message.content == (
                            user_input.message
                        ):
                            continue
                        chat_message.run_id = str(run.run_id)
                        chat_message.thread_id = run.thread_id
                        yield StreamEvent(type="message", content=chat_message)
                elif mode == "messages" and user_input.stream_tokens:
                    msg, metadata = event
                    if "skip_stream" in metadata.get("tags", []):
                        continue
                    if not isinstance(msg, AIMessageChunk):
                        continue
                    content = remove_tool_calls(msg.content)
                    if content:
                        yield StreamEvent(
                            type="token", content=convert_message_content_to_string(content)
                        )
        except (asyncio.CancelledError, GeneratorExit):
            # 클라이언트가 SSE 연결을 끊음
            status = "cancelled"
            raise
        except Exception as exc:
            status, error = "error", exc
            logger.exception("Error while streaming agent response")
            yield StreamEvent(type="error", content="Internal server error")
        finally:
            self._log_run(run, mode="stream", status=status, error=error)

    async def run_state(
        self,
        agent_id: str,
        input_state: dict[str, Any],
        *,
        end_user: EndUser,
        model: AllModelEnum | None = None,
        thread_id: str | None = None,
        run_id: UUID | None = None,
        on_custom: Callable[[Any], Awaitable[None]] | None = None,
        max_concurrency: int | None = None,
        agent_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """서비스가 만든 입력 state로 그래프를 끝까지 돌리고 마지막 state를 돌려준다.

        RCA처럼 백그라운드로 도는 에이전트용. 진행 단계(`emit_step`)는 `on_custom`으로 받는다.
        로그·LangSmith 설정은 대화형 실행과 같다 (`agent run finished`, mode=background).
        """
        graph = self._registry.get(agent_id)
        if model is not None and model not in self._settings.available_models:
            raise ModelNotAvailableError(model)
        run = self._build_run(
            graph,
            agent_id,
            model=model,
            thread_id=thread_id,
            run_id=run_id,
            end_user=end_user,
            agent_config=agent_config or {},
            run_input=input_state,
        )
        if max_concurrency is not None:
            run.config["max_concurrency"] = max_concurrency
        status: RunStatus = "error"
        error: BaseException | None = None
        last: dict[str, Any] = {}
        try:
            async for mode, event in run.graph.astream(
                run.input, config=run.config, stream_mode=["custom", "values"]
            ):
                if mode == "values":
                    last = event
                elif on_custom is not None:
                    await on_custom(event)
            status = "ok"
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:
            error = exc
            raise
        finally:
            self._log_run(run, mode="background", status=status, error=error)
        return last

    @staticmethod
    def _log_run(
        run: _PreparedRun,
        *,
        mode: Literal["invoke", "stream", "background"],
        status: RunStatus,
        error: BaseException | None,
    ) -> None:
        """실행 1건당 요약 1줄 (메시지 내용 제외). agent/thread/run id는 log context로 붙는다."""
        fields: dict[str, Any] = {
            "mode": mode,
            "status": status,
            "model": run.model,
            "duration_ms": round((time.perf_counter() - run.started) * 1000, 1),
            **run.run_logger.summary(),
        }
        if error is not None:
            fields["error_type"] = type(error).__name__
        level = logging.ERROR if status == "error" else logging.INFO
        logger.log(level, "agent run finished", extra=fields)

    @staticmethod
    def _messages_from_updates(event: dict[str, Any]) -> list[Any]:
        messages: list[Any] = []
        for node, updates in event.items():
            if node == "__interrupt__":
                messages.extend(AIMessage(content=i.value) for i in updates)
                continue
            messages.extend((updates or {}).get("messages", []))
        return messages

    async def _prepare(
        self, agent_id: str, user_input: UserInput, end_user: EndUser
    ) -> _PreparedRun:
        graph = self._registry.get_chat(agent_id)

        if user_input.model is not None and user_input.model not in (
            self._settings.available_models
        ):
            raise ModelNotAvailableError(user_input.model)
        if overlap := RESERVED_CONFIG_KEYS & user_input.agent_config.keys():
            raise ReservedConfigKeyError(overlap)

        run = self._build_run(
            graph,
            agent_id,
            model=user_input.model,
            thread_id=user_input.thread_id,
            run_id=None,
            end_user=end_user,
            agent_config=user_input.agent_config,
            run_input={"messages": [HumanMessage(content=user_input.message)]},
        )
        # 이전 실행이 interrupt로 멈춰 있으면 이번 입력을 resume 값으로 사용한다.
        if graph.checkpointer:
            state = await graph.aget_state(config=run.config)
            if any(task.interrupts for task in state.tasks):
                run.input = Command(resume=user_input.message)
        return run

    def _build_run(
        self,
        graph: AgentGraph,
        agent_id: str,
        *,
        model: AllModelEnum | None,
        thread_id: str | None,
        run_id: UUID | None,
        end_user: EndUser,
        agent_config: dict[str, Any],
        run_input: Command | dict[str, Any],
    ) -> _PreparedRun:
        """RunnableConfig(configurable·LangSmith 메타데이터·콜백) 조립, log context 묶기."""
        run_id = run_id or uuid4()
        thread_id = thread_id or str(uuid4())
        model = model or self._settings.DEFAULT_MODEL
        # 장기 메모리(store) 네임스페이스. 익명 사용자끼리 메모리가 섞이지 않게 실행마다 분리한다.
        memory_user_id = (
            f"{ANONYMOUS_USER_ID}:{uuid4()}" if end_user.source == "anonymous" else end_user.id
        )
        # 이후 이 요청에서 남는 모든 로그(그래프 노드 안 포함)에 붙는다.
        bind_log_context(
            agent_id=agent_id, thread_id=thread_id, run_id=str(run_id), user_id=end_user.id
        )

        configurable: dict[str, Any] = {
            **agent_config,
            "thread_id": thread_id,
            "user_id": memory_user_id,
            "model": model,
        }
        run_logger = AgentRunLogger()
        config = RunnableConfig(
            run_name=agent_id,
            run_id=run_id,  # LangSmith 루트 run id = 로그의 run_id
            # 사용자 ID는 tag에 넣지 않는다 (카디널리티). LangSmith에서는 metadata.user_id로 필터.
            tags=[f"agent:{agent_id}", f"env:{self._settings.APP_ENV}"],
            metadata={
                "agent_id": agent_id,
                "thread_id": thread_id,  # LangSmith Threads 뷰 그룹 키
                "user_id": end_user.id,
                "user_id_source": end_user.source,
                "model": str(model),
                "request_id": get_log_context().get("request_id"),
            },
            configurable=configurable,
            callbacks=[run_logger, *self._callbacks, *self._tracing_callbacks()],
        )

        return _PreparedRun(
            graph=graph,
            input=run_input,
            config=config,
            run_id=run_id,
            thread_id=thread_id,
            model=str(model),
            run_logger=run_logger,
        )
