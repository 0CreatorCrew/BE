"""보고서 관리 DTO: 목록·상단 카드·배치 라이프사이클 (수율 대시보드, 보고서 관리 화면).

사건 하나 = 발생보고서 1건 + 붙은 RCA·CAPA·유효성 평가·완료 보고서. 진행 상태는
`incident_report.status` 하나다 (`app.services.report_workflow`).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.timezone import to_naive_kst
from app.schemas.base import CustomModel
from app.schemas.rca import RcaRunAccepted

type IncidentSortKey = Literal[
    "incident_type", "product", "batch", "status", "assignee", "updated_at"
]
type ReportKind = Literal["incident", "rca", "capa", "effectiveness", "completion"]
type StageState = Literal["done", "current", "waiting"]
type DisplayStatus = Literal[
    "발생 보고서 검토 중",
    "RCA 진행 중",
    "RCA 보고서 검토 중",
    "CAPA 보고서 검토 중",
    "CAPA 진행 중",
    "완료 보고서 검토 중",
    "완료",
]
"""보고서 관리 화면의 진행 상태 7개 (진행 순서).

DB 상태 9개를 묶은 값이라 이름이 같아도 범위가 다를 수 있다 (`report_workflow.DISPLAY_STATUSES`).
"""


class ReportDocument(BaseModel):
    """목록 행을 펼치면 보이는 보고서 한 종."""

    kind: ReportKind
    title: str = Field(description="보고서 종류 (발생 보고서, RCA 보고서 …)")
    document_no: str | None = Field(description="문서 번호. 아직 만들어지지 않았으면 null")
    status_label: str = Field(description="보고서 상태 문구 (작성 전, 품질 담당자 검토 중 …)")
    available: bool = Field(description="열어 볼 수 있는지")


class Assignee(BaseModel):
    """지금 단계를 맡은 담당자 (RCA 보고서 작성까지 공정 엔지니어, 이후 품질 담당자)."""

    role: str
    person_id: int | None
    person_name: str | None


class IncidentListItem(CustomModel):
    incident_id: int
    incident_no: str
    incident_type: str = Field(description="저장값 (수율 이상 | 수율 일탈)")
    incident_type_label: str = Field(description="화면 이름 (수율 이상 → 이상 추세)")
    product_code: str
    product_name: str
    batch_no: str
    order_id: int
    step_no: int
    process_name: str
    status: str = Field(description="저장된 진행 상태 (9개)")
    display_status: DisplayStatus = Field(description="화면에 보여 줄 진행 상태 (7개)")
    assignee: Assignee
    updated_at: datetime = Field(description="최근 갱신 (보고서 저장·승인 시 갱신)")
    pending: bool = Field(description="내가 지금 처리해야 하는 사건인지")
    documents: list[ReportDocument]


class IncidentListResponse(BaseModel):
    items: list[IncidentListItem]
    total: int
    limit: int
    offset: int


class IncidentListEvent(BaseModel):
    """내 목록이 바뀌었다는 신호. 내용은 화면이 목록·상단 카드 API로 다시 조회한다."""

    type: Literal["incidents"] = "incidents"


class SummaryCard(BaseModel):
    key: str
    label: str
    pending: int = Field(description="이 카드 상태인 사건 수 (처리 대기)")
    total: int = Field(description="내가 이 역할로 담당한 사건 수")


class IncidentSummaryResponse(BaseModel):
    """보고서 관리 상단 카드. 역할(공정 엔지니어·품질 담당자)마다 카드가 다르다."""

    role: str | None
    cards: list[SummaryCard]
    total: int


class LifecycleStage(BaseModel):
    name: str = Field(description="일탈 발생 | RCA | CAPA | 일탈 완료")
    state: StageState


class CapaActionSummary(BaseModel):
    action_id: str = Field(description="조치 ID (CA-R1-01, PA-R1-01)")
    action_type: str = Field(description="시정조치 | 예방조치")
    cause_no: int
    action_desc: str
    status: str = Field(description="미착수 | 진행 중 | 완료 | 보류")
    actual_done_date: date | None


class IncidentLifecycleResponse(BaseModel):
    """대시보드 배치 카드: 단계 + 보고서 상태 + CAPA 조치 요약."""

    incident_id: int
    incident_no: str
    batch_no: str
    process_name: str
    status: str
    stages: list[LifecycleStage]
    documents: list[ReportDocument]
    capa_actions: list[CapaActionSummary]


# ── 발생보고서 상세·편집·승인 ──────────────────────────────────────────────────

type Disposition = Literal["출하 보류 및 격리", "폐기", "재가공", "기타"]
type YieldCalcBasis = Literal["MASS", "COUNT"]
type YieldJudgment = Literal["범위 내", "하한 미달", "상한 초과", "판정 대기"]


class PersonRef(BaseModel):
    person_id: int
    person_name: str | None


class IncidentLossItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    loss_type: str = Field(min_length=1, max_length=50, description="손실 유형")
    loss_mass_kg: Decimal = Field(ge=0, max_digits=10, decimal_places=2)


class StepLossItem(BaseModel):
    """배치 기록의 공정 손실 (`br_step_loss`, 공정 전체 합계). 읽기 전용."""

    model_config = ConfigDict(from_attributes=True)

    loss_type: str = Field(description="손실 유형 (깨짐, 기타 폐기 …)")
    loss_qty: Decimal
    loss_unit: str = Field(description="단위 (정 …)")


class IncidentBasicSection(CustomModel):
    """1 기본정보."""

    filled: bool
    occurred_from: datetime
    occurred_to: datetime | None
    discovered_at: datetime
    reported_at: datetime | None
    reporter: PersonRef | None
    product_code: str
    product_name: str
    batch_no: str
    process_name: str
    equipment_name: str | None
    incident_type: str
    incident_type_label: str
    department: str | None


class IncidentOccurrenceSection(BaseModel):
    """2 발생 및 수율 상세."""

    filled: bool
    occurrence_detail: str
    field_check_result: str | None
    input_mass_kg: Decimal | None
    recovered_mass_kg: Decimal | None
    losses: list[IncidentLossItem] = Field(description="물질수지 손실 (kg, 사람이 입력)")
    step_losses: list[StepLossItem] = Field(
        description="배치 기록의 공정 손실 (수량). 투입 − 양품 = 합계"
    )
    compare_batch_count: int
    compare_avg_yield: Decimal | None
    actual_yield_pct: Decimal | None = Field(
        description="대상 수율. MASS는 회수 ÷ 투입 × 100, COUNT는 공정 기록 수율"
    )
    yield_diff_pct: Decimal | None = Field(description="대상 수율 − 비교 배치 평균 (%p)")


class IncidentYieldBasisSection(BaseModel):
    """3 수율 산정 기준 및 판정."""

    filled: bool
    process_boundary: str
    yield_calc_basis: str
    yield_lower_limit: Decimal
    yield_upper_limit: Decimal | None
    actual_yield_pct: Decimal | None
    recorded_yield_pct: Decimal | None = Field(description="공정 기록(br_step) 수율")
    judgment: YieldJudgment


class IncidentQualitySection(BaseModel):
    """4 제품 품질 영향 평가."""

    filled: bool
    initial_assessment: str | None


class IncidentActionSection(CustomModel):
    """5 초기 조치 및 담당자, 실시 현황."""

    filled: bool
    initial_action: str | None
    initial_action_from: datetime | None
    initial_action_to: datetime | None
    initial_action_done: bool
    initial_action_person: PersonRef | None
    disposition: str | None
    disposition_note: str | None


class IncidentReportSections(BaseModel):
    basic: IncidentBasicSection
    occurrence: IncidentOccurrenceSection
    yield_basis: IncidentYieldBasisSection
    quality_impact: IncidentQualitySection
    initial_action: IncidentActionSection


class IncidentReportResponse(CustomModel):
    incident_id: int
    incident_no: str
    status: str
    status_label: str = Field(description="발생보고서 상태 문구 (공정 엔지니어 확인 중 …)")
    updated_at: datetime = Field(description="사건의 최근 갱신 일시 (목록의 updated_at과 같은 값)")
    can_edit: bool
    can_approve: bool
    missing_fields: list[str] = Field(description="승인 전에 채워야 하는 칸 중 빈 칸")
    approver: PersonRef | None
    approved_at: datetime | None
    documents: list[ReportDocument]
    sections: IncidentReportSections


def naive(value: object) -> object:
    """DB 열은 tz 없는 TIMESTAMP(KST)다. 시간대가 붙어 오면 KST로 바꾼 뒤 뗀다."""
    return to_naive_kst(value) if isinstance(value, datetime) else value


class ReportUpdate(BaseModel):
    """보고서 저장 요청 공용: 바꿀 칸만 보낸다. 보낸 칸 중 값이 실제로 달라진 칸만 저장한다."""

    @field_validator("*", mode="after")
    @classmethod
    def _naive_datetimes(cls, value: object) -> object:
        return naive(value)


class IncidentReportUpdate(ReportUpdate):
    """발생보고서 저장."""

    occurred_from: datetime | None = None
    occurred_to: datetime | None = None
    discovered_at: datetime | None = None
    reported_at: datetime | None = None
    department: str | None = Field(default=None, max_length=50)
    reporter_id: int | None = Field(default=None, ge=1)
    occurrence_detail: str | None = None
    field_check_result: str | None = None
    input_mass_kg: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    recovered_mass_kg: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    losses: list[IncidentLossItem] | None = Field(
        default=None, max_length=50, description="손실 내역 전체 (보내면 통째로 바꾼다)"
    )
    process_boundary: str | None = None
    yield_calc_basis: YieldCalcBasis | None = None
    initial_assessment: str | None = None
    initial_action: str | None = None
    initial_action_from: datetime | None = None
    initial_action_to: datetime | None = None
    initial_action_done: bool | None = None
    initial_action_person_id: int | None = Field(default=None, ge=1)
    disposition: Disposition | None = None
    disposition_note: str | None = None


class IncidentApproveResponse(CustomModel):
    """승인 결과. 승인은 커밋된 뒤 RCA를 시작하므로, RCA 시작이 실패해도 승인은 유지된다."""

    incident_id: int
    status: str
    updated_at: datetime = Field(description="사건의 최근 갱신 일시 (목록의 updated_at과 같은 값)")
    approved_at: datetime
    approver: PersonRef
    rca: RcaRunAccepted | None = Field(description="자동으로 시작한 RCA 실행")
    rca_error: str | None = Field(
        description="RCA 자동 시작 실패 사유. 승인을 다시 호출하면 RCA만 다시 시작한다"
    )
