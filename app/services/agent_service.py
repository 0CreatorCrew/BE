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
from langgraph.types import Command, Durability

from app.agents import AgentGraph, AgentRegistry
from app.agents.callbacks import AgentRunLogger
from app.agents.messages import (
    convert_message_content_to_string,
    langchain_to_chat_message,
    remove_tool_calls,
)
from app.agents.model_routing import MODELS_KEY
from app.agents.progress import SKIP_STREAM_TAG
from app.core.config import Settings
from app.core.exceptions import ReservedConfigKeyError
from app.core.llm_models import ModelSpec, ModelTier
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

RESERVED_CONFIG_KEYS = {"thread_id", "user_id", "model", MODELS_KEY}
ANONYMOUS_USER_ID = "anonymous"


def _spec_label(spec: ModelSpec) -> str:
    """`gpt-6-luna` 또는 `gpt-6-luna/low`."""
    effort = f"/{spec.reasoning_effort}" if spec.reasoning_effort else ""
    return f"{spec.model}{effort}"


type RunStatus = Literal["ok", "interrupted", "error", "cancelled"]
type RunMode = Literal["invoke", "stream", "background", "state_stream"]


@dataclass(frozen=True)
class StateStreamItem:
    """`stream_state`가 내보내는 항목.

    - custom: 노드의 `emit_step`·`emit_answer` 값 (dict)
    - token: 답변 토큰 (str). `skip_stream` 태그가 붙은 LLM 호출은 빠진다
    - values: 단계(superstep)마다의 전체 state (dict). 그래프가 끝나기 전에 출력이 나오는지 볼 때
    """

    kind: Literal["custom", "token", "values"]
    data: Any


@dataclass(frozen=True)
class ThreadState:
    """checkpointer에 남은 thread 하나 (`AgentService.get_thread`)."""

    values: dict[str, Any] = field(default_factory=dict)
    interrupts: list[Any] = field(default_factory=list)
    """멈춘 곳의 `interrupt()` 값들. 비어 있으면 멈춰 있지 않다."""
    next: tuple[str, ...] = ()
    """다음에 돌 노드. 멈추지도 끝나지도 않았는데 남아 있으면 실행 도중 실패한 thread다."""


@dataclass
class PreparedRun:
    """검증·구성이 끝난 실행 1건. 입력 state 실행은 서비스가 들고 있다가 `stream_state`에 넘긴다."""

    graph: AgentGraph
    input: Command | dict[str, Any]
    config: RunnableConfig
    run_id: UUID
    thread_id: str
    model: str
    run_logger: AgentRunLogger
    started: float = field(default_factory=time.perf_counter)
    durability: Durability | None = None
    """checkpoint 저장 시점. None이면 LangGraph 기본(async, 단계마다)."""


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
        return AgentService.end_user_from(authenticated_user_id, user_input.user_id)

    @staticmethod
    def end_user_from(authenticated_user_id: str | None, client_user_id: str | None) -> EndUser:
        """`resolve_end_user`와 같은 규칙. 요청 모델이 UserInput이 아닌 전용 엔드포인트용."""
        if authenticated_user_id:
            return EndUser(id=authenticated_user_id, source="auth")
        if client_user_id:
            return EndUser(id=client_user_id, source="client")
        return EndUser(id=ANONYMOUS_USER_ID, source="anonymous")

    def list_agents(self) -> AgentsInfoResponse:
        return AgentsInfoResponse(
            agents=[
                AgentInfo(key=agent_id, description=agent.description)
                for agent_id, agent in self._registry.items(chat_only=True)
            ],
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
        """검증(에이전트/config)을 먼저 끝낸 뒤 이벤트 이터레이터를 돌려준다."""
        run = await self._prepare(agent_id, user_input, end_user)
        return self._stream_events(run, user_input)

    async def _stream_events(
        self, run: PreparedRun, user_input: StreamInput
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
                    if SKIP_STREAM_TAG in metadata.get("tags", []):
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
        input_state: dict[str, Any] | Command | None,
        *,
        end_user: EndUser,
        thread_id: str | None = None,
        run_id: UUID | None = None,
        on_custom: Callable[[Any], Awaitable[None]] | None = None,
        max_concurrency: int | None = None,
        agent_config: dict[str, Any] | None = None,
        durability: Durability | None = None,
    ) -> dict[str, Any]:
        """서비스가 만든 입력 state로 그래프를 끝까지(또는 `interrupt`까지) 돌리고 마지막 state를
        돌려준다. `input_state`가 `Command`면 그 thread의 멈춘 곳에서, `None`이면 다음 노드부터
        이어 간다.

        RCA처럼 백그라운드로 도는 에이전트용. 진행 단계(`emit_step`)는 `on_custom`으로 받는다.
        멈춘 곳(interrupt)은 `get_thread`로 읽는다.
        로그·LangSmith 설정은 대화형 실행과 같다 (`agent run finished`, mode=background).
        """
        graph = self._registry.get(agent_id)
        run = self._build_run(
            graph,
            agent_id,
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
                run.input,
                config=run.config,
                stream_mode=["custom", "values"],
                durability=durability if run.graph.checkpointer else None,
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

    def check_runnable(self, agent_id: str) -> None:
        """에이전트가 있고(404) 로드됐는지(503).

        입력 state를 만들기(DB 조회 등) 전에 부른다.
        """
        self._registry.get(agent_id)

    def prepare_state(
        self,
        agent_id: str,
        input_state: dict[str, Any],
        *,
        end_user: EndUser,
        agent_config: dict[str, Any] | None = None,
        thread_id: str | None = None,
        durability: Durability | None = None,
    ) -> PreparedRun:
        """입력 state 실행을 검증·구성한다.

        `thread_id`를 주면 checkpointer가 있는 에이전트는 그 thread의 state에 이어서 실행한다.
        `durability="exit"`면 실행이 끝날 때 한 번만 저장한다 (중간 state·실패한 실행은 남지 않음).

        스트림을 열기 전에 끝내므로 검증 오류는 일반 JSON 응답(404/503)으로 나간다.
        """
        self.check_runnable(agent_id)
        run = self._build_run(
            self._registry.get(agent_id),
            agent_id,
            thread_id=thread_id,
            run_id=None,
            end_user=end_user,
            agent_config=agent_config or {},
            run_input=input_state,
        )
        if run.graph.checkpointer:  # checkpointer가 없으면 저장할 것도 없다 (LangGraph 경고)
            run.durability = durability
        return run

    async def get_state(self, agent_id: str, thread_id: str) -> dict[str, Any]:
        """checkpointer에 저장된 thread의 마지막 state 값. 없거나 메모리가 없는 에이전트면 {}."""
        return (await self.get_thread(agent_id, thread_id)).values

    async def get_thread(self, agent_id: str, thread_id: str) -> ThreadState:
        """thread의 state·멈춘 곳(interrupt 값)·다음 노드. 없는 thread는 빈 값."""
        graph = self._registry.get(agent_id)
        if not graph.checkpointer:
            return ThreadState()
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        return ThreadState(
            values=dict(snapshot.values or {}),
            interrupts=[i.value for i in snapshot.interrupts],
            next=tuple(snapshot.next),
        )

    async def put_thread(
        self, agent_id: str, thread_id: str, values: dict[str, Any], *, as_node: str
    ) -> None:
        """thread에 state를 쓴다. `as_node`가 낸 값처럼 기록되어 다음 노드는 그 노드의 엣지가
        정한다.
        이어 가려면 `run_state(None)`(그대로) 또는 `run_state(Command(update=…))`."""
        graph = self._registry.get(agent_id)
        if graph.checkpointer:
            config = {"configurable": {"thread_id": thread_id}}
            await graph.aupdate_state(config, values, as_node=as_node)

    async def delete_thread(self, agent_id: str, thread_id: str) -> None:
        graph = self._registry.get(agent_id)
        if graph.checkpointer:
            await graph.checkpointer.adelete_thread(thread_id)

    async def stream_state(self, run: PreparedRun) -> AsyncIterator[StateStreamItem]:
        """`prepare_state`로 만든 실행을 돌리며 진행(custom)·답변 토큰·단계별 state를 내보낸다.

        물어보기처럼 입력 state가 필요하고 답을 토큰으로 보여 주는 에이전트용.
        마지막 `values`가 최종 state다. 출력이 나온 뒤에도 그래프가 더 돌 수 있다(예: 대화 압축).
        예외는 그대로 올린다 — 호출하는 서비스가 자기 이벤트 형식의 오류로 바꾼다.
        로그는 `agent run finished`(mode=state_stream) 1줄.
        """
        status: RunStatus = "error"
        error: BaseException | None = None
        try:
            async for mode, event in run.graph.astream(
                run.input,
                config=run.config,
                stream_mode=["custom", "messages", "values"],
                durability=run.durability,
            ):
                if mode == "values":
                    yield StateStreamItem(kind="values", data=event)
                elif mode == "custom":
                    yield StateStreamItem(kind="custom", data=event.content[0])
                else:
                    msg, metadata = event
                    if SKIP_STREAM_TAG in metadata.get("tags", []):
                        continue
                    if not isinstance(msg, AIMessageChunk):
                        continue
                    content = remove_tool_calls(msg.content)
                    if content:
                        yield StateStreamItem(
                            kind="token", data=convert_message_content_to_string(content)
                        )
            status = "ok"
        except (asyncio.CancelledError, GeneratorExit):
            status = "cancelled"
            raise
        except Exception as exc:
            error = exc
            raise
        finally:
            self._log_run(run, mode="state_stream", status=status, error=error)

    @staticmethod
    def _log_run(
        run: PreparedRun,
        *,
        mode: RunMode,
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
    ) -> PreparedRun:
        graph = self._registry.get_chat(agent_id)

        if overlap := RESERVED_CONFIG_KEYS & user_input.agent_config.keys():
            raise ReservedConfigKeyError(overlap)

        run = self._build_run(
            graph,
            agent_id,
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
        thread_id: str | None,
        run_id: UUID | None,
        end_user: EndUser,
        agent_config: dict[str, Any],
        run_input: Command | dict[str, Any] | None,
    ) -> PreparedRun:
        """RunnableConfig(configurable·LangSmith 메타데이터·콜백) 조립, log context 묶기."""
        run_id = run_id or uuid4()
        thread_id = thread_id or str(uuid4())
        # 요청이 고를 수 없다. 작업별 모델은 설정의 등급이 정한다 (app/agents/model_routing.py).
        model = self._settings.DEFAULT_MODEL
        routes = self._settings.model_routes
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
            MODELS_KEY: {str(task): spec.to_config() for task, spec in routes.items()},
        }
        run_logger = AgentRunLogger(self._settings.MODEL_PRICING)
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
                # 등급 → 모델 (LangSmith에서 어떤 조합으로 돈 실행인지 구별)
                "models": {
                    str(tier): _spec_label(self._settings.tier_spec(tier)) for tier in ModelTier
                },
                "model_overrides": {
                    str(task): str(name)
                    for task, name in self._settings.MODEL_TASK_OVERRIDES.items()
                },
                "request_id": get_log_context().get("request_id"),
            },
            configurable=configurable,
            callbacks=[run_logger, *self._callbacks, *self._tracing_callbacks()],
        )

        return PreparedRun(
            graph=graph,
            input=run_input,
            config=config,
            run_id=run_id,
            thread_id=thread_id,
            model=str(model),
            run_logger=run_logger,
        )
