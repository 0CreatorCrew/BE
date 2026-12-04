from app.agents.rca import scoring
from app.schemas.rca_agent import (
    FiveWhyChain,
    Hypothesis,
    ScoreBreakdown,
    StatSupport,
    VariableStat,
    WhyStep,
)


def _hyp(code: str = "H1", *, data_gap: str | None = None) -> Hypothesis:
    return Hypothesis(
        code=code,
        category_6m="방법",
        title="셋업 장기화",
        statement="셋업이 길어져 셋업 폐기가 늘었다",
        key_variables=["setup_duration_min"],
        data_gap=data_gap,
    )


def _chain(confirmations: list[str], verdict: str = "supported") -> FiveWhyChain:
    return FiveWhyChain(
        hypothesis_code="H1",
        whys=[
            WhyStep(seq=i + 1, question="왜", answer="답", confirmation=c)
            for i, c in enumerate(confirmations)
        ],
        verdict=verdict,
    )


def _support(**kwargs) -> StatSupport:
    return StatSupport(
        hypothesis_code="H1", variables=[VariableStat(variable="setup_duration_min", **kwargs)]
    )


def test_evidence_score_caps_at_three_confirmed() -> None:
    assert scoring.evidence_score(None) == 0
    assert scoring.evidence_score(_chain(["확인", "추정"])) == 1 / 3
    assert scoring.evidence_score(_chain(["확인"] * 5)) == 1.0


def test_deviation_score_uses_z_and_outlier_floor() -> None:
    assert scoring.deviation_score(_support(z=2.0)) == 0.5
    assert scoring.deviation_score(_support(z=-8.0)) == 1.0
    assert scoring.deviation_score(_support(z=0.4, outlier=True)) == scoring.OUTLIER_FLOOR
    assert scoring.deviation_score(_support(z=None)) == 0


def test_association_score_levels() -> None:
    assert scoring.association_score(_support(spearman_significant=True)) == 1.0
    assert scoring.association_score(_support(group_p_adjusted=0.1)) == 0.4
    assert scoring.association_score(_support(spearman_p_adjusted=0.5)) == 0


def test_importance_score_by_rank() -> None:
    assert scoring.importance_score(_support(shap_rank=1)) == 1.0
    assert scoring.importance_score(_support(shap_rank=6)) == 0.5
    assert scoring.importance_score(_support(shap_rank=11)) == 0
    assert scoring.importance_score(_support()) == 0


def test_score_hypothesis_weighted_sum_and_data_gap() -> None:
    score = scoring.score_hypothesis(
        _hyp(), _chain(["확인"] * 3), _support(z=4.0, spearman_significant=True, shap_rank=1)
    )
    assert score.total == 1.0
    gap = scoring.score_hypothesis(_hyp(data_gap="기록 없음"), _chain(["확인"]), _support(z=9))
    assert gap.total == 0


def _score(total: float) -> ScoreBreakdown:
    return ScoreBreakdown(evidence=0, deviation=0, association=0, importance=0, total=total)


def test_guard_requires_confirmed_why_and_threshold_for_adoption() -> None:
    hyp = _hyp()
    assert scoring.guard_status("채택", hyp, _chain(["확인"]), _score(0.6)) == "채택"
    assert scoring.guard_status("채택", hyp, _chain(["추정"]), _score(0.9)) == "보류"
    assert scoring.guard_status("채택", hyp, _chain(["확인"]), _score(0.3)) == "보류"
    assert scoring.guard_status("채택", hyp, _chain(["확인"], "refuted"), _score(0.9)) == "보류"


def test_guard_data_gap_and_unfounded_rejection() -> None:
    assert scoring.guard_status("채택", _hyp(data_gap="없음"), None, _score(1)) == "미확인"
    assert scoring.guard_status("기각", _hyp(), _chain(["추정"]), _score(0)) == "보류"
    assert scoring.guard_status("기각", _hyp(), _chain(["추정"], "refuted"), _score(0)) == "기각"


def test_priority_order() -> None:
    order = scoring.priority_order(
        [("H3", "보류", 0.9), ("H1", "채택", 0.5), ("H2", "채택", 0.7), ("H10", "기각", 1.0)]
    )
    assert order == ["H2", "H1", "H3", "H10"]
