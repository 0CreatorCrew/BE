"""CAPA Agent 그래프의 도메인 모델 (입력 작업, LLM 구조화 출력, 최종 결과).

- `*Draft`: LLM이 `with_structured_output`으로 내는 값. 그대로 믿지 않고 노드가 검증해
  `*Content`로 바꾼다 (인용한 `chunk_id`가 이번 실행에서 성공한 검색 결과에 있는지 등).
- 그 밖의 모델: 그래프 state 값. 서비스는 최종 `CapaResult`만 보고 DB에 저장한다.

API 응답 DTO는 `app.schemas.capa`.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.investigation import Category6M, EvidenceRef

type ActionType = Literal["시정조치", "예방조치"]
"""capa_action.action_type 저장값. 화면의 CA·PA는 `ACTION_CODES`로 바꾼다."""
type Stage = Literal["초안", "평가 계획"]
"""capa_action_revision.stage 값. 초안(조치 내용)과 평가 계획(유효성 평가)은 승인을 따로 받는다."""

ACTION_CODES: dict[ActionType, Literal["CA", "PA"]] = {"시정조치": "CA", "예방조치": "PA"}

NonEmptyText = Annotated[str, Field(min_length=1)]


class CapaCause(BaseModel):
    """CAPA를 쓸 채택 근본원인. `rca_root_cause` 한 행."""

    cause_no: int = Field(ge=1, description="원인 번호. R1=1, R2=2 …")
    category_6m: Category6M
    cause_desc: str = Field(description="근본원인. 인과관계가 드러나는 문장")
    adoption_evidence: str = Field(description="채택 이유 및 검증 근거")


class RejectedRevision(BaseModel):
    """직전에 반려된 안. 같은 내용을 반복하지 않도록 다시 쓸 때 LLM에 넘긴다."""

    reason: str
    fields: dict[str, str] = Field(default_factory=dict, description="반려된 안의 칸 이름 → 내용")


class CapaTask(BaseModel):
    """한 번에 쓸 안 하나: 원인 × 조치 유형 × 단계. 서비스가 만들어 state로 넘긴다."""

    cause_no: int = Field(ge=1)
    action_type: ActionType
    stage: Stage
    approved_action: dict[str, str] | None = Field(
        default=None,
        description="평가 계획 단계에서만: 승인된 조치 내용(action_desc, scope 등)",
    )
    rejected: RejectedRevision | None = None


# ── LLM 구조화 출력 ───────────────────────────────────────────────────────────


class _Draft(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    cause_no: int = Field(ge=1, description="요청받은 원인 번호를 그대로")
    action_type: ActionType = Field(description="요청받은 조치 유형을 그대로")
    rationale: NonEmptyText = Field(description="RCA와 검색 원문이 이 안을 뒷받침하는 이유")
    chunk_ids: list[str] = Field(
        default_factory=list,
        description="직접 근거로 인용하는 검색 결과의 chunk_id. 없으면 빈 목록",
    )


class ActionDraft(_Draft):
    """초안 단계의 LLM 출력."""

    risk_desc: NonEmptyText = Field(
        description="연계 원인 / 위험. 시정조치는 원인 요약, 예방조치는 잠재 위험"
    )
    action_desc: NonEmptyText = Field(
        description="조치 내용. 대상·실행 시점·남길 기록을 구체적으로"
    )
    scope: NonEmptyText = Field(description="적용 범위. 유사 대상 포함 여부와 제외 근거")
    containment_proposal: str = Field(
        default="",
        description="즉시조치 제안. 시정조치에서 입력에 제안이 없을 때만 쓰고, 그 밖에는 빈 문자열",
    )
    reference_chunk_ids: list[str] = Field(
        default_factory=list,
        description="예방조치의 참고 사례로만 쓰는 chunk_id. 시정조치에서는 비운다",
    )


class PlanDraft(_Draft):
    """평가 계획 단계의 LLM 출력."""

    eval_metric: NonEmptyText = Field(description="평가 지표 / 방법. 확인할 기록, 지표, 판단 방법")
    eval_scope: NonEmptyText = Field(description="관찰 범위 / 데이터")
    eval_period: NonEmptyText = Field(description="관찰기간 / 주기")
    acceptance_criteria: NonEmptyText = Field(
        description="사전 합격기준 제안. 입력에 없는 기준은 제안임을 밝힌다"
    )


# ── 검증을 거친 결과 ──────────────────────────────────────────────────────────


class ActionContent(BaseModel):
    """초안 단계의 저장값 (`capa_action_revision`의 초안 칸)."""

    risk_desc: str
    action_desc: str
    scope: str
    containment_proposal: str | None = None
    rationale: str
    evidence: list[EvidenceRef] = Field(default_factory=list)


class PlanContent(BaseModel):
    """평가 계획 단계의 저장값."""

    eval_metric: str
    eval_scope: str
    eval_period: str
    acceptance_criteria: str
    rationale: str
    evidence: list[EvidenceRef] = Field(default_factory=list)


class CapaItemResult(BaseModel):
    """안 하나의 결과. stage에 맞는 칸 하나만 채운다."""

    cause_no: int
    action_type: ActionType
    stage: Stage
    action: ActionContent | None = None
    plan: PlanContent | None = None


class CapaFailure(BaseModel):
    """끝내지 못한 안. 내용은 담지 않는다 (사유는 정해진 문구)."""

    cause_no: int
    action_type: ActionType
    stage: Stage
    reason: str


class CapaResult(BaseModel):
    """그래프의 최종 결과. 서비스가 이것만 보고 저장한다. 실패한 안이 있어도 나머지는 남는다."""

    items: list[CapaItemResult]
    failures: list[CapaFailure] = Field(default_factory=list)
