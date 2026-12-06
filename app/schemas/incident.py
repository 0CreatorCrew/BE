"""보고서 관리 DTO: 목록·상단 카드·배치 라이프사이클 (수율 대시보드, 보고서 관리 화면).

사건 하나 = 발생보고서 1건 + 붙은 RCA·CAPA·유효성 평가·완료 보고서. 진행 상태는
`incident_report.status` 하나다 (`app.services.report_workflow`).
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

type IncidentSortKey = Literal[
    "incident_type", "product", "batch", "status", "assignee", "updated_at"
]
type ReportKind = Literal["incident", "rca", "capa", "effectiveness", "completion"]
type StageState = Literal["done", "current", "waiting"]


class ErrorResponse(BaseModel):
    """보고서 API 오류 본문. 필수 칸이 비어 승인할 수 없으면 `missing_fields`가 붙는다."""

    detail: str
    missing_fields: list[str] | None = None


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


class IncidentListItem(BaseModel):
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
    status: str
    assignee: Assignee
    updated_at: datetime = Field(description="최근 갱신 (보고서 저장·승인 시 갱신)")
    pending: bool = Field(description="내가 지금 처리해야 하는 사건인지")
    documents: list[ReportDocument]


class IncidentListResponse(BaseModel):
    items: list[IncidentListItem]
    total: int
    limit: int
    offset: int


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
    effectiveness_ready: bool = Field(
        description="CAPA 조치가 모두 완료되어 유효성 평가를 할 수 있는지"
    )
