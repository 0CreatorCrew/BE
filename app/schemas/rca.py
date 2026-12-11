"""RCA API 요청·응답 DTO (`/api/v1/rca`).

화면: 4 RCA Agent 진행, 5·10 RCA 결과·상세, 13 근거 자료.
그래프 내부 모델은 `app.schemas.rca_agent`.
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.base import CustomModel
from app.schemas.investigation import AgentStep, Category6M, SourceSystem
from app.schemas.rca_agent import ReviewStatus, WhyStep

type RunStatus = Literal["running", "done", "failed", "cancelled"]
type CellStatus = Literal[
    "대기", "5 Why 중", "5 Why 끝", "수율과 견주는 중", "겹치는지 확인 중", "결과"
]

PHASE_LABELS: dict[str, str] = {
    "load": "배치 데이터를 불러오고 있어요",
    "compare": "과거 배치 데이터와 비교하고 있어요",
    "train": "머신러닝 모델이 수율에 영향을 준 항목을 학습하고 있어요",
    "hypothesize": "분석 결과로 원인 가설을 세우고 있어요",
    "five_why": "5 Why로 가설 검증 중 ({done}/{total}): 통계 분석과 문서 검색으로 확인하고 있어요",
    "relate": "가설이 수율과 관계있는지 통계로 검정하고 있어요",
    "consolidate": "같은 원인을 가리키는 가설을 묶고 있어요",
    "prioritize": "근거 점수로 원인 순위를 정하고 있어요",
    "draft": "조사 보고서 초안을 쓰고 있어요",
}
"""진행 이벤트의 `phase` → '지금 하는 일' 문구.
노드가 일을 시작할 때 낸 이벤트(event="start")의 문구와 같다.
`five_why`는 `five_why_done`/`five_why_total`로 채운다 (5 Why는 여러 개가 동시에 돈다)."""

PHASE_STAGES: dict[str, int] = {
    "load": 0,
    "compare": 1,
    "train": 1,
    "hypothesize": 2,
    "five_why": 3,
    "relate": 4,
    "consolidate": 5,
    "prioritize": 6,
    "draft": 6,
}

STAGE_PHASES: dict[int, str] = {
    0: "load",
    1: "compare",
    2: "hypothesize",
    3: "five_why",
    4: "relate",
    5: "consolidate",
    6: "prioritize",
}
STAGE_LABELS: dict[int, str] = {stage: PHASE_LABELS[p] for stage, p in STAGE_PHASES.items()}
"""단계의 기본 '지금 하는 일' 문구. 시작 이벤트(`phase`)가 없는 이전 실행 기록에 쓴다."""

DONE_LABEL = "분석 완료"
STOPPED_LABEL = "분석 중단"


class RcaStartRequest(BaseModel):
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
    stage_label: str = Field(
        description=(
            "지금 하는 일. 가장 최근에 시작한 일의 문구 (5 Why는 끝난 수/전체 수). "
            f"실행이 끝나면 '{DONE_LABEL}', 실패·취소되면 '{STOPPED_LABEL}'"
        )
    )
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
    process_name: str = Field(description="발생 공정 (예: 타정). 그래프 제목에도 쓴다")
    yield_pct: Decimal | None
    yield_lower_limit: Decimal
    shortfall_pct: Decimal | None


class CauseCandidate(BaseModel):
    """원인 후보 카드. 채택은 R1, R2 …, 그 밖은 ?."""

    label: str
    process_tag: str = Field(description="자재면 원료, 그 외는 발생 공정명")
    title: str
    subtitle: str
    value: str | None = Field(description="대표 값 (단위 포함, 예: 212분)")
    value_number: float | None = Field(
        description="대표 값의 숫자 (예: 212). 나눌 수 없으면 null이고 value를 그대로 보인다"
    )
    value_unit: str | None = Field(description="대표 값의 단위 (예: 분)")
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
    current_value: str | None = Field(description="이번 값 (단위 포함, 예: 212분)")
    usual_value: str | None = Field(description="평소 값 (단위 포함, 예: 48분)")
    current_number: float | None = Field(description="이번 값의 숫자 (단위는 unit). 없으면 null")
    usual_number: float | None = Field(description="평소 값의 숫자 (단위는 unit). 없으면 null")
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


class SimilarCaseRow(BaseModel):
    """유사 사례 비교 표 한 줄. 숫자 줄은 *_value, 글자 줄(주성분 로트)은 *_text를 쓴다."""

    variable: str | None = Field(description="변수 이름. 글자 줄은 null")
    label: str = Field(description="예: 타정 수율, 셋업 시간, 주성분 로트")
    unit: str | None = None
    focus_value: float | None = Field(default=None, description="이번 배치 값. 기록이 없으면 null")
    case_value: float | None = Field(default=None, description="사례 배치 값. 기록이 없으면 null")
    usual_value: float | None = Field(
        default=None, description="평소 값 = 이번 배치를 뺀 비교 배치 중앙값 (조회 시점)"
    )
    diff: float | None = Field(
        default=None, description="이번 − 사례. 둘 중 하나라도 기록이 없으면 null"
    )
    focus_text: str | None = None
    case_text: str | None = None


class SimilarCaseComparison(CustomModel):
    """유사 사례 하나와 이번 배치의 비교."""

    batch_no: str
    reason: str = Field(description="예: 같은 주성분 로트 205")
    work_start: datetime | None = Field(description="사례 배치의 공정 시작 시각")
    rows: list[SimilarCaseRow] = Field(description="공정 수율 → 영향을 준 인자 순서 → 주성분 로트")


class RcaResultResponse(BaseModel):
    incident_id: int
    rca_id: int
    rca_no: str
    run: RcaRun | None
    steps: list[AgentStep] = Field(
        default=[],
        description="RCA Agent가 한 일 (시간순). run의 기록이고 진행 SSE의 steps와 같은 모양. "
        "실행 기록이 없으면 []",
    )
    focus: FocusSummary
    cause_candidates: list[CauseCandidate] = Field(description="최대 3개")
    factors: list[Factor] = Field(description="영향을 준 인자, 최대 6개")
    six_m: list[SixMCell]
    five_whys: list[FiveWhyCard] = Field(description="채택 원인 순서, 그다음 보류")
    hypotheses: list[HypothesisSummary] = Field(description="기각·보류 포함, 우선순위 순서")
    similar_cases: list[SimilarCaseComparison] = []
    limitations: str | None = None


class EvidenceItem(BaseModel):
    data_item: str
    current_value: str | None
    usual_value: str | None
    source_system: SourceSystem
    data_detail: str | None = None
    related_causes: list[str] = Field(description="예: ['R1', 'R2'], ['보류'], ['?'], 없으면 []")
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
    current_label: str = Field(
        description="표의 current_value 열 제목. 자재 탭은 로트 번호 (예: 로트 205), 그 밖은 이번"
    )
    usual_label: str = Field(description="표의 usual_value 열 제목 (평소 = 비교 배치 중앙값)")
    series: list[EvidenceSeries]
    rows: list[EvidenceItem]
