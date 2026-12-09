"""알림 제목·요약·부족분, SSE id 줄 — DB 불필요."""

from datetime import datetime
from decimal import Decimal

import pytest

from app.api import sse
from app.repositories.notification_repository import NotificationRow
from app.schemas.notification import REPORT_SUMMARIES, NotificationStreamEvent
from app.services.notification_service import build_report_text, build_text, to_item


def _row(notification_type: str = "수율 일탈", **overrides: object) -> NotificationRow:
    row = NotificationRow(
        notification_id=3,
        notification_type=notification_type,
        title="t",
        summary="s",
        created_at=datetime(2021, 1, 22, 4, 12),
        read_at=None,
        recipient_id=7,
        order_id=8,
        step_no=3,
        yield_pct=Decimal("96.506"),
        yield_lower_limit=Decimal("97.684"),
        batch_no="851",
        process_name="타정",
        incident_id=51,
    )
    row.update(overrides)  # type: ignore[typeddict-item]
    return row


def test_deviation_text() -> None:
    assert build_text(
        "수율 일탈",
        batch_no="851",
        process_name="타정",
        yield_pct=Decimal("96.506"),
        yield_lower_limit=Decimal("97.684"),
    ) == ("수율 일탈, Batch 851", "타정 수율 96.506, 하한 97.684 아래")


def test_text_and_shortfall_above_upper_limit() -> None:
    _, summary = build_text(
        "수율 일탈",
        batch_no="851",
        process_name="타정",
        yield_pct=Decimal("100.200"),
        yield_lower_limit=Decimal("95.000"),
        yield_upper_limit=Decimal("100.000"),
    )
    assert summary == "타정 수율 100.200, 상한 100.000 위"
    detail = to_item(_row(yield_pct=Decimal("100.200"))).yield_detail
    assert detail is not None and detail.shortfall is None


def test_trend_text_uses_screen_label() -> None:
    title, summary = build_text(
        "수율 이상",
        batch_no="850",
        process_name="타정",
        yield_pct=Decimal("97.822"),
        yield_lower_limit=Decimal("97.684"),
    )
    assert title == "이상 추세, Batch 850"
    assert summary == "타정 수율 97.822, 하한 97.684 가까움"


def test_deviation_shortfall_is_lower_minus_actual_in_pp() -> None:
    item = to_item(_row())
    assert item.yield_detail is not None
    assert item.yield_detail.shortfall == Decimal("1.178")
    assert item.yield_detail.unit == "%p"
    assert (item.type_label, item.read, item.recipient_id) == ("수율 일탈", False, 7)
    assert item.target.model_dump() == {
        "order_id": 8,
        "batch_no": "851",
        "step_no": 3,
        "process_name": "타정",
        "incident_id": 51,
        "report": "incident",
    }
    assert item.popup_title == "Batch 851 수율 일탈"


def test_trend_has_no_shortfall() -> None:
    item = to_item(_row("수율 이상", yield_pct=Decimal("97.822")))
    assert item.type_label == "이상 추세"
    assert item.popup_title == "Batch 851 이상 추세"
    assert item.yield_detail is not None and item.yield_detail.shortfall is None


def test_without_yield_snapshot_there_is_no_detail() -> None:
    item = to_item(_row(yield_pct=None, step_no=None, process_name=None))
    assert item.yield_detail is None


def test_sse_event_with_id() -> None:
    event = NotificationStreamEvent(content=to_item(_row()), unread_count=1)
    line = sse.event(event.type, event, id=event.content.notification_id)
    assert line.startswith("id: 3\nevent: notification\ndata: {")
    assert line.endswith("\n\n")
    assert sse.event("delta", "x") == "event: delta\ndata: x\n\n"


PROGRESS = {
    "RCA 완료": ("RCA 보고서 작성 완료", "rca"),
    "RCA 승인": ("RCA 보고서 승인 완료", "rca"),
    "CAPA 완료": ("CAPA 분석 완료", "capa"),
    "CAPA 승인": ("CAPA 분석 승인 완료", "capa"),
    "유효성 평가": ("조치 수행·유효성 평가 완료", "effectiveness"),
    "CAPA 보고서 승인": ("CAPA 보고서 승인 완료", "capa"),
    "완료보고서 승인": ("완료보고서 승인 완료", "completion"),
}
"""시연 필수 알림 7종: 저장값 → (화면 이름, 버튼이 여는 보고서)."""

OLD = {
    "RCA 보고서": ("RCA 보고서 작성 완료", "rca"),
    "CAPA 보고서": ("CAPA 보고서 작성 완료", "capa"),
    "CAPA 수행 완료": ("CAPA 수행 완료", "capa"),
    "완료 보고서": ("유효성 평가 완료", "completion"),
}
"""더 만들지 않지만 이미 저장된 알림은 읽어야 하는 유형."""


def test_progress_text() -> None:
    assert build_report_text(
        batch_no="851",
        process_name="타정",
        document_no="RCA-2021-0122-851",
        notification_type="RCA 완료",
    ) == (
        "RCA 보고서 작성 완료, Batch 851",
        "타정 RCA-2021-0122-851 작성이 끝났습니다. RCA 보고서를 확인해 주세요",
    )
    for notification_type, (label, _) in PROGRESS.items():
        title, summary = build_report_text(
            batch_no="851",
            process_name="타정",
            document_no="DOC-851",
            notification_type=notification_type,  # type: ignore[arg-type]
        )
        assert title == f"{label}, Batch 851"
        assert summary.startswith("타정 DOC-851 ")


@pytest.mark.parametrize("notification_type", ["RCA 완료", "CAPA 완료", "유효성 평가"])
def test_text_for_both_people_does_not_ask_for_approval(notification_type: str) -> None:
    """공정 엔지니어와 품질 담당자가 같이 받는 알림에 한쪽만 할 수 있는 일을 쓰지 않는다."""
    assert "승인" not in REPORT_SUMMARIES[notification_type]


@pytest.mark.parametrize(("notification_type", "expected"), [*PROGRESS.items(), *OLD.items()])
def test_progress_label_and_report_button(
    notification_type: str, expected: tuple[str, str]
) -> None:
    item = to_item(_row(notification_type, yield_pct=None, yield_lower_limit=None))
    assert (item.type_label, item.target.report) == expected
    assert item.yield_detail is None
