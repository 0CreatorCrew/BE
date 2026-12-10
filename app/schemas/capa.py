"""CAPA 보고서·조치 이행 기록 DTO (화면: CAPA 분석·보고서, 조치 이행 기록 모달).

조치 ID는 저장하지 않고 유형 + 원인 번호로 만든다 (시정조치 R1 → CA-R1-01, 예방조치 → PA-R1-01).
"""

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from app.schemas.base import CustomModel
from app.schemas.capa_agent import DocumentSource
from app.schemas.incident import PersonRef, ReportDocument, ReportUpdate


class LinkedCause(BaseModel):
    cause_no: int
    label: str = Field(description="R1, R2 …")
    category_6m: str
    cause_desc: str


class CapaActionPlan(BaseModel):
    """1절 조치 계획 한 행."""

    action_id: str = Field(description="CA-R1-01 | PA-R1-01")
    action_type: str = Field(description="시정조치 | 예방조치")
    cause_label: str
    risk_desc: str = Field(description="연계 원인 / 위험")
    action_desc: str
    scope: str
    rationale: str | None = Field(
        description="도출 이유 (CAPA Agent가 승인된 초안에 쓴 근거). 초안 이력이 없으면 null"
    )
    department: str
    due_date: date
    eval_metric: str
    eval_scope: str
    eval_period: str
    acceptance_criteria: str
    assignee: PersonRef


class CapaPlanSection(BaseModel):
    """1 CAPA 조치 계획."""

    filled: bool
    capa_no: str
    plan_version: str
    written_date: date
    owner: PersonRef
    approver: PersonRef | None
    approved_date: date | None
    product_code: str
    product_name: str
    batch_no: str
    incident_no: str
    rca_no: str
    root_causes: list[LinkedCause]
    actions: list[CapaActionPlan]


class CapaActionTracking(BaseModel):
    action_id: str
    status: str = Field(description="미착수 | 진행 중 | 완료 | 보류")
    status_updated_date: date | None
    actual_done_date: date | None
    execution_evidence: list[str] = Field(description="실행 증빙 참조 (줄 단위)")
    remark: str | None


class CapaTrackingSection(BaseModel):
    """2 실행 추적 및 이행 확인 (조치 수행 기록, 읽기 전용)."""

    done_count: int
    total: int
    actions: list[CapaActionTracking]


class EffectivenessSummary(CustomModel):
    """3 유효성 평가 및 종결 (요약, 읽기 전용). 평가는 유효성 평가 보고서에서 한다."""

    status_label: str
    overall_judgment: str | None
    review_opinion: str | None
    reviewer: PersonRef | None
    approved_at: datetime | None


class CapaReportSections(BaseModel):
    plan: CapaPlanSection
    tracking: CapaTrackingSection
    effectiveness: EffectivenessSummary


class CapaDocumentEvidence(BaseModel):
    """CAPA 분석 '문서 근거' 한 건: 검색 문서 / 문서 위치 / 원문 발췌.

    승인된 초안·평가 계획이 인용한 문서 구절이다. 같은 구절은 한 번만 나오고 인용한 조치를 모은다.
    """

    source: DocumentSource = Field(description="sop (사내 SOP) | kgmp (관련 기준, KGMP 고시)")
    document: str = Field(description="검색 문서 (SOP 제목, KGMP 고시 이름)")
    location: str | None = Field(description="문서 위치 (SOP 절 경로, KGMP 조항·PDF 쪽)")
    excerpt: str | None = Field(
        description="원문 발췌. 발췌를 저장하기 전에 쓴 초안이면 null "
        "(CAPA Agent를 다시 돌리면 채워짐)"
    )
    chunk_id: str = Field(description="검색 청크 ID")
    reference: bool = Field(description="참고 사례(지난 일탈의 SOP 사례 구역)로만 인용함")
    action_ids: list[str] = Field(description="이 구절을 인용한 조치 (CA-R1-01 …)")


class CapaSimilarAction(BaseModel):
    """유사 사례의 조치 카드: 조치 내용 / 적용 범위 / 도출 이유."""

    action_id: str = Field(description="CA-R1-01 | PA-R1-01")
    action_type: str = Field(description="시정조치 | 예방조치")
    cause_label: str
    action_desc: str = Field(description="조치 내용")
    scope: str = Field(description="적용 범위")
    rationale: str | None = Field(description="도출 이유. 승인된 초안 이력이 없으면 null")


class CapaSimilarCase(BaseModel):
    """CAPA 분석 '유사 사례' 한 건: 종결된 지난 사건의 근본원인과 CA·PA."""

    incident_id: int
    incident_no: str
    batch_no: str
    product_code: str
    product_name: str
    process_name: str
    capa_no: str | None
    matched_categories: list[str] = Field(
        description="이 사건의 근본원인과 겹치는 6M (겹치는 사례가 앞에 온다)"
    )
    root_causes: list[LinkedCause]
    actions: list[CapaSimilarAction]


class CapaReportResponse(CustomModel):
    incident_id: int
    capa_id: int
    capa_no: str
    status: str
    status_label: str = Field(description="CAPA 보고서 상태 문구 (품질 담당자 작성 중 …)")
    updated_at: datetime = Field(description="사건의 최근 갱신 일시 (목록의 updated_at과 같은 값)")
    can_edit: bool
    can_approve: bool = Field(description="작성 완료(승인) — 담당 품질 담당자")
    can_approve_report: bool = Field(
        description="CAPA 보고서 승인(`POST /capa/{incident_id}/report/approve`) — "
        "담당 품질 담당자, '완료보고서 작성 중'이고 아직 승인하지 않음"
    )
    report_approved_at: datetime | None = Field(
        description="CAPA 보고서 승인 일시. 승인 전이면 null"
    )
    missing_fields: list[str] = Field(description="작성 완료 전에 채워야 하는 칸 중 빈 칸")
    documents: list[ReportDocument]
    sections: CapaReportSections
    similar_cases: list[CapaSimilarCase] = Field(
        description="CAPA 분석 '유사 사례' 선택 목록 — 종결 사건, 근본원인 6M이 겹치는 사건 먼저, "
        "그다음 최신 순, 최대 5건. 없으면 빈 목록"
    )
    document_evidence: list[CapaDocumentEvidence] = Field(
        description="CAPA 분석 '문서 근거' — SOP 먼저, 그다음 KGMP. 인용이 없으면 빈 목록"
    )


class CapaActionUpdate(BaseModel):
    """조치 한 건의 바꿀 칸. NOT NULL 칸이라 null·빈 값은 422."""

    action_id: str = Field(description="CA-R1-01 | PA-R1-01")
    risk_desc: str | None = None
    action_desc: str | None = None
    scope: str | None = None
    department: str | None = Field(default=None, max_length=50)
    due_date: date | None = None
    eval_metric: str | None = None
    eval_scope: str | None = None
    eval_period: str | None = None
    acceptance_criteria: str | None = None
    assignee_id: int | None = Field(default=None, ge=1)


class CapaReportUpdate(ReportUpdate):
    plan_version: str | None = Field(default=None, max_length=10)
    actions: list[CapaActionUpdate] = Field(default_factory=list, max_length=40)


class EvalBatch(CustomModel):
    """조치 후 평가 배치 (후속 배치)."""

    order_id: int
    batch_no: str
    step_no: int
    yield_pct: Decimal | None
    yield_lower_limit: Decimal
    work_end: datetime | None


class CapaActionRecord(BaseModel):
    """조치 이행 기록 모달: 조치 정보 / 이행 내역 / 실행 증빙."""

    action_id: str
    action_type: str
    cause_label: str
    action_desc: str
    status: str
    actual_done_date: date | None
    assignee: PersonRef
    department: str
    due_date: date
    status_updated_date: date | None
    remark: str | None
    eval_batches: list[EvalBatch]
    execution_evidence: list[str]


class CapaActionListResponse(BaseModel):
    incident_id: int
    capa_no: str
    done_count: int
    total: int
    items: list[CapaActionRecord]
