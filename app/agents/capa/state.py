"""CAPA 그래프 state.

안 하나(원인 × 조치 유형)의 흐름이 thread 하나다. 초안 → 사람 검토 → 평가 계획 → 사람 검토 →
조치 대기(CAPA 보고서 승인 + 모든 조치 완료) → 유효성 평가 → 사람 검토 → 완료.
state는 checkpointer에 남으므로 값은 dict·문자열만 둔다 (pydantic 객체는 msgpack 경고).
`capa_context`(큰 배치 컨텍스트)는 쓰는 동안만 있고 `write`가 비운다 — 서비스가 실행·재개 때마다
다시 넣는다. 공용 툴은 `InjectedState(CONTEXT_KEY)`로 컨텍스트만 읽는다.
"""

from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.schemas.capa_agent import CapaCause, CapaItemResult, CapaTask

CONTEXT_KEY = "capa_context"

type FlowStage = Literal["초안", "평가 계획", "유효성 평가", "완료"]
type FlowStatus = Literal["작성 중", "검토 대기", "재시도 대기", "조치 대기", "완료"]


class CapaFlowState(TypedDict, total=False):
    # 고정 (서비스가 처음 넣는다)
    cause: dict[str, Any]  # CapaCause
    action_type: str
    # 흐름
    stage: FlowStage
    status: FlowStatus
    revision: dict[str, int]  # 단계 → 마지막 검토 대기 버전
    current: dict[str, Any] | None  # 검토 중인 안 (CapaItemResult)
    approved: dict[str, dict[str, Any]]  # 단계 → 승인된 안 (CapaItemResult)
    rejected: dict[str, Any] | None  # 직전 반려 (RejectedRevision). 다시 쓸 때 LLM에 준다
    error: str | None  # 작성 실패 사유 (정해진 문구)
    # 임시 (실행·재개마다 서비스가 넣는다)
    capa_context: Any  # InvestigationContext
    notes: list[str]  # 안을 쓸 때 참고할 사실 (조사 데이터 요약 등). 수치 검증에도 쓴다
    eval_batches: list[dict[str, Any]]  # 유효성 평가: 조치 후 배치 행 (order_id·step_no·수율·하한)
    confirmed: dict[str, Any] | None  # 유효성 평가: 확정된 capa_action 글 칸 (사람이 고친 값)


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
