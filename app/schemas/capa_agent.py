"""CAPA Agent 그래프의 도메인 모델 (입력 작업, LLM 구조화 출력, 최종 결과).

- `*Draft`: LLM이 `with_structured_output`으로 내는 값. 그대로 믿지 않고 노드가 검증해
  `*Content`로 바꾼다 (인용한 `chunk_id`가 이번 실행에서 성공한 검색 결과에 있는지 등).
- `FlowPause`·`ReviewAnswer`: 사람 검토에서 멈추고(`interrupt`) 잇는(`Command(resume=…)`) 값.
  서비스는 멈춘 곳(`FlowPause`)을 보고 DB 검토 이력에 남긴다.
- `EvalBatch`·`EvalFacts`: 유효성 평가의 결정적 비교 (조치 후 배치 수율 vs 일탈 배치·하한)와 판정.

API 응답 DTO는 `app.schemas.capa`.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.investigation import Category6M, EvidenceRef

type ActionType = Literal["시정조치", "예방조치"]
"""capa_action.action_type 저장값. 화면의 CA·PA는 `ACTION_CODES`로 바꾼다."""
type Stage = Literal["초안", "평가 계획", "유효성 평가"]
"""capa_action_revision.stage 값. 단계마다 승인을 따로 받는다.
초안(조치 내용) → 평가 계획(사전 합격기준) → [CAPA 보고서 승인 + 조치 완료]
→ 유효성 평가(조치 후 배치로 판정)."""
type Effectiveness = Literal["유효", "미흡", "판단 보류"]
"""capa_action.effectiveness 값."""
type CriteriaBasis = Literal["수율", "공정 변수", "기록·절차"]
"""capa_action.criteria_basis 값: 합격기준의 성격. 수율 기준만 조치 후 배치 수율로 판정한다
(`agents.capa.evaluation.for_action`)."""

ACTION_TYPES: tuple[ActionType, ...] = ("시정조치", "예방조치")
"""화면·결과 순서 (CA → PA)."""
DRAFT: Stage = "초안"
PLAN: Stage = "평가 계획"
EVAL: Stage = "유효성 평가"
STAGES: tuple[Stage, ...] = (DRAFT, PLAN, EVAL)
"""작업 순서 (초안 승인 → 평가 계획 승인 → 확정 → 유효성 평가)."""
ACTION_CODES: dict[ActionType, Literal["CA", "PA"]] = {"시정조치": "CA", "예방조치": "PA"}
ACTION_FIELDS = ("risk_desc", "action_desc", "scope")
"""초안의 조치 칸 (capa_action의 같은 이름 열)."""
PLAN_FIELDS = ("eval_metric", "eval_scope", "eval_period", "acceptance_criteria", "criteria_basis")
"""평가 계획 칸 (capa_action의 같은 이름 열)."""


def task_label(cause_no: int, action_type: str, stage: str) -> str:
    """진행 단계에 보이는 안 이름. 예: R1 시정조치 초안."""
    return f"R{cause_no} {action_type} {stage}"


NonEmptyText = Annotated[str, Field(min_length=1)]


class CapaCause(BaseModel):
    """CAPA를 쓸 채택 근본원인. `rca_root_cause` 한 행."""

    cause_no: int = Field(ge=1, description="원인 번호. R1=1, R2=2 …")
    category_6m: Category6M
    cause_desc: str = Field(description="근본원인. 인과관계가 드러나는 문장")
    adoption_evidence: str = Field(description="채택 이유 및 검증 근거")


class RejectedRevision(BaseModel):
    """직전에 반려된 안. 같은 내용을 반복하지 않도록 다시 쓸 때 LLM에 넘긴다."""

    reason: str
    fields: dict[str, str] = Field(default_factory=dict, description="반려된 안의 칸 이름 → 내용")


class EvalBatch(BaseModel):
    """유효성 평가에 쓴 조치 후 배치 하나 (`capa_eval_batch` 행 + 비교 값)."""

    order_id: int
    step_no: int
    batch_no: str
    yield_pct: float
    yield_lower_limit: float
    meets_limit: bool = Field(description="수율 ≥ 하한")
    chipped_pct: float | None = Field(
        default=None, description="깨짐 수량 / 투입 (%). 깨짐 기록이 없으면 null"
    )


class EvalFacts(BaseModel):
    """유효성 평가의 결정적 비교와 판정. LLM은 판정을 정하지 않고 이 값을 설명만 한다."""

    focus_batch_no: str = Field(description="일탈 배치")
    focus_yield_pct: float | None
    yield_lower_limit: float = Field(description="일탈 배치의 하한")
    focus_chipped_pct: float | None = Field(
        default=None, description="일탈 배치의 깨짐 수량 / 투입 (%)"
    )
    batches: list[EvalBatch] = Field(description="조치 후 배치 (만든 순)")
    mean_yield_pct: float | None = Field(description="조치 후 배치 평균 수율")
    change_pct: float | None = Field(description="조치 후 평균 − 일탈 배치 수율 (%p)")
    effectiveness: Effectiveness
    reason: str = Field(description="판정 규칙에 따른 이유 (정해진 문구 + 수치)")


class CapaTask(BaseModel):
    """한 번에 쓸 안 하나: 원인 × 조치 유형 × 단계. 서비스가 만들어 state로 넘긴다."""

    cause_no: int = Field(ge=1)
    action_type: ActionType
    stage: Stage
    approved_action: dict[str, str] | None = Field(
        default=None,
        description="평가 계획·유효성 평가 단계: 승인된 조치 내용(action_desc, scope 등)",
    )
    approved_plan: dict[str, str] | None = Field(
        default=None, description="유효성 평가 단계: 승인된 평가 계획(지표·합격기준 등)"
    )
    evaluation: EvalFacts | None = Field(
        default=None, description="유효성 평가 단계: 조치 후 배치 비교와 판정"
    )
    rejected: RejectedRevision | None = None


# ── LLM 구조화 출력 ───────────────────────────────────────────────────────────


class _Draft(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    cause_no: int = Field(ge=1, description="요청받은 원인 번호를 그대로")
    action_type: ActionType = Field(description="요청받은 조치 유형을 그대로")
    rationale: NonEmptyText = Field(description="RCA와 검색 원문이 이 안을 뒷받침하는 이유")
    chunk_ids: list[str] = Field(
        default_factory=list,
        description="직접 근거로 인용하는 검색 결과의 chunk_id. 없으면 빈 목록",
    )


class ActionDraft(_Draft):
    """초안 단계의 LLM 출력."""

    risk_desc: NonEmptyText = Field(
        description="연계 원인 / 위험. 시정조치는 원인 요약, 예방조치는 잠재 위험"
    )
    action_desc: NonEmptyText = Field(
        description="조치 내용. 대상·실행 시점·남길 기록을 구체적으로"
    )
    scope: NonEmptyText = Field(description="적용 범위. 유사 대상 포함 여부와 제외 근거")
    containment_proposal: str = Field(
        default="",
        description="즉시조치 제안. 시정조치에서 입력에 제안이 없을 때만 쓰고, 그 밖에는 빈 문자열",
    )
    reference_chunk_ids: list[str] = Field(
        default_factory=list,
        description="예방조치의 참고 사례로만 쓰는 chunk_id. 시정조치에서는 비운다",
    )


class PlanDraft(_Draft):
    """평가 계획 단계의 LLM 출력."""

    eval_metric: NonEmptyText = Field(description="평가 지표 / 방법. 확인할 기록, 지표, 판단 방법")
    eval_scope: NonEmptyText = Field(description="관찰 범위 / 데이터")
    eval_period: NonEmptyText = Field(description="관찰기간 / 주기")
    acceptance_criteria: NonEmptyText = Field(
        description="사전 합격기준 제안. 입력에 없는 기준은 제안임을 밝힌다"
    )
    criteria_basis: CriteriaBasis = Field(
        description=(
            "합격기준의 성격. 수율: 조치 후 배치 수율로 판단(기준에 수율 값을 쓴다). "
            "공정 변수: 원인 변수(배출력·수분 등)의 값으로 판단. "
            "기록·절차: 문서·기록·교육 반영 여부로 판단"
        )
    )


EVAL_RESULT_HEADERS = ("재발 확인:", "합격기준:")
"""평가 결과(`eval_result`)에 있어야 하는 두 줄의 머리말 (`verify_evaluation`이 검사)."""


class EvalDraft(_Draft):
    """유효성 평가 단계의 LLM 출력. 판정(유효·미흡·판단 보류)은 쓰지 않는다 (`EvalFacts`)."""

    eval_result: NonEmptyText = Field(
        description="평가 결과 / 증빙. '재발 확인:'·'합격기준:' 두 줄"
    )
    judgment_basis: NonEmptyText = Field(
        description="판정 근거. 주어진 판정이 승인된 조치·합격기준에 비추어 왜 그런지"
    )


# ── 검증을 거친 결과 ──────────────────────────────────────────────────────────


class ActionContent(BaseModel):
    """초안 단계의 저장값 (`capa_action_revision`의 초안 칸)."""

    risk_desc: str
    action_desc: str
    scope: str
    containment_proposal: str | None = None
    rationale: str
    evidence: list[EvidenceRef] = Field(default_factory=list)


class PlanContent(BaseModel):
    """평가 계획 단계의 저장값."""

    eval_metric: str
    eval_scope: str
    eval_period: str
    acceptance_criteria: str
    criteria_basis: CriteriaBasis | None = Field(
        default=None, description="합격기준의 성격. None = 이전 데이터 (수율로 본다)"
    )
    rationale: str
    evidence: list[EvidenceRef] = Field(default_factory=list)


class EvalContent(BaseModel):
    """유효성 평가 단계의 저장값. 승인되면 `capa_action`의 평가 결과 칸과 `capa_eval_batch`로."""

    eval_result: str
    effectiveness: Effectiveness
    judgment_basis: str
    eval_batches: list[EvalBatch] = Field(default_factory=list)
    rationale: str
    evidence: list[EvidenceRef] = Field(default_factory=list)


class CapaItemResult(BaseModel):
    """안 하나의 결과. stage에 맞는 칸 하나만 채운다."""

    cause_no: int
    action_type: ActionType
    stage: Stage
    action: ActionContent | None = None
    plan: PlanContent | None = None
    evaluation: EvalContent | None = None

    def content(self) -> ActionContent | PlanContent | EvalContent | None:
        """stage에 맞는 칸."""
        return {DRAFT: self.action, PLAN: self.plan, EVAL: self.evaluation}[self.stage]


# ── 사람 검토 (interrupt ⇄ resume) ───────────────────────────────────────────

type Decision = Literal["승인", "반려", "재시도", "조치 완료"]
"""승인·반려는 검토 대기 버전에, 재시도는 작성에 실패해 멈춘 안에, 조치 완료는 CAPA 보고서
승인 뒤 조치가 모두 끝났을 때 조치 대기로 멈춘 안에 (→ 유효성 평가)."""


class FlowPause(BaseModel):
    """흐름 그래프가 사람을 기다리며 멈춘 곳 (`interrupt` 값). 서비스가 읽어 검토 이력에 남긴다.

    - review: 검토 대기. `revision`·`content`가 있다.
    - retry: 작성 실패 (검증 거부·오류). `reason`은 정해진 문구라 내용을 담지 않는다.
    - execution: 평가 계획 승인 뒤 조치 대기. CAPA 보고서 승인 뒤 조치가 모두 끝나면 잇는다.
    """

    kind: Literal["review", "retry", "execution"]
    stage: Stage
    revision: int | None = None
    content: CapaItemResult | None = None
    reason: str | None = None


class ReviewAnswer(BaseModel):
    """멈춘 흐름을 이어 갈 값 (`Command(resume=…)`). 서비스가 dict로 넘긴다."""

    decision: Decision
    revision: int | None = Field(default=None, description="결정한 검토 대기 버전 (재시도는 없음)")
    reason: str | None = Field(default=None, description="반려 사유")
