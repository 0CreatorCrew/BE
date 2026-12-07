"""CAPA API 요청·응답 DTO (`/api/v1/capa`).

흐름: 초안 시작 → 조치별 승인·반려(초안, 평가 계획 각각) → 확정(담당자·부서·기한·합격기준,
조치 완료로 가정) → 유효성 평가(조치 후 배치로 판정) 승인·반려.
그래프 내부 모델은 `app.schemas.capa_agent`.
"""

from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.core.llm_models import AllModelEnum
from app.schemas.capa_agent import ActionType, Effectiveness, EvalBatch, Stage
from app.schemas.investigation import Category6M, EvidenceRef
from app.schemas.rca import RcaRun

type RevisionStatus = Literal["검토 대기", "승인", "반려"]

TrimmedText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CapaStartRequest(BaseModel):
    model: AllModelEnum | None = Field(default=None, description="생략하면 기본 모델")


class CapaRun(RcaRun):
    """CAPA 실행 한 건 (RCA 실행과 같은 칸)."""


class CapaRunAccepted(BaseModel):
    incident_id: int
    rca_id: int
    run: CapaRun | None = Field(
        description="시작한 실행. 쓸 안이 없어 CAPA 보고서만 바로 만들었으면 null"
    )


type TaskState = Literal["writing", "written", "done", "failed"]


class CapaTaskProgress(BaseModel):
    """안(원인 × 조치 유형 × 단계) 하나를 쓰는 일의 진행."""

    cause_no: int
    cause_label: str = Field(description="R1·R2 …")
    action_type: ActionType
    code: Literal["CA", "PA"]
    stage: Stage
    state: TaskState = Field(
        description="writing 작성 중 · written 작성 끝(저장 전) · done 검토 대기 저장 · failed 실패"
    )


class CapaProgressResponse(BaseModel):
    """초안·평가 계획 작성 진행. 승인·반려 뒤 이어 쓰는 실행이 겹칠 수 있어 실행 묶음으로 본다."""

    incident_id: int
    rca_id: int
    writing: bool = Field(description="실행 중인 작성이 하나라도 있는가")
    running_runs: int = Field(description="실행 중인 작성 수")
    run: CapaRun = Field(description="가장 최근 실행")
    tasks: list[CapaTaskProgress] = Field(
        description="실행 중인 작성과 가장 최근 실행의 안들 (원인·조치 유형 순)"
    )


class CapaProgressEvent(BaseModel):
    """진행 스냅샷 이벤트 한 건. content는 매번 전체 스냅샷."""

    type: Literal["progress"] = "progress"
    content: CapaProgressResponse


class RevisionFields(BaseModel):
    """검토 대기 버전의 내용. 단계에 해당하지 않는 칸은 null."""

    risk_desc: str | None = Field(default=None, description="연계 원인 / 위험")
    action_desc: str | None = Field(default=None, description="조치 내용")
    scope: str | None = Field(default=None, description="적용 범위")
    containment_proposal: str | None = Field(
        default=None, description="즉시조치 제안. 시정조치 초안에만 있고 저장·확정되지 않는다"
    )
    eval_metric: str | None = Field(default=None, description="평가 지표 / 방법")
    eval_scope: str | None = Field(default=None, description="관찰 범위 / 데이터")
    eval_period: str | None = Field(default=None, description="관찰기간 / 주기")
    acceptance_criteria: str | None = Field(
        default=None, description="사전 합격기준 제안. 확정 요청에서 사람이 정한다"
    )
    eval_result: str | None = Field(default=None, description="유효성 평가 결과 / 증빙")
    effectiveness: Effectiveness | None = Field(
        default=None, description="유효성 판정. 서버가 조치 후 배치 수율로 정한 값"
    )
    judgment_basis: str | None = Field(default=None, description="판정 근거")
    eval_batches: list[EvalBatch] | None = Field(
        default=None, description="평가에 쓴 조치 후 배치 (수율·하한·하한 이상 여부)"
    )
    rationale: str | None = Field(default=None, description="제안 이유")
    evidence: list[EvidenceRef] = Field(default_factory=list, description="문서 근거")


class RevisionEvent(BaseModel):
    """이력 한 건. 검토 대기·승인·반려가 순서대로 쌓인다."""

    seq: int
    revision: int
    status: RevisionStatus
    reason: str | None = Field(default=None, description="반려 사유")
    fields: RevisionFields = Field(description="검토 대기 행에만 값이 있다")
    run_id: UUID | None = Field(default=None, description="Agent가 만든 행의 실행 ID")
    reviewer_id: int | None = Field(default=None, description="승인·반려한 사람. Agent 행은 null")
    recorded_at: datetime


class StageReview(BaseModel):
    """한 단계(초안·평가 계획·유효성 평가)의 현재 상태."""

    stage: Stage
    revision: int | None = Field(default=None, description="가장 최근 버전. 아직 없으면 null")
    status: RevisionStatus | None = Field(default=None, description="가장 최근 상태")
    fields: RevisionFields | None = Field(default=None, description="가장 최근 검토 대기 버전")
    history: list[RevisionEvent] = Field(default_factory=list)


class ActionReview(BaseModel):
    """원인 × 조치 유형 하나의 검토 화면."""

    action_type: ActionType
    code: Literal["CA", "PA"]
    cause_no: int
    cause_label: str = Field(description="R1·R2 …")
    category_6m: Category6M
    cause_desc: str
    draft: StageReview
    plan: StageReview
    evaluation: StageReview = Field(description="확정 뒤 조치 후 배치로 한 유효성 평가")
    confirmed: bool = Field(description="capa_action으로 확정됐는가")


class CapaReviewResponse(BaseModel):
    incident_id: int
    rca_id: int
    run: CapaRun | None = Field(default=None, description="가장 최근 초안 작성 실행")
    actions: list[ActionReview]
    capa_no: str | None = Field(default=None, description="확정된 CAPA 계획 번호")


class ApproveRequest(BaseModel):
    expected_revision: int = Field(
        ge=1,
        description="사용자가 본 버전. 그새 바뀌었으면 409 (같은 버전을 두 화면에서 처리 방지)",
    )
    model: AllModelEnum | None = Field(
        default=None, description="이어서 쓰는 평가 계획·재작성에 쓸 모델. 생략하면 기본 모델"
    )


class RejectRequest(ApproveRequest):
    reason: TrimmedText = Field(description="반려 사유. 다시 쓸 때 Agent에 넘긴다")


class FinalizeActionRequest(BaseModel):
    action_type: ActionType
    cause_no: int = Field(ge=1)
    department: TrimmedText = Field(max_length=50, description="책임부서")
    due_date: date = Field(description="완료기한")
    assignee_id: int = Field(ge=1, description="담당자(people.person_id)")
    acceptance_criteria: TrimmedText = Field(
        description="사전 합격기준. Agent 제안을 승인자가 확정(또는 수정)한 값"
    )


class FinalizeRequest(BaseModel):
    actions: list[FinalizeActionRequest] = Field(min_length=1)
    plan_version: TrimmedText = Field(default="v1.0", max_length=10)

    @model_validator(mode="after")
    def _no_duplicates(self) -> Self:
        keys = [(a.action_type, a.cause_no) for a in self.actions]
        if len(keys) != len(set(keys)):
            raise ValueError("같은 원인·조치 유형이 두 번 들어 있습니다")
        return self


class CapaPlanResponse(BaseModel):
    capa_id: int
    capa_no: str
    plan_version: str
    written_date: date
    owner_id: int
    action_count: int
