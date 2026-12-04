"""가설 근거 점수와 판정 가드 (6단계 원인 번호 매기기). 순수 함수.

점수(0~1) = 가중합
- evidence (0.40): 5 Why에서 툴 근거로 `확인`한 Why 수. 3개면 만점.
- deviation (0.25): 핵심 변수의 조사 배치 |z|. |z| 4 이상이면 만점, 이상치면 최소 0.75.
- association (0.20): 수율과의 관계. Holm 보정 후 유의(Spearman 또는 그룹 비교)면 만점,
  보정 p < 0.2면 0.4.
- importance (0.15): RF+SHAP 중요도 순위. 1위 만점, 10위 밖 0.

LLM은 이 점수표를 보고 채택·보류·기각·미확인을 고른다. `guard_status`가 근거 없는 채택을 막는다.
상관·중요도는 인과가 아니므로 evidence(기록·문서 확인) 비중을 가장 크게 둔다.
"""

from collections.abc import Iterable

from app.schemas.rca_agent import (
    FiveWhyChain,
    Hypothesis,
    ReviewStatus,
    ScoreBreakdown,
    StatSupport,
)

WEIGHTS = {"evidence": 0.40, "deviation": 0.25, "association": 0.20, "importance": 0.15}
CONFIRMED_WHYS_FOR_FULL = 3
Z_FOR_FULL = 4.0
OUTLIER_FLOOR = 0.75
WEAK_ASSOCIATION_P = 0.2
WEAK_ASSOCIATION_SCORE = 0.4
IMPORTANCE_RANKS = 10
ADOPT_THRESHOLD = 0.45
"""채택하려면 확인 Why 1개 이상 + 점수가 이 값 이상."""

STATUS_ORDER: dict[ReviewStatus, int] = {"채택": 0, "보류": 1, "미확인": 2, "기각": 3}


def _clip(value: float) -> float:
    return max(0.0, min(1.0, value))


def evidence_score(chain: FiveWhyChain | None) -> float:
    if chain is None:
        return 0.0
    return _clip(chain.n_confirmed / CONFIRMED_WHYS_FOR_FULL)


def deviation_score(support: StatSupport | None) -> float:
    if support is None:
        return 0.0
    best = 0.0
    for var in support.variables:
        score = 0.0 if var.z is None else _clip(abs(var.z) / Z_FOR_FULL)
        if var.outlier:
            score = max(score, OUTLIER_FLOOR)
        best = max(best, score)
    return best


def association_score(support: StatSupport | None) -> float:
    if support is None:
        return 0.0
    best = 0.0
    for var in support.variables:
        if var.spearman_significant or var.group_significant:
            return 1.0
        p_values = [p for p in (var.spearman_p_adjusted, var.group_p_adjusted) if p is not None]
        if p_values and min(p_values) < WEAK_ASSOCIATION_P:
            best = WEAK_ASSOCIATION_SCORE
    return best


def importance_score(support: StatSupport | None) -> float:
    if support is None:
        return 0.0
    ranks = [v.shap_rank for v in support.variables if v.shap_rank is not None]
    if not ranks:
        return 0.0
    return _clip(1 - (min(ranks) - 1) / IMPORTANCE_RANKS)


def score_hypothesis(
    hypothesis: Hypothesis, chain: FiveWhyChain | None, support: StatSupport | None
) -> ScoreBreakdown:
    if hypothesis.data_gap is not None:
        return ScoreBreakdown(evidence=0, deviation=0, association=0, importance=0, total=0)
    parts = {
        "evidence": evidence_score(chain),
        "deviation": deviation_score(support),
        "association": association_score(support),
        "importance": importance_score(support),
    }
    total = round(sum(WEIGHTS[k] * v for k, v in parts.items()), 3)
    return ScoreBreakdown(**{k: round(v, 3) for k, v in parts.items()}, total=_clip(total))


def guard_status(
    proposed: ReviewStatus,
    hypothesis: Hypothesis,
    chain: FiveWhyChain | None,
    score: ScoreBreakdown,
) -> ReviewStatus:
    """LLM 판정을 근거 규칙에 맞춘다.

    - 데이터가 없으면(data_gap) 미확인.
    - 채택은 확인 Why가 1개 이상이고 점수가 ADOPT_THRESHOLD 이상일 때만. 아니면 보류.
    - 5 Why가 가설과 반대 근거를 냈으면(refuted) 채택하지 않는다.
    - 확인 Why도 툴 근거도 없는데 기각이면 근거 없는 기각이라 보류.
    """
    if hypothesis.data_gap is not None:
        return "미확인"
    n_confirmed = chain.n_confirmed if chain else 0
    if proposed == "채택":
        if n_confirmed == 0 or score.total < ADOPT_THRESHOLD:
            return "보류"
        if chain is not None and chain.verdict == "refuted":
            return "보류"
    if proposed == "기각" and n_confirmed == 0 and (chain is None or chain.verdict != "refuted"):
        return "보류"
    return proposed


def priority_order(
    items: Iterable[tuple[str, ReviewStatus, float]],
) -> list[str]:
    """(가설 코드, 판정, 점수) → 우선순위 순서 코드 목록. 판정 순서, 점수 높은 순, 코드 순."""
    ordered = sorted(items, key=lambda x: (STATUS_ORDER[x[1]], -x[2], _code_key(x[0])))
    return [code for code, _, _ in ordered]


def _code_key(code: str) -> tuple[int, str]:
    digits = "".join(ch for ch in code if ch.isdigit())
    return (int(digits) if digits else 0, code)
