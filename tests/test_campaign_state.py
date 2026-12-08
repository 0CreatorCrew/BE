"""수율 대시보드 배치 상태 규칙. DB 불필요."""

from datetime import datetime
from decimal import Decimal

import pytest

from app.services.campaign_service import batch_state
from app.services.report_workflow import CLOSED, LIFECYCLE

START = datetime(2026, 11, 24, 8, 54)


def _row(yield_pct: str | None = None, **values: object) -> dict[str, object]:
    return {
        "yield_pct": None if yield_pct is None else Decimal(yield_pct),
        "yield_lower_limit": Decimal("95.000"),
        "yield_upper_limit": Decimal("100.000"),
        "work_start": START,
        "incident_status": None,
        **values,
    }


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (_row("98.400"), "정상"),
        (_row("95.000"), "정상"),  # 하한과 같으면 이내
        (_row("100.000"), "정상"),
        (_row("94.999"), "조치 필요"),
        (_row("100.001"), "조치 필요"),
        (_row("100.001", yield_upper_limit=None), "정상"),  # 상한 기준 없음
        (_row("94.002", incident_status=CLOSED), "종결"),
        (_row(), "현재 공정"),
        (_row(work_start=None), "예정"),
    ],
)
def test_batch_state(row: dict[str, object], expected: str) -> None:
    assert batch_state(row) == expected


@pytest.mark.parametrize("status", [s for s in LIFECYCLE if s != CLOSED])
def test_open_incident_needs_action_even_within_limits(status: str) -> None:
    assert batch_state(_row("98.400", incident_status=status)) == "조치 필요"
