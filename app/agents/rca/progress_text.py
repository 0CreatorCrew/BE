"""RCA 진행 화면의 '한 일' 문구 (완료 이벤트의 `text`). 순수 함수.

'지금 하는 일'(시작 이벤트) 문구는 `app.schemas.rca.PHASE_LABELS`에 있다.
처음 쓰는 사람도 Agent가 과거 배치 데이터를 분석하고 모델을 학습해 원인을 좁혀 간다는 것을
알 수 있게 쓴다. 규칙:
- "학습"은 RandomForest(변수 중요도 모델)에만 쓴다. LLM은 학습하지 않는다.
- 숫자는 그 실행에서 계산한 값만 넣는다.
- 모델 중요도는 "영향이 큰 항목"까지만. 원인이라고 쓰지 않는다.
- 품질 담당자 승인 전이므로 원인을 "확정"이라고 쓰지 않는다.
- 값을 채운 뒤 `MAX_TEXT`자 이내. 긴 제목·항목 이름은 줄임표로 자른다.
"""

from collections.abc import Sequence
from typing import Literal

from app.schemas.rca_agent import ModelFit

MAX_TEXT = 70
MAX_TITLE = 20
MAX_LABEL = 14
ELLIPSIS = "…"

type FiveWhyOutcome = Literal["confirmed", "unconfirmed", "data_gap", "error"]

TRAIN_SKIPPED = "데이터가 부족해 모델 학습을 건너뛰었어요"
RELATE_SKIPPED = "통계 검정에 쓸 데이터가 부족해 건너뛰었어요"
NO_CAUSE = "근거가 충분한 원인을 찾지 못했어요"
DRAFT_DONE = "조사 보고서 초안을 작성했어요"
FOR_REFERENCE = " (참고용)"


def clip(text: str, limit: int) -> str:
    """`limit`자를 넘으면 끝을 줄임표로 바꾼다."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + ELLIPSIS


def copula(word: str) -> str:
    """'…이에요' / '…예요'. 마지막 글자에 받침이 없는 한글이면 '예요'."""
    last = word[-1:] or " "
    if "가" <= last <= "힣" and (ord(last) - ord("가")) % 28 == 0:
        return f"{word}예요"
    return f"{word}이에요"


def compare_done(n_reference: int, n_items: int, n_different: int) -> str:
    return clip(
        f"과거 {n_reference}배치와 비교: {n_items}개 항목 중 {n_different}개가 평소와 달라요",
        MAX_TEXT,
    )


def train_done(fit: ModelFit | None, top_labels: Sequence[str]) -> str:
    if fit is None:
        return TRAIN_SKIPPED
    suffix = FOR_REFERENCE if fit.for_reference else ""
    head = f"모델 학습 완료({fit.n_rows}배치, 항목 {fit.n_variables}개)"
    labels = ", ".join(clip(label, MAX_LABEL) for label in top_labels)
    body = f"{head}: 영향이 큰 항목은 {copula(labels)}" if labels else head
    return clip(body, MAX_TEXT - len(suffix)) + suffix


def hypothesize_done(n_hypotheses: int) -> str:
    return f"원인 가설 {n_hypotheses}개를 세웠어요"


def five_why_done(
    category: str, title: str, outcome: FiveWhyOutcome, n_whys: int, n_confirmed: int
) -> str:
    if outcome == "data_gap":
        return f"5 Why, {category}: 분석할 기록이 없어 확인하지 못했어요"
    if outcome == "error":
        return f"5 Why, {category}: 오류가 나서 확인하지 못했어요"
    head = f"5 Why, {category} '{clip(title, MAX_TITLE)}'"
    if outcome == "unconfirmed":
        return clip(f"{head}: 근거를 찾지 못했어요", MAX_TEXT)
    return clip(f"{head}: {n_whys}단계 중 {n_confirmed}단계를 근거로 확인했어요", MAX_TEXT)


def five_why_outcome(*, data_gap: bool, failed: bool, n_confirmed: int) -> FiveWhyOutcome:
    if data_gap:
        return "data_gap"
    if failed:
        return "error"
    return "confirmed" if n_confirmed > 0 else "unconfirmed"


def relate_done(n_tested: int, n_significant: int) -> str:
    if n_tested == 0:
        return RELATE_SKIPPED
    return f"통계 검정: 항목 {n_tested}개 중 {n_significant}개가 수율과 유의한 관계예요"


def consolidate_done(n_hypotheses: int, n_candidates: int) -> str:
    return f"가설 {n_hypotheses}개를 원인 후보 {n_candidates}개로 묶었어요"


def prioritize_done(causes: Sequence[tuple[str, str]]) -> str:
    """causes: (R 번호, 원인 제목) — 우선순위 순서."""
    if not causes:
        return NO_CAUSE
    names = ", ".join(f"{label} {clip(title, MAX_TITLE)}" for label, title in causes)
    return clip(f"유력한 원인 {len(causes)}개를 찾았어요: {names}", MAX_TEXT)
