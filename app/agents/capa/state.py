"""CAPA 그래프 state.

서비스가 `capa_context`(InvestigationContext), 채택 근본원인(`causes`), 쓸 안(`tasks`)을 넣어
실행하고, 끝나면 `result`(CapaResult)를 저장한다. 공용 툴은 `InjectedState(CONTEXT_KEY)`로
컨텍스트만 읽는다 — state의 다른 필드와 무관하다.
"""

import operator
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.schemas.capa_agent import (
    CapaCause,
    CapaFailure,
    CapaItemResult,
    CapaResult,
    CapaTask,
)
from app.schemas.investigation import AgentStep, InvestigationContext

CONTEXT_KEY = "capa_context"


class CapaState(TypedDict, total=False):
    capa_context: InvestigationContext  # 입력. 서비스가 넣는다
    causes: list[CapaCause]  # 입력. 채택 근본원인
    tasks: list[CapaTask]  # 입력. 이번에 쓸 안 (원인 × 조치 유형 × 단계)
    notes: list[str]  # 입력. 안을 쓸 때 참고할 사실 (조사 데이터 요약 등). 수치 검증에도 쓴다
    items: Annotated[list[CapaItemResult], operator.add]  # 안별 결과 (팬인)
    failures: Annotated[list[CapaFailure], operator.add]
    steps: Annotated[list[AgentStep], operator.add]  # emit_step 반환값
    result: CapaResult  # 최종. 서비스가 이것으로 저장한다


class WriteTask(TypedDict):
    """안 하나를 쓰는 노드의 입력 (Send 페이로드)."""

    capa_context: Any
    cause: CapaCause
    task: CapaTask
    notes: list[str]


class WriteState(TypedDict, total=False):
    """안 하나를 쓰는 서브그래프 state. 메시지는 서브그래프 안에만 있고 부모로 섞이지 않는다."""

    capa_context: Any
    cause: CapaCause
    task: CapaTask
    notes: list[str]
    messages: Annotated[list[AnyMessage], add_messages]
    tool_calls_used: int
    draft: Any  # ActionDraft | PlanDraft
    feedback: dict[str, Any] | None  # 직전 검증 거부 내용 (다시 쓸 때 LLM에 준다)
    attempts: int
    item: CapaItemResult | None
    error: str | None
