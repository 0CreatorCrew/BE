"""발생보고서 초안 문장 — DB 불필요."""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from app.services.incident_draft import DraftFacts, EjectionWindow, draft_texts

FACTS = DraftFacts(
    process_name="타정",
    judgment="하한 미달",
    yield_pct=Decimal("94.002"),
    lower=Decimal("95.000"),
    upper=Decimal("100.000"),
    batch_size=100_000,
    good_qty=94_002,
    rejected=4_998,
    ejection_max=Decimal("288.0000"),
    baseline_batch="850",
    baseline_yield=Decimal("98.400"),
    baseline_ejection_max=Decimal("155.0000"),
    window=EjectionWindow(datetime(2026, 11, 25, 9, 20), datetime(2026, 11, 25, 10, 50), 4_000),
)


def test_below_lower_limit() -> None:
    texts = draft_texts(FACTS)
    assert all(texts.values())
    assert "94.002%로 하한 95%에 0.998%p 미달했다" in texts["occurrence_detail"]
    assert "288 N(비교 배치 850: 155 N)" in texts["field_check_result"]
    assert "09:20~10:50 사이에 선별 불량 4,998정 중 4,000정" in texts["field_check_result"]
    assert "09:20~10:50 생산분을 우선 보류" in texts["initial_action"]
    assert len(texts["disposition"]) <= 20  # incident_report.disposition VARCHAR(20)


def test_above_upper_limit_without_ejection_window() -> None:
    texts = draft_texts(
        replace(FACTS, judgment="상한 초과", yield_pct=Decimal("100.200"), window=None)
    )
    assert "상한 100%를 0.2%p 초과했다" in texts["occurrence_detail"]
    assert "넘은 구간은 없다" in texts["field_check_result"]
    assert texts["initial_action"] == "해당 배치 출하 보류 후 타정 기록 확인"
