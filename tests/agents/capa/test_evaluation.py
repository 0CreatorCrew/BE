"""유효성 평가 판정 (결정적). 일탈 배치 수율 96.506%, 하한 97.684%."""

from app.agents.capa.evaluation import assess
from tests.agents.tools.conftest import make_context

FOCUS = make_context().focus


def batch(no: str, yield_pct: float, **kw) -> dict:
    return {"order_id": int(no), "step_no": 3, "batch_no": no, "yield_pct": yield_pct, **kw}


def test_all_later_batches_above_the_limit_is_effective() -> None:
    facts = assess(FOCUS, [batch("901", 98.0), batch("902", 99.0)])
    assert facts.effectiveness == "유효"
    assert (facts.mean_yield_pct, facts.change_pct) == (98.5, 1.994)
    assert all(b.yield_lower_limit == 97.684 for b in facts.batches)  # 하한이 없으면 일탈 배치 하한


def test_any_batch_below_its_limit_is_insufficient() -> None:
    facts = assess(FOCUS, [batch("901", 99.0), batch("902", 98.0, yield_lower_limit=98.5)])
    assert facts.effectiveness == "미흡"
    assert "902" in facts.reason


def test_no_later_batch_is_on_hold() -> None:
    facts = assess(FOCUS, [])
    assert (facts.effectiveness, facts.mean_yield_pct, facts.batches) == ("판단 보류", None, [])
