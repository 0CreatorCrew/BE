"""RCA 보고서 편집 화면 DTO (공정 엔지니어 작성 → 품질 담당자 검토).

칸은 `rca_report_field_edit.field_key`와 같은 키로 다룬다: `observed_problem`,
`root_cause:2:cause_desc` …  칸마다 상태가 붙는다.

- `editable`: Agent 초안 그대로, 고칠 수 있음 (화면: 수정)
- `edited`: 사람이 고침 (화면: 고침). 다시 분석해도 덮어쓰지 않는다
- `locked`: 기록·분석에서 온 칸, 고칠 수 없음 (화면: 잠김)
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.base import CustomModel
from app.schemas.incident import PersonRef, ReportDocument, ReportUpdate

type FieldState = Literal["editable", "edited", "locked"]


class ReportField(CustomModel):
    key: str = Field(description="칸 키 (저장 요청의 `fields` 키)")
    value: str | None
    state: FieldState
    edited_by: PersonRef | None = None
    edited_at: datetime | None = None


class RcaBasicSection(CustomModel):
    """1 조사 기본정보."""

    filled: bool
    rca_no: str
    department: ReportField
    investigator: PersonRef | None
    started_at: datetime
    ended_at: datetime | None
    investigation_scope: ReportField


class RcaObservedSection(BaseModel):
    """2 관찰된 문제."""

    filled: bool
    observed_problem: ReportField


class HypothesisItem(BaseModel):
    code: str
    title: str | None
    statement: str
    review_status: str = Field(description="채택 | 보류 | 기각 | 미확인")
    key_value: str | None
    priority: int | None
    score: Decimal | None
    rationale: str | None


class FishboneCategory(BaseModel):
    category_6m: str
    hypotheses: list[HypothesisItem]


class RcaFishboneSection(BaseModel):
    """3 특성요인도 및 6M 가설 (잠김)."""

    fishbone_image_url: str | None
    categories: list[FishboneCategory]


class RootCauseItem(BaseModel):
    cause_no: int
    label: str = Field(description="R1, R2 …")
    category_6m: str
    hypothesis_code: str | None
    cause_desc: ReportField
    adoption_evidence: ReportField


class RcaRootCauseSection(BaseModel):
    """4 채택된 근본원인 및 이유."""

    filled: bool
    items: list[RootCauseItem]


class WhyItem(BaseModel):
    seq: int
    question: str
    answer: str
    confirmation: str = Field(description="확인 | 추정")
    evidence: list[dict[str, Any]]


class FiveWhyChain(BaseModel):
    hypothesis_code: str
    title: str | None
    category_6m: str | None
    review_status: str
    whys: list[WhyItem]


class RcaFiveWhySection(BaseModel):
    """5 가설별 5 Why (Why 행은 잠김, 요약 칸만 편집)."""

    summary: ReportField
    chains: list[FiveWhyChain]


class RcaUndeterminedSection(BaseModel):
    """6 원인 미확정 시: 조사 한계·기타 가설."""

    limitations: ReportField
    other_hypotheses: ReportField
    evidence_ref: ReportField


class RcaReportSections(BaseModel):
    basic: RcaBasicSection
    observed_problem: RcaObservedSection
    fishbone: RcaFishboneSection
    root_causes: RcaRootCauseSection
    five_why: RcaFiveWhySection
    undetermined: RcaUndeterminedSection


class RcaReportResponse(CustomModel):
    incident_id: int
    incident_no: str
    rca_id: int
    rca_no: str
    product_code: str
    batch_no: str
    process_name: str
    status: str
    status_label: str = Field(description="RCA 보고서 상태 문구 (공정 엔지니어 작성 중 …)")
    updated_at: datetime = Field(description="사건의 최근 갱신 일시 (목록의 updated_at과 같은 값)")
    can_edit: bool
    can_submit: bool = Field(description="품질 담당자에게 보내기 (담당 공정 엔지니어)")
    can_approve: bool = Field(description="승인 (담당 품질 담당자)")
    missing_fields: list[str] = Field(description="보내기 전에 채워야 하는 칸 중 빈 칸")
    unconfirmed_count: int = Field(description="미확인 가설 수")
    documents: list[ReportDocument]
    sections: RcaReportSections


class RcaReportUpdate(ReportUpdate):
    """바꿀 칸만 `fields`에 칸 키로 보낸다. 잠긴 칸·없는 칸은 422."""

    fields: dict[str, str | None] = Field(
        max_length=50,
        description="칸 키 → 값. 예: {'observed_problem': '…', 'root_cause:1:cause_desc': '…'}",
    )
