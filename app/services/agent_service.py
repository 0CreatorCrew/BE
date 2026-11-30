import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from app.agents import AgentGraph, AgentRegistry
from app.agents.messages import (
    convert_message_content_to_string,
    langchain_to_chat_message,
    remove_tool_calls,
)
from app.core.config import Settings
from app.core.exceptions import ModelNotAvailableError, ReservedConfigKeyError
from app.schemas.agent import (
    AgentInfo,
    AgentsInfoResponse,
    ChatMessage,
    StreamEvent,
    StreamInput,
    UserInput,
)

logger = logging.getLogger(__name__)

RESERVED_CONFIG_KEYS = {"thread_id", "user_id", "model"}


@dataclass
class _PreparedRun:
    graph: AgentGraph
    input: Command | dict[str, Any]
    config: RunnableConfig
    run_id: UUID
    thread_id: str


class AgentService:
    def __init__(self, registry: AgentRegistry, settings: Settings) -> None:
        self._registry = registry
        self._settings = settings

    def list_agents(self) -> AgentsInfoResponse:
        return AgentsInfoResponse(
            agents=[
                AgentInfo(key=agent_id, description=agent.description)
                for agent_id, agent in self._registry.items()
            ],
            models=sorted(self._settings.available_models),
            default_model=self._settings.DEFAULT_MODEL,
        )

    async def invoke(self, agent_id: str, user_input: UserInput) -> ChatMessage:
        run = await self._prepare(agent_id, user_input)
        events: list[tuple[str, Any]] = await run.graph.ainvoke(
            run.input, config=run.config, stream_mode=["updates", "values"]
        )
        _, last = events[-1]
        # interrupt로 멈춘 경우 마지막 이벤트에 __interrupt__가 실린다.
        if "__interrupt__" in last:
            message = langchain_to_chat_message(AIMessage(content=last["__interrupt__"][0].value))
        else:
            message = langchain_to_chat_message(last["messages"][-1])
        message.run_id = str(run.run_id)
        message.thread_id = run.thread_id
        return message

    async def stream(self, agent_id: str, user_input: StreamInput) -> AsyncIterator[StreamEvent]:
        """검증(에이전트/모델/config)을 먼저 끝낸 뒤 이벤트 이터레이터를 돌려준다."""
        run = await self._prepare(agent_id, user_input)
        return self._stream_events(run, user_input)

    async def _stream_events(
        self, run: _PreparedRun, user_input: StreamInput
    ) -> AsyncIterator[StreamEvent]:
        try:
            async for _, mode, event in run.graph.astream(
                run.input,
                config=run.config,
                stream_mode=["updates", "messages", "custom"],
                subgraphs=True,
            ):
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
        except Exception:
            logger.exception("Error while streaming agent response")
            yield StreamEvent(type="error", content="Internal server error")

    @staticmethod
    def _messages_from_updates(event: dict[str, Any]) -> list[Any]:
        messages: list[Any] = []
        for node, updates in event.items():
            if node == "__interrupt__":
                messages.extend(AIMessage(content=i.value) for i in updates)
                continue
            messages.extend((updates or {}).get("messages", []))
        return messages

    async def _prepare(self, agent_id: str, user_input: UserInput) -> _PreparedRun:
        graph = self._registry.get(agent_id)

        if user_input.model is not None and user_input.model not in (
            self._settings.available_models
        ):
            raise ModelNotAvailableError(user_input.model)
        if overlap := RESERVED_CONFIG_KEYS & user_input.agent_config.keys():
            raise ReservedConfigKeyError(overlap)

        run_id = uuid4()
        thread_id = user_input.thread_id or str(uuid4())
        user_id = user_input.user_id or str(uuid4())
        configurable: dict[str, Any] = {
            **user_input.agent_config,
            "thread_id": thread_id,
            "user_id": user_id,
            "model": user_input.model or self._settings.DEFAULT_MODEL,
        }
        config = RunnableConfig(
            configurable=configurable,
            metadata={"user_id": user_id, "agent_id": agent_id},
            run_id=run_id,
        )

        # 이전 실행이 interrupt로 멈춰 있으면 이번 입력을 resume 값으로 사용한다.
        run_input: Command | dict[str, Any] = {
            "messages": [HumanMessage(content=user_input.message)]
        }
        if graph.checkpointer:
            state = await graph.aget_state(config=config)
            if any(task.interrupts for task in state.tasks):
                run_input = Command(resume=user_input.message)

        return _PreparedRun(
            graph=graph, input=run_input, config=config, run_id=run_id, thread_id=thread_id
        )
