"""RCA Agent 그래프의 도메인 모델 (state 값, LLM 구조화 출력, 최종 결과).

- `*Draft`: LLM이 `with_structured_output`으로 내는 값.
  그대로 믿지 않고 노드가 검증해 아래 모델로 바꾼다.
- 그 밖의 모델: 그래프 state 값. 서비스는 최종 `RcaResult`만 보고 DB에 저장한다.

API 응답 DTO는 `app.schemas.rca`.
"""

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.investigation import BatchFacts, Category6M, EvidenceRef, SourceSystem

type ReviewStatus = Literal["채택", "보류", "기각", "미확인"]
type Confirmation = Literal["확인", "추정"]
type EvidenceKind = Literal["stat", "record", "document", "domain"]
"""stat: 통계 툴 결과, record: 배치 값·기록 조회, document: KGMP 고시·원인 논문,
domain: 전문지식(툴 근거 없음). 논문 근거(tool = search_literature)는 `확인` 판정에 세지 않는다."""
type Verdict = Literal["supported", "refuted", "insufficient"]

CATEGORY_ORDER: tuple[Category6M, ...] = ("자재", "방법", "측정", "설비", "인력", "환경")
"""6M 칸 표시 순서 (화면 4)."""

MAX_HYPOTHESES = 8
MAX_PER_CATEGORY = 2
MAX_WHYS = 5


# ── 1단계 자료 모으기 ─────────────────────────────────────────────────────────


class VariableDeviation(BaseModel):
    """조사 배치 값이 평소(비교 배치 중앙값)에서 얼마나 벗어났는지."""

    variable: str
    label: str
    unit: str | None = None
    category_6m: Category6M | None = None
    source_system: SourceSystem
    current: float | None = None
    usual: float | None = None
    z: float | None = None
    outlier: bool = False


class SimilarCase(BaseModel):
    """유사 사례 후보 (화면 '유사 사례 선택')."""

    batch_no: str
    reason: str = Field(description="예: 같은 주성분 로트 205, 같은 설비 타정기 2")


class ModelFit(BaseModel):
    """1단계에서 학습한 RandomForest(수율 ~ 인자)의 규모와 설명력. 진행 문구에 쓴다."""

    n_rows: int = Field(description="학습에 쓴 배치 수")
    n_variables: int = Field(description="학습에 쓴 항목(변수) 수")
    oob_metric: Literal["r2", "accuracy"]
    oob_score: float = Field(description="out-of-bag 설명력")
    for_reference: bool = Field(
        description="학습 배치가 적거나 설명력이 낮아 중요도를 참고용으로만 볼 것"
    )


class Screening(BaseModel):
    """1단계 결과. 가설 세우기의 입력이자 점수 계산의 재료."""

    n_batches: int
    n_reference_batches: int
    deviations: list[VariableDeviation] = Field(description="|z| 큰 순서")
    importance_ranks: dict[str, int] = Field(
        default={}, description="변수 → RF+SHAP 중요도 순위 (1이 가장 큼). 분석 불가면 비어 있음"
    )
    model: ModelFit | None = Field(
        default=None, description="변수 중요도 모델. 학습하지 못했으면(데이터 부족) 없음"
    )
    focus_record: BatchFacts | None = None
    similar_cases: list[SimilarCase] = []
    categories_with_data: list[Category6M] = Field(description="분석 변수가 하나라도 있는 6M")
    warnings: list[str] = []


# ── 2단계 가설 세우기 ─────────────────────────────────────────────────────────


class HypothesisDraft(BaseModel):
    category_6m: Category6M = Field(description="6M 범주")
    title: str = Field(description="짧은 이름(20자 안팎). 예: 셋업 장기화, 주성분 로트 205")
    statement: str = Field(
        description="가설 한 문장. 무엇이 어떻게 수율을 낮췄는지. 예: 셋업 중 정지로 셋업이 길어져 "
        "셋업 폐기가 늘었다"
    )
    key_variables: list[str] = Field(
        default=[],
        description="가설을 확인할 분석 변수 이름 1~3개 (주어진 변수 목록의 variable). "
        "데이터가 없으면 빈 목록",
    )
    key_value: str | None = Field(
        default=None, description="대표 값 (단위 포함). 예: 212분, 205 로트"
    )


class HypothesisDraftList(BaseModel):
    hypotheses: list[HypothesisDraft] = Field(
        description="6M 범주마다 1~2개. 데이터가 없는 범주도 확인할 거리를 가설로 남긴다"
    )


class Hypothesis(BaseModel):
    code: str = Field(description="H1, H2 …")
    category_6m: Category6M
    title: str
    statement: str
    key_variables: list[str] = []
    key_value: str | None = None
    data_gap: str | None = Field(
        default=None, description="데이터가 없어 확인할 수 없는 이유. 있으면 미확인으로 끝난다"
    )


# ── 3단계 5 Why ──────────────────────────────────────────────────────────────


class WhyEvidenceDraft(BaseModel):
    kind: EvidenceKind = Field(description="stat·record·document는 툴 결과, domain은 전문지식")
    tool_call_id: str | None = Field(
        default=None, description="근거가 된 툴 호출 ID. domain이면 비운다"
    )
    summary: str = Field(description="근거 요약. 숫자 포함. 예: 셋업 시간 212분, 평소 48분 (z=4.1)")


class WhyDraft(BaseModel):
    question: str = Field(description="예: 왜 셋업이 길어졌나")
    answer: str = Field(description="예: 셋업 중 203분 정지")
    confirmation: Confirmation = Field(description="툴 결과로 확인했으면 확인, 추론이면 추정")
    evidence: list[WhyEvidenceDraft] = []


class FiveWhyDraft(BaseModel):
    whys: list[WhyDraft] = Field(description="최대 5개. 1번은 수율이 왜 낮았나에서 시작")
    stop_reason: str | None = Field(
        default=None, description="5번 전에 멈췄으면 이유. 예: 정지 사유 기록 없음"
    )
    verdict: Verdict = Field(
        description="supported: 근거가 가설을 지지, refuted: 근거가 가설과 반대, "
        "insufficient: 판단 불가"
    )


class WhyEvidence(BaseModel):
    """검증을 거친 근거. rca_five_why.evidence 원소와 같은 모양."""

    kind: EvidenceKind
    summary: str
    tool: str | None = None
    variables: list[str] = []
    batches: list[str] = []
    ref: EvidenceRef | None = None


class WhyStep(BaseModel):
    seq: int = Field(ge=1, le=MAX_WHYS)
    question: str
    answer: str
    confirmation: Confirmation
    evidence: list[WhyEvidence] = []


class FiveWhyChain(BaseModel):
    hypothesis_code: str
    whys: list[WhyStep] = []
    stop_reason: str | None = None
    verdict: Verdict = "insufficient"
    tools_used: list[str] = []

    @property
    def n_confirmed(self) -> int:
        return sum(w.confirmation == "확인" for w in self.whys)


# ── 4단계 수율과의 관계 ───────────────────────────────────────────────────────


class VariableStat(BaseModel):
    variable: str
    z: float | None = None
    outlier: bool = False
    rho: float | None = None
    spearman_p_adjusted: float | None = None
    spearman_significant: bool = False
    group_p_adjusted: float | None = None
    group_significant: bool = False
    shap_rank: int | None = None


class StatSupport(BaseModel):
    hypothesis_code: str
    variables: list[VariableStat] = []


# ── 5단계 겹치는지 확인 ───────────────────────────────────────────────────────


class CauseGroupDraft(BaseModel):
    hypothesis_codes: list[str] = Field(
        min_length=1, description="같은 메커니즘으로 묶을 가설 코드"
    )
    title: str = Field(description="원인 이름(20자 안팎). 예: 셋업 장기화")
    cause_desc: str = Field(description="인과관계가 드러나는 근본원인 문장")


class CauseGroupDraftList(BaseModel):
    groups: list[CauseGroupDraft] = Field(description="모든 가설이 정확히 한 그룹에 들어간다")


class CauseGroup(BaseModel):
    hypothesis_codes: list[str]
    title: str
    cause_desc: str


# ── 6단계 원인 번호 매기기 ────────────────────────────────────────────────────


class AssessmentDraft(BaseModel):
    hypothesis_code: str
    review_status: ReviewStatus = Field(
        description="채택: 확인 근거로 원인이라 볼 수 있음, 보류: 가능성은 있으나 근거 부족, "
        "기각: 근거가 가설과 반대, 미확인: 데이터가 없어 판단 불가"
    )
    rationale: str = Field(description="판정 이유. 근거 점수·확인 Why·통계 결과를 들어 1~2문장")


class AssessmentDraftList(BaseModel):
    assessments: list[AssessmentDraft]


class ScoreBreakdown(BaseModel):
    evidence: float = Field(ge=0, le=1)
    deviation: float = Field(ge=0, le=1)
    association: float = Field(ge=0, le=1)
    importance: float = Field(ge=0, le=1)
    total: float = Field(ge=0, le=1)


class HypothesisAssessment(BaseModel):
    hypothesis_code: str
    review_status: ReviewStatus
    priority: int = Field(ge=1)
    score: ScoreBreakdown
    rationale: str
    cause_label: str | None = Field(
        default=None, description="R1, R2 … (채택 원인), 보류·미확인은 None"
    )


# ── 최종 결과 ────────────────────────────────────────────────────────────────


class ReportDraft(BaseModel):
    """rca_report 서술 칸 초안. 사람이 고친 칸은 서비스가 덮어쓰지 않는다."""

    observed_problem: str = Field(description="관찰된 문제. 배치·공정·수율·하한·부족분")
    investigation_scope: str = Field(description="조사 범위. 비교 배치 수·기간·데이터 출처")
    five_why: str = Field(description="5 Why 요약. 원인 번호별 한두 줄")
    other_hypotheses: str = Field(description="보류·기각·미확인 가설과 이유")
    limitations: str = Field(description="한계와 추가 조사 항목. 추정 Why, 데이터 없는 6M")


class HypothesisOutcome(BaseModel):
    """가설 하나의 최종 모습 (rca_hypothesis + rca_five_why)."""

    code: str
    category_6m: Category6M
    title: str
    statement: str
    key_variables: list[str] = []
    key_value: str | None = None
    review_status: ReviewStatus
    priority: int = Field(ge=1)
    score: float = Field(ge=0, le=1)
    rationale: str
    cause_label: str | None = None
    whys: list[WhyStep] = []
    stop_reason: str | None = None


class RootCauseResult(BaseModel):
    """채택된 원인 그룹 (rca_root_cause)."""

    cause_no: int = Field(ge=1)
    category_6m: Category6M
    title: str
    cause_desc: str
    adoption_evidence: str
    hypothesis_codes: list[str]
    primary_code: str = Field(description="rca_root_cause.hypothesis_id로 저장할 대표 가설")

    @property
    def label(self) -> str:
        return f"R{self.cause_no}"


class EvidenceRow(BaseModel):
    """근거 자료 표 한 줄 (rca_data_source). factor_order가 있으면 영향을 준 인자."""

    category_6m: Category6M
    source_system: SourceSystem
    data_item: str = Field(max_length=50)
    data_detail: str | None = None
    current_value: str | None = Field(default=None, max_length=50)
    usual_value: str | None = Field(default=None, max_length=50)
    factor_order: int | None = Field(default=None, ge=1, le=6)
    related_causes: str | None = Field(default=None, max_length=50)
    variable_name: str | None = None


class RcaResult(BaseModel):
    hypotheses: list[HypothesisOutcome] = Field(description="우선순위 순서")
    root_causes: list[RootCauseResult]
    evidence_rows: list[EvidenceRow]
    report: ReportDraft
    department: str | None = Field(
        default=None, description="담당부서 (rca_report.department). 발생보고서의 관할 부서 그대로"
    )
    evidence_ref: str = Field(description="근거 자료 출처 목록 (rca_report.evidence_ref)")
    similar_cases: list[SimilarCase] = []
    summary: str
