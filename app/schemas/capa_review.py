"""CAPA Agent 실행·검토 이력 DTO.

흐름: 초안 → 평가 계획 → 확정(CAPA 보고서, 담당자·부서·기한·합격기준은 기본값)
→ (조치 수행) → 유효성 평가. 단계마다 Agent가 쓴 안은 자동 승인되어 검토 이력에 남는다.
그래프 내부 모델은 `app.schemas.capa_agent`.
"""

from datetime import date
from typing import Annotated, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.schemas.capa_agent import ActionType, CriteriaBasis, Effectiveness, EvalBatch
from app.schemas.investigation import EvidenceRef
from app.schemas.rca import RcaRun

TrimmedText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CapaRun(RcaRun):
    """CAPA 실행 한 건 (RCA 실행과 같은 칸)."""


class CapaRunAccepted(BaseModel):
    incident_id: int
    rca_id: int
    run: CapaRun | None = Field(
        description="시작한 실행. 쓸 안이 없어 CAPA 보고서만 바로 만들었으면 null"
    )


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
    criteria_basis: CriteriaBasis | None = Field(
        default=None, description="합격기준의 성격 (수율 / 공정 변수 / 기록·절차)"
    )
    eval_result: str | None = Field(default=None, description="유효성 평가 결과 / 증빙")
    effectiveness: Effectiveness | None = Field(
        default=None,
        description="유효성 판정. 서버가 조치 후 배치 수율과 합격기준 성격으로 정한 값",
    )
    judgment_basis: str | None = Field(default=None, description="판정 근거")
    eval_batches: list[EvalBatch] | None = Field(
        default=None, description="평가에 쓴 조치 후 배치 (수율·하한·하한 이상 여부)"
    )
    rationale: str | None = Field(default=None, description="제안 이유")
    evidence: list[EvidenceRef] = Field(default_factory=list, description="문서 근거")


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
