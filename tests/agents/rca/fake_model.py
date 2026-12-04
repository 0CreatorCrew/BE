"""RCA 그래프 테스트용 대본 모델. 툴·통계는 실제로 돌고 LLM 응답만 정해진 값으로 바꾼다."""

import re
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

type Structured = Callable[[list[BaseMessage]], BaseModel]
type ToolTurn = Callable[[str, list[BaseMessage]], AIMessage]

_CODE = re.compile(r"\[가설 (H\d+)\]")


def hypothesis_code(messages: list[BaseMessage]) -> str:
    for m in messages:
        if isinstance(m, HumanMessage) and (match := _CODE.search(str(m.content))):
            return match.group(1)
    raise AssertionError("no hypothesis code in messages")


def tool_results(messages: list[BaseMessage]) -> list[ToolMessage]:
    return [m for m in messages if isinstance(m, ToolMessage)]


class ScriptedModel:
    """`bind_tools`·`with_structured_output`만 흉내 낸다 (노드가 쓰는 부분)."""

    def __init__(self, structured: dict[type[BaseModel], Structured], tool_turn: ToolTurn) -> None:
        self.structured = structured
        self.tool_turn = tool_turn
        self.bound_tools: dict[str, list[str]] = {}

    def bind_tools(self, tools: list[Any]) -> RunnableLambda:
        names = [t.name for t in tools]

        async def run(messages: list[BaseMessage]) -> AIMessage:
            code = hypothesis_code(messages)
            self.bound_tools[code] = names
            return self.tool_turn(code, messages)

        return RunnableLambda(run)

    def with_structured_output(self, schema: type[BaseModel]) -> RunnableLambda:
        async def run(messages: list[BaseMessage]) -> BaseModel:
            return self.structured[schema](messages)

        return RunnableLambda(run)
