"""유효성 평가 근거 문구 — 값이 없는 항목을 'None'으로 찍지 않는다 (DB 불필요)."""

from app.services.effectiveness_service import _detail


def test_missing_values_are_left_out() -> None:
    assert _detail(("시동 폐기", 24254, ""), ("불량", None, "")) == "시동 폐기 24254"
    assert _detail(("수율", "96.506", "%"), ("하한", "97.684", "%")) == "수율 96.506%, 하한 97.684%"
    assert _detail(("시동 폐기", None, ""), ("불량", None, "")) is None
