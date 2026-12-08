"""배치 카드 규칙: 공정 상태, 지금 볼 공정, 양품 수, 로트 평균 비교. DB 불필요."""

from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest

from app.services.batch_service import compare_row, current_step, good_quantities, step_state

START, END = datetime(2021, 1, 21, 12, 1), datetime(2021, 1, 22, 3, 57)


def _step(step_no: int, *, start: bool = False, end: bool = False, yield_pct=None) -> dict:
    return {
        "step_no": step_no,
        "work_start": START if start or end else None,
        "work_end": END if end else None,
        "yield_pct": yield_pct,
    }


@pytest.mark.parametrize(
    ("step", "open_steps", "expected"),
    [
        (_step(3), (), "수행 전"),
        (_step(3, start=True), (), "진행 중"),
        (_step(3, end=True), (), "완료"),
        (_step(3, end=True), (3,), "진행 중"),  # 끝났지만 사건이 열려 있다
        (_step(3, end=True), (2,), "완료"),
        (_step(3, yield_pct=98), (), "완료"),  # 작업 시각 없이 수율만 적재
    ],
)
def test_step_state(step: dict[str, Any], open_steps: tuple[int, ...], expected: str) -> None:
    assert step_state(step, open_steps) == expected


DONE = [_step(1, end=True), _step(2, end=True), _step(3, end=True, yield_pct=94)]


@pytest.mark.parametrize(
    ("steps", "open_steps", "expected"),
    [
        ([*DONE, _step(4, start=True)], (3,), 3),  # 열린 사건이 먼저
        ([*DONE, _step(4, start=True)], (), 4),
        ([*DONE, _step(4, end=True)], (), 3),  # 다 끝났으면 수율이 있는 공정
        (DONE[:2], (), 2),
        ([_step(1), _step(2)], (), None),
        ([], (), None),
    ],
)
def test_current_step(steps: list[dict], open_steps: tuple[int, ...], expected) -> None:
    step = current_step(steps, open_steps)
    assert (step and step["step_no"]) == expected


@pytest.mark.parametrize(
    ("basis", "unit", "output", "expected"),
    [
        ("1920000", "정", "1852915", (1875533, 22618)),  # 화면 예시 (Batch 851)
        ("1920000", "정", "1900000", (1875533, 0)),
        ("1920000", "정", None, (1875533, None)),
        ("100", "kg", "97", (97.684, 0.684)),  # 무게는 올림하지 않는다
        (None, None, "1852915", (None, None)),
    ],
)
def test_good_quantities(basis, unit, output, expected) -> None:
    step = {
        "yield_lower_limit": Decimal("97.684"),
        "yield_basis_qty": basis and Decimal(basis),
        "yield_basis_unit": unit,
        "actual_output": output and Decimal(output),
    }
    assert good_quantities(step) == expected


def test_compare_row_ignores_missing_values() -> None:
    row = compare_row("x", "항목", "분", Decimal("212"), [Decimal("74"), None, Decimal("80")])
    assert row is not None
    assert (row.value, row.average, row.diff, row.n_used) == (212, 77, 135, 2)

    no_average = compare_row("x", "항목", None, 5, [None])
    assert no_average is not None
    assert (no_average.average, no_average.diff, no_average.n_used) == (None, None, 0)

    no_value = compare_row("x", "항목", None, None, [5])
    assert no_value is not None
    assert (no_value.value, no_value.average, no_value.diff) == (None, 5, None)

    assert compare_row("x", "항목", None, None, [None]) is None
