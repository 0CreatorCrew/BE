"""RCA 그래프 state.

서비스가 `rca_context`(InvestigationContext)만 넣어 실행하고, 끝나면 `result`(RcaResult)를 저장한다.
공용 툴은 `InjectedState(CONTEXT_KEY)`로 컨텍스트만 읽는다 — state의 다른 필드와 무관하다.
"""

import operator
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.schemas.investigation import AgentStep, InvestigationContext
from app.schemas.rca_agent import (
    CauseGroup,
    FiveWhyChain,
    Hypothesis,
    HypothesisAssessment,
    RcaResult,
    Screening,
    StatSupport,
)

CONTEXT_KEY = "rca_context"


class RcaState(TypedDict, total=False):
    rca_context: InvestigationContext  # 입력. 서비스가 넣는다
    messages: Annotated[list[AnyMessage], add_messages]  # 끝에 한 줄 요약 AIMessage
    screening: Screening  # 1 자료 모으기
    hypotheses: list[Hypothesis]  # 2 가설 세우기
    five_whys: Annotated[list[FiveWhyChain], operator.add]  # 3 5 Why (가설별 팬인)
    stat_support: dict[str, StatSupport]  # 4 수율과의 관계 (가설 코드 →)
    cause_groups: list[CauseGroup]  # 5 겹치는지 확인
    assessments: list[HypothesisAssessment]  # 6 원인 번호 매기기
    result: RcaResult  # 최종. 서비스가 이것으로 저장한다
    steps: Annotated[list[AgentStep], operator.add]  # emit_step 반환값


class FiveWhyTask(TypedDict):
    """5 Why 노드 하나의 입력 (Send 페이로드)."""

    rca_context: Any
    screening: Screening
    hypothesis: Hypothesis
