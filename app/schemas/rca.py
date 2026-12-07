"""RCA API 요청·응답 DTO (`/api/v1/rca`).

화면: 4 RCA Agent 진행, 5·10 RCA 결과·상세, 13 근거 자료.
그래프 내부 모델은 `app.schemas.rca_agent`.
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.llm_models import AllModelEnum
from app.schemas.base import CustomModel
from app.schemas.investigation import AgentStep, Category6M, SourceSystem
from app.schemas.rca_agent import ReviewStatus, SimilarCase, WhyStep

type RunStatus = Literal["running", "done", "failed", "cancelled"]
type CellStatus = Literal[
    "대기", "5 Why 중", "5 Why 끝", "수율과 견주는 중", "겹치는지 확인 중", "결과"
]

STAGE_LABELS: dict[int, str] = {
    0: "시작",
    1: "자료 모으기",
    2: "가설 세우기",
    3: "5 Why",
    4: "수율과의 관계 확인",
    5: "겹치는지 확인",
    6: "원인 번호 매기기",
}


class RcaStartRequest(BaseModel):
    model: AllModelEnum | None = Field(default=None, description="생략하면 기본 모델")
    investigator_id: int | None = Field(
        default=None,
        ge=1,
        description="조사자(people.person_id). 생략하면 발생보고서 승인자, 그다음 작성자",
    )


class RcaRun(CustomModel):
    run_id: UUID
    run_no: int
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None = None
    duration_sec: float | None = Field(default=None, description="끝난 실행의 걸린 초")
    elapsed_sec: float | None = Field(
        default=None,
        description=(
            "시작부터 지금(끝났으면 종료)까지 초. DB 시계 기준이라 브라우저 시간대와 무관. "
            "화면 타이머는 이 값에서부터 센다"
        ),
    )


class RcaRunAccepted(BaseModel):
    incident_id: int
    run: RcaRun


class SixMCell(BaseModel):
    category_6m: Category6M
    status: CellStatus = "대기"
    title: str | None = Field(default=None, description="예: 주성분 로트 205")
    detail: str | None = Field(default=None, description="둘째 줄 설명")
    cause_label: str | None = Field(default=None, description="R1·R2, 보류·미확인은 null")
    review_status: ReviewStatus | None = None


class RcaProgressResponse(BaseModel):
    incident_id: int
    run: RcaRun
    stage: int = Field(ge=0, le=6, description="지금 단계 번호")
    stage_label: str
    five_why_done: int = 0
    five_why_total: int = 0
    six_m: list[SixMCell]
    steps: list[AgentStep]


class RcaProgressEvent(BaseModel):
    """진행 SSE(`GET /rca/{id}/events`)의 `data:` 한 줄. content는 매번 전체 스냅샷."""

    type: Literal["progress"] = "progress"
    content: RcaProgressResponse


class FocusSummary(BaseModel):
    batch_no: str
    process_name: str
    yield_pct: Decimal | None
    yield_lower_limit: Decimal
    shortfall_pct: Decimal | None


class CauseCandidate(BaseModel):
    """원인 후보 카드. 채택은 R1, R2 …, 그 밖은 ?."""

    label: str
    process_tag: str = Field(description="자재면 원료, 그 외는 발생 공정명")
    title: str
    subtitle: str
    value: str | None = Field(description="대표 값 (단위 포함)")
    review_status: ReviewStatus
    priority: int
    score: float
    hypothesis_codes: list[str]


class SeriesPoint(BaseModel):
    batch_no: str
    value: float | None
    is_focus: bool = False
    is_outlier: bool = False


class Factor(BaseModel):
    """영향을 준 인자 차트 하나. 원인 후보 카드를 누르면 related_causes로 거른다."""

    order: int
    variable: str | None
    label: str
    unit: str | None = None
    category_6m: Category6M
    current_value: str | None
    usual_value: str | None
    is_outlier: bool = False
    related_causes: list[str] = Field(description="예: ['R1', 'R2'], ['보류'], ['?']")
    series: list[SeriesPoint] = []


class FiveWhyCard(BaseModel):
    cause_label: str | None
    hypothesis_code: str
    title: str
    review_status: ReviewStatus
    stop_reason: str | None = None
    steps: list[WhyStep] = Field(description="Why 줄. evidence가 근거 칩")


class HypothesisSummary(BaseModel):
    code: str
    category_6m: Category6M | None
    title: str | None
    statement: str
    key_value: str | None
    review_status: ReviewStatus
    priority: int | None
    score: float | None
    rationale: str | None
    cause_label: str | None


class RcaResultResponse(BaseModel):
    incident_id: int
    rca_id: int
    rca_no: str
    run: RcaRun | None
    focus: FocusSummary
    cause_candidates: list[CauseCandidate] = Field(description="최대 3개")
    factors: list[Factor] = Field(description="영향을 준 인자, 최대 6개")
    six_m: list[SixMCell]
    five_whys: list[FiveWhyCard] = Field(description="채택 원인 순서, 그다음 보류")
    hypotheses: list[HypothesisSummary] = Field(description="기각·보류 포함, 우선순위 순서")
    similar_cases: list[SimilarCase] = []
    limitations: str | None = None


class EvidenceItem(BaseModel):
    data_item: str
    current_value: str | None
    usual_value: str | None
    source_system: SourceSystem
    data_detail: str | None = None
    related_causes: str | None = None
    variable: str | None = None


class EvidenceSeries(BaseModel):
    variable: str
    label: str
    unit: str | None = None
    points: list[SeriesPoint]


class RcaEvidenceResponse(BaseModel):
    """근거 자료 화면의 탭 하나."""

    incident_id: int
    category_6m: Category6M
    summary: str | None = Field(description="요약 한 줄 (가설 내용)")
    series: list[EvidenceSeries]
    rows: list[EvidenceItem]
