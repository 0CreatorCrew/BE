"""물어보기(Chat) 그래프 state.

서비스가 입력 필드(`chat_context`, `question`, `history`, `prior`)를 넣어 실행하고,
끝나면 `result`(ChatResult)를 SSE `done`으로 보낸다.
공용 툴은 `InjectedState(CONTEXT_KEY)`로 컨텍스트만 읽는다 — state의 다른 필드와 무관하다.
"""

import operator
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.schemas.chat import ChatContext, ChatIssue, ChatResult, ChatTurn
from app.schemas.chat_agent import ChatPlan, ChatTargets
from app.schemas.investigation import AgentStep, InvestigationContext

CONTEXT_KEY = "chat_context"

type ChatRoute = Literal["direct", "agent"]


class ChatState(TypedDict, total=False):
    # 입력 (서비스가 넣는다)
    chat_context: InvestigationContext
    question: str
    history: list[ChatTurn]
    prior: ChatContext | None
    # 진행
    plan: ChatPlan  # 질문 이해 (LLM)
    targets: ChatTargets  # 질문 + 이전 맥락으로 확정한 대상 (결정적)
    route: ChatRoute
    needs_clarification: bool
    direct_answer: str  # route=direct일 때의 결정적 답 (확인 질문, 배치 없음, 원인 확정 불가)
    issues: Annotated[list[ChatIssue], operator.add]
    messages: Annotated[list[AnyMessage], add_messages]  # 툴 루프
    tool_calls_used: int
    answer: str
    # 출력
    result: ChatResult
    steps: Annotated[list[AgentStep], operator.add]
