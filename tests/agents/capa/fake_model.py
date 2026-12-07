"""CAPA 그래프 테스트용 대본 모델. 툴·검증은 실제로 돌고 LLM 응답만 정해진 값으로 바꾼다."""

import asyncio
import re
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import BaseModel

from app.agents import Agent, AgentRegistry
from app.agents.capa.graph import build_capa_graph

type TaskKey = tuple[int, str, str]
"""(원인 번호, 조치 유형, 단계). 첫 사용자 메시지의 `[작업 …]` 머리표에서 읽는다."""
type Structured = Callable[[TaskKey, list[BaseMessage]], BaseModel]
type ToolTurn = Callable[[TaskKey, list[BaseMessage]], AIMessage]

_MARKER = re.compile(r"\[작업 (\d+) (시정조치|예방조치) (초안|평가 계획|유효성 평가)\]")


def task_key(messages: list[BaseMessage]) -> TaskKey:
    for m in messages:
        if isinstance(m, HumanMessage) and (match := _MARKER.search(str(m.content))):
            return int(match.group(1)), match.group(2), match.group(3)
    raise AssertionError("no task marker in messages")


def tool_results(messages: list[BaseMessage]) -> list[ToolMessage]:
    return [m for m in messages if isinstance(m, ToolMessage)]


class ScriptedCapaModel:
    """`bind_tools`·`with_structured_output`만 흉내 낸다 (노드가 쓰는 부분)."""

    def __init__(
        self,
        structured: dict[type[BaseModel], Structured],
        tool_turn: ToolTurn,
        *,
        delay: float = 0.0,
    ) -> None:
        self.structured = structured
        self.tool_turn = tool_turn
        self.delay = delay
        self.active = 0
        self.max_active = 0
        """동시에 `bind_tools` 호출 안에 있던 안의 최대 수 (동시 실행 제한 확인용)."""
        self.bound_tools: dict[TaskKey, list[str]] = {}
        self.structured_calls: list[tuple[TaskKey, list[BaseMessage]]] = []

    def bind_tools(self, tools: list[Any]) -> RunnableLambda:
        names = [t.name for t in tools]

        async def run(messages: list[BaseMessage]) -> AIMessage:
            key = task_key(messages)
            self.bound_tools[key] = names
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            try:
                if self.delay:
                    await asyncio.sleep(self.delay)
            finally:
                self.active -= 1
            return self.tool_turn(key, messages)

        return RunnableLambda(run)

    def with_structured_output(self, schema: type[BaseModel]) -> RunnableLambda:
        async def run(messages: list[BaseMessage]) -> BaseModel:
            key = task_key(messages)
            self.structured_calls.append((key, messages))
            return self.structured[schema](key, messages)

        return RunnableLambda(run)


def capa_registry(
    scripted: ScriptedCapaModel, checkpointer: BaseCheckpointSaver | None = None
) -> AgentRegistry:
    """대본 모델로 만든 CAPA 흐름 그래프만 등록한 레지스트리. lifespan처럼 메모리를 붙인다
    (기본 InMemorySaver)."""
    registry = AgentRegistry()
    registry.register(
        "capa",
        Agent(
            description="test",
            graph_like=build_capa_graph(lambda _name: scripted),
            chat=False,
            memory=True,
        ),
    )
    registry.attach_memory(checkpointer or InMemorySaver(), InMemoryStore())
    return registry
