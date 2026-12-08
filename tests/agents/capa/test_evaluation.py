"""유효성 평가 판정 (결정적). 일탈 배치 수율 96.506%, 하한 97.684%."""

import pytest

from app.agents.capa.evaluation import assess, for_action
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


CHIPPED_FOCUS = FOCUS.model_copy(update={"chipped_pct": 4.998})


def test_chipping_not_reduced_is_insufficient_even_if_yield_recovered() -> None:
    facts = assess(
        CHIPPED_FOCUS, [batch("901", 98.0, chipped_pct=0.7), batch("902", 98.0, chipped_pct=5.1)]
    )
    assert facts.effectiveness == "미흡"
    assert "깨짐" in facts.reason and "902" in facts.reason and "901" not in facts.reason


def test_chipping_reduced_is_effective_and_missing_chipping_is_skipped() -> None:
    facts = assess(CHIPPED_FOCUS, [batch("901", 98.0, chipped_pct=0.7), batch("902", 98.0)])
    # 902는 깨짐 기록이 없어 비교에서 빠진다 (0으로 보지 않는다)
    assert facts.effectiveness == "유효"
    assert facts.focus_chipped_pct == 4.998
    assert [b.chipped_pct for b in facts.batches] == [0.7, None]


RECOVERED = assess(FOCUS, [batch("901", 98.0)])
RECURRED = assess(FOCUS, [batch("901", 90.0)])
NO_BATCH = assess(FOCUS, [])


@pytest.mark.parametrize(
    ("basis", "recurrence", "expected"),
    [
        ("수율", RECOVERED, "유효"),
        ("수율", RECURRED, "미흡"),
        ("수율", NO_BATCH, "판단 보류"),
        (None, RECOVERED, "유효"),  # 이전 데이터는 수율로 본다
        ("기록·절차", RECOVERED, "판단 보류"),
        ("기록·절차", RECURRED, "미흡"),  # 재발했으면 어떤 조치든 효과를 인정하지 않는다
        ("공정 변수", RECOVERED, "판단 보류"),
    ],
)
def test_action_verdict_follows_the_criteria_basis(basis, recurrence, expected) -> None:
    facts = for_action(recurrence, basis)
    assert facts.effectiveness == expected
    assert facts.batches == recurrence.batches  # 비교 배치는 그대로


def test_non_yield_criteria_say_why_they_are_on_hold() -> None:
    facts = for_action(RECOVERED, "기록·절차")
    assert "재발 없음" in facts.reason and "품질 담당자 확인" in facts.reason
