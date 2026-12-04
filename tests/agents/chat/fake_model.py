"""Chat 그래프 테스트용 대본 모델. 툴·통계는 실제로 돌고 LLM 응답만 정해진 값으로 바꾼다.

- understand: `with_structured_output(ChatPlan)` → `plan`
- agent: `bind_tools(...)` → `tool_turn(messages)` (툴 결과가 없으면 툴 호출, 있으면 끝)
- respond: `ainvoke(messages)` → `answer(prompt)`.
  `GenericFakeChatModel`로 실제 토큰 스트리밍을 낸다.
- compact: `ainvoke([SystemMessage(SUMMARY_SYSTEM), …])` → `summary(prompt)` (예외를 내면 압축 실패)
"""

import json
import re
from collections.abc import Callable
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig, RunnableLambda
from pydantic import BaseModel

from app.agents.chat.prompts import SUMMARY_SYSTEM
from app.schemas.chat_agent import ChatPlan

type ToolTurn = Callable[[list[BaseMessage]], AIMessage]

_TARGET = re.compile(r"^확정된 대상: (?P<json>\{.*\})$", re.MULTILINE)


def targets_from_task(messages: list[BaseMessage]) -> dict[str, Any]:
    """agent 노드가 넘긴 '확정된 대상' JSON (LLM이 받는 그대로)."""
    for m in messages:
        if isinstance(m, HumanMessage) and (match := _TARGET.search(str(m.content))):
            return json.loads(match["json"])
    raise AssertionError("no targets in agent task")


def tool_results(messages: list[BaseMessage]) -> list[ToolMessage]:
    return [m for m in messages if isinstance(m, ToolMessage)]


def call(name: str, args: dict[str, Any], call_id: str = "c1") -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}]
    )


def one_call(make: Callable[[dict[str, Any]], AIMessage]) -> ToolTurn:
    """툴을 한 번 부르고 결과를 받으면 끝내는 대본. make(확정된 대상) → 툴 호출."""

    def turn(messages: list[BaseMessage]) -> AIMessage:
        if tool_results(messages):
            return AIMessage(content="조회 끝")
        return make(targets_from_task(messages))

    return turn


def no_tools(_messages: list[BaseMessage]) -> AIMessage:
    return AIMessage(content="조회 끝")


class ScriptedChatModel:
    """노드가 쓰는 세 가지(`with_structured_output`, `bind_tools`, `ainvoke`)만 흉내 낸다."""

    def __init__(
        self,
        plan: ChatPlan,
        tool_turn: ToolTurn = no_tools,
        answer: Callable[[str], str] = lambda _prompt: "답변 입니다",
        summary: Callable[[str], str] = lambda _prompt: "요약: 이전 대화",
    ) -> None:
        self.plan = plan
        self.tool_turn = tool_turn
        self.answer = answer
        self.summary = summary
        self.summary_prompts: list[str] = []
        self.understand_prompts: list[str] = []
        self.agent_calls = 0
        self.bound_tools: list[str] = []
        self.respond_prompts: list[str] = []

    @staticmethod
    def done() -> AIMessage:
        """툴 루프를 끝내는 응답."""
        return AIMessage(content="조회 끝")

    def with_structured_output(self, schema: type[BaseModel]) -> RunnableLambda:
        assert schema is ChatPlan

        async def run(messages: list[BaseMessage]) -> BaseModel:
            self.understand_prompts.append(str(messages[-1].content))
            return self.plan

        return RunnableLambda(run)

    def bind_tools(self, tools: list[Any]) -> RunnableLambda:
        self.bound_tools = [t.name for t in tools]

        async def run(messages: list[BaseMessage]) -> AIMessage:
            self.agent_calls += 1
            return self.tool_turn(messages)

        return RunnableLambda(run)

    async def ainvoke(
        self, messages: list[BaseMessage], config: RunnableConfig | None = None
    ) -> AIMessage:
        prompt = str(messages[-1].content)
        if isinstance(messages[0], SystemMessage) and messages[0].content == SUMMARY_SYSTEM:
            self.summary_prompts.append(prompt)
            text = self.summary(prompt)
        else:
            self.respond_prompts.append(prompt)
            text = self.answer(prompt)
        streaming = GenericFakeChatModel(messages=iter([AIMessage(content=text)]))
        return await streaming.ainvoke(messages, config)
