"""완료보고서 DTO (화면: 완료 보고서, 품질 담당자).

1~4절은 발생보고서·RCA·CAPA·유효성 평가에서 모아 보여 주고(읽기 전용), 5절 QA 검토만 편집한다.
작성 완료(QA 종결 승인)하면 사건이 '완료'로 종결된다.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.base import CustomModel
from app.schemas.incident import (
    IncidentLossItem,
    PersonRef,
    ReportDocument,
    ReportUpdate,
    StepLossItem,
    YieldJudgment,
)

type FinalDisposition = Literal["출하 승인", "폐기", "재가공"]


class LinkedDocument(BaseModel):
    kind: str
    document_no: str | None


class CompletionBasicSection(CustomModel):
    """1 발생 및 보고 정보."""

    completion_no: str
    product_code: str
    product_name: str
    batch_no: str
    process_name: str
    equipment_name: str | None
    incident_type: str
    incident_type_label: str
    department: str | None
    occurred_from: datetime
    occurred_to: datetime | None
    discovered_at: datetime
    reported_at: datetime | None
    reporter: PersonRef | None
    linked_documents: list[LinkedDocument] = Field(description="INC·RCA·CAPA 문서 번호")


class CompletionYieldSection(BaseModel):
    """2 발생 및 수율 상세."""

    occurrence_detail: str
    actual_yield_pct: Decimal | None
    recorded_yield_pct: Decimal | None
    yield_lower_limit: Decimal
    yield_upper_limit: Decimal | None
    judgment: YieldJudgment
    compare_avg_yield: Decimal | None
    losses: list[IncidentLossItem] = Field(description="물질수지 손실 (kg, 발생보고서에서 입력)")
    step_losses: list[StepLossItem] = Field(
        description="배치 기록의 공정 손실 (수량). 투입 − 양품 = 합계"
    )


class CompletionCause(BaseModel):
    label: str
    category_6m: str
    cause_desc: str


class CompletionCauseSection(BaseModel):
    """3 근본원인 조사 결과."""

    rca_no: str | None
    observed_problem: str | None
    root_causes: list[CompletionCause]
    limitations: str | None


class CompletionAction(BaseModel):
    action_id: str
    action_type: str
    action_desc: str
    status: str
    actual_done_date: date | None


class CompletionActionSection(BaseModel):
    """4 조치 확인 및 RCA 조사 결론."""

    capa_no: str | None
    actions: list[CompletionAction]
    overall_judgment: str | None = Field(description="유효성 평가 종합 판정")
    review_opinion: str | None = Field(description="유효성 평가 의견")


class CompletionQaSection(CustomModel):
    """5 QA 검토 및 조사 완료 (편집 칸)."""

    filled: bool
    final_disposition: str | None = Field(description="출하 승인 | 폐기 | 재가공. 작성 전 null")
    qa_review_comment: str | None
    writer: PersonRef
    written_at: datetime
    qa_approver: PersonRef | None
    qa_approved_at: datetime | None


class CompletionSections(BaseModel):
    basic: CompletionBasicSection
    yield_detail: CompletionYieldSection
    causes: CompletionCauseSection
    actions: CompletionActionSection
    qa_review: CompletionQaSection


class CompletionResponse(CustomModel):
    incident_id: int
    completion_no: str
    status: str
    status_label: str = Field(description="완료보고서 상태 문구 (품질 담당자 작성 중, 종결)")
    updated_at: datetime = Field(description="사건의 최근 갱신 일시 (목록의 updated_at과 같은 값)")
    can_edit: bool
    can_approve: bool = Field(description="작성 완료(사건 종결) — 담당 품질 담당자")
    missing_fields: list[str]
    documents: list[ReportDocument]
    sections: CompletionSections


class CompletionUpdate(ReportUpdate):
    final_disposition: FinalDisposition | None = None
    qa_review_comment: str | None = None
