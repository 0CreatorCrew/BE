"""유효성 평가 보고서 DTO (화면: 유효성 평가, 품질 담당자).

평가 칸(평가 근거 요약·평가 의견·종합 판정)은 `capa_effectiveness_review`에 CAPA 1건당 1행으로
저장한다. 근거 요약·종합 판정은 CAPA Agent가 초안을 쓰고 품질 담당자가 고쳐 승인한다.
차트·지표·근거 자료는 저장하지 않고 기록에서 계산한다.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.base import CustomModel
from app.schemas.capa_agent import CriteriaBasis, Effectiveness
from app.schemas.incident import PersonRef, ReportDocument, ReportUpdate

type OverallJudgment = Literal["효과적", "미흡", "추가 관찰"]
type YieldPhase = Literal["조치 전", "일탈", "조치 후"]


class YieldPoint(CustomModel):
    batch_no: str
    order_id: int
    phase: YieldPhase
    yield_pct: Decimal | None
    yield_lower_limit: Decimal
    work_end: datetime | None


class AppliedAction(BaseModel):
    """적용한 조치 (시정·예방)."""

    action_id: str
    action_type: str
    cause_label: str
    action_desc: str
    status: str
    actual_done_date: date | None
    criteria_basis: CriteriaBasis | None = Field(
        description="합격기준의 성격. null은 이전 데이터 (수율로 판정)"
    )
    effectiveness: Effectiveness | None = Field(
        description="조치별 판정. 수율 기준이 아니면 재발이 없어도 판단 보류 (품질 담당자 확인)"
    )


class Recurrence(BaseModel):
    """재발 확인: 조치 후 배치 수율을 일탈 배치·하한과 비교 (모든 조치 공통)."""

    effectiveness: Effectiveness
    reason: str


class BatchValue(BaseModel):
    batch_no: str
    value: float | None


class MetricCard(BaseModel):
    """채택된 근본원인의 핵심 변수: 일탈 배치 값 → 조치 후 배치 값."""

    variable: str
    label: str
    unit: str | None
    category_6m: str | None
    cause_labels: list[str] = Field(description="관련 원인 (R1 …)")
    before: float | None = Field(description="일탈 배치 값")
    after: float | None = Field(description="조치 후 배치 평균 (값이 있는 배치만)")
    after_batches: list[BatchValue]
    acceptance_criteria: list[str] = Field(description="관련 시정조치의 사전 합격기준")
    met: bool | None = Field(
        default=None, description="합격 여부는 자동 판정하지 않는다 (품질 담당자가 평가)"
    )


class EvidenceItem(BaseModel):
    kind: Literal["batch_record", "loss_record", "rca_report"]
    label: str
    ref: str
    detail: str | None = None


class EffectivenessReview(CustomModel):
    evidence_summary: str | None
    review_opinion: str | None
    overall_judgment: OverallJudgment | None
    reviewer: PersonRef | None
    approved_at: datetime | None
    updated_at: datetime | None


class EffectivenessResponse(CustomModel):
    incident_id: int
    capa_id: int
    capa_no: str
    product_code: str
    batch_no: str
    status: str
    status_label: str = Field(description="유효성 평가 상태 문구 (조치 수행 후 평가, 평가 완료 …)")
    updated_at: datetime = Field(description="사건의 최근 갱신 일시 (목록의 updated_at과 같은 값)")
    can_edit: bool = Field(description="임시 저장 (담당 품질 담당자, 'CAPA 진행 중')")
    can_approve: bool = Field(
        description="승인 (담당 품질 담당자, 'CAPA 진행 중', 조치 완료, CAPA Agent 작성 중 아님)"
    )
    actions_done: bool = Field(description="모든 조치가 완료됐는지")
    pending_actions: list[str] = Field(description="아직 완료되지 않은 조치 ID (CA-R1-01 …)")
    capa_running: bool = Field(description="CAPA Agent가 유효성 평가를 작성 중 (끝나야 승인 가능)")
    missing_fields: list[str] = Field(description="승인 전에 채워야 하는 칸 중 빈 칸")
    documents: list[ReportDocument]
    yield_chart: list[YieldPoint]
    applied_actions: list[AppliedAction]
    recurrence: Recurrence | None = Field(
        description="재발 확인. 평가 전이거나 데이터가 없으면 null"
    )
    metrics: list[MetricCard]
    evidence: list[EvidenceItem]
    review: EffectivenessReview


class EffectivenessUpdate(ReportUpdate):
    """임시 저장. 보낸 칸 중 바뀐 칸만 저장한다."""

    evidence_summary: str | None = None
    review_opinion: str | None = None
    overall_judgment: OverallJudgment | None = None
