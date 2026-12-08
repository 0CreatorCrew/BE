"""알림 API — 실제 PostgreSQL 18 (testcontainers).

Issue #9 완료 조건:
1. 타정 수율 96.506%, 하한 97.684% → 부족분 1.178%p.
   팝업(생성 응답·SSE)과 알림 센터(목록)의 ID가 같다.
2. 이상 추세 → 수율 일탈 → (RCA 다시 실행 = 같은 감지 결과 다시 받음) → 수신자별 2건.
3. 미읽음 2건에서 나중에 보기(호출 없음) → 2건, 배치를 열면 1건, 같은 알림을 다시 열어도 1건.
4. A가 읽어도 B의 미읽음은 그대로. B가 구독하지 않는 동안 만든 알림도 목록·재연결 SSE로 받는다.

RCA 재실행이 알림을 바꾸지 않는 것은 `tests/db/test_rca.py::test_rca_rerun_keeps_edited_fields`.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.config import get_settings
from app.db import Database
from app.models import ManufacturingOrder, Notification
from app.schemas.notification import NotificationStreamEvent, YieldEventRequest
from app.services.notification_service import NotificationService
from tests.db import report_seed as seed
from tests.db.accounts import add_accounts, login
from tests.db.test_investigation_context import TABLETING, _seed

pytestmark = pytest.mark.anyio

URL = "/api/v1/notifications"
A, B = 7, 8
FOCUS_ORDER = 8  # B8: 타정 수율 96.506, 하한 97.684


async def _prepare(db: Database) -> None:
    await _seed(db)
    await add_accounts(db, A, B)


def _event(notification_type: str = "수율 일탈", **overrides: object) -> dict:
    body = {
        "notification_type": notification_type,
        "order_id": FOCUS_ORDER,
        "step_no": TABLETING,
        "yield_pct": "96.506" if notification_type == "수율 일탈" else "97.822",
        "recipient_ids": [A, B],
    }
    body.update(overrides)
    return body


async def _notify(client: AsyncClient, body: dict) -> dict:
    response = await client.post(f"{URL}/yield-events", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def _list(client: AsyncClient, recipient_id: int) -> dict:
    await login(client, recipient_id)
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    return response.json()


async def _read(client: AsyncClient, notification_id: int, recipient_id: int) -> dict:
    await login(client, recipient_id)
    response = await client.post(f"{URL}/{notification_id}/read")
    assert response.status_code == 200, response.text
    return response.json()


def _service(db: Database) -> NotificationService:
    settings = get_settings().model_copy(update={"NOTIFICATION_POLL_SECONDS": 0.05})
    return NotificationService(db, settings)


async def _next_event(
    events: AsyncIterator[NotificationStreamEvent | None],
) -> NotificationStreamEvent:
    async def _first() -> NotificationStreamEvent:
        async for event in events:
            if event is not None:
                return event
        raise AssertionError("stream ended")

    return await asyncio.wait_for(_first(), timeout=5)


async def test_deviation_popup_data_and_same_id_everywhere(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    service = _service(database)
    stream = await service.watch(A)  # 팝업: 연결한 뒤 만든 알림을 받는다

    async with aclosing(stream):
        created = await _notify(client, _event(yield_lower_limit=None))
        pushed = await _next_event(stream)

    assert created["created"] == 2
    assert pushed.content.notification_id == _id_for(created, A)
    popup = next(n for n in created["notifications"] if n["recipient_id"] == A)
    detail = popup["yield_detail"]
    assert detail == {
        "process_name": "타정",
        "yield_pct": "96.506",
        "yield_lower_limit": "97.684",  # 생략하면 mo_step 하한
        "shortfall": "1.178",
        "unit": "%p",
    }
    assert popup["title"] == "수율 일탈, Batch B8"
    assert popup["popup_title"] == "Batch B8 수율 일탈"
    assert popup["summary"] == "타정 수율 96.506, 하한 97.684 아래"
    assert popup["target"] == {
        "order_id": FOCUS_ORDER,
        "batch_no": "B8",
        "step_no": TABLETING,
        "process_name": "타정",
        "incident_id": seed.INCIDENT,
        "report": "incident",
    }
    assert popup["read"] is False
    assert pushed.unread_count == 1

    center = await _list(client, A)
    assert [n["notification_id"] for n in center["items"]] == [pushed.content.notification_id]
    assert center["unread_count"] == 1


async def test_trend_then_deviation_are_two_and_redetection_keeps_them(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    trend = await _notify(client, _event("수율 이상", detected_at="2021-01-21T12:00:00"))
    deviation = await _notify(client, _event())
    assert (trend["created"], deviation["created"]) == (2, 2)
    await _read(client, _id_for(deviation, A), A)

    again = await _notify(client, _event())  # 같은 감지 결과를 다시 받음 (예: RCA 다시 실행 후)
    assert again["created"] == 0
    assert {n["notification_id"] for n in again["notifications"]} == {
        n["notification_id"] for n in deviation["notifications"]
    }
    assert next(n for n in again["notifications"] if n["recipient_id"] == A)["read"] is True

    for recipient in (A, B):
        items = (await _list(client, recipient))["items"]
        assert [n["type_label"] for n in items] == ["수율 일탈", "이상 추세"]  # 최신순
        assert items[1]["created_at"] == "2021-01-21T12:00:00+09:00"
        assert items[1]["yield_detail"]["shortfall"] is None


async def test_times_are_kst_whoever_writes_them(client: AsyncClient, database: Database) -> None:
    """감지 모듈이 준 시각(UTC)도, DB가 찍는 시각도 같은 KST로 저장하고 +09:00을 붙여 준다."""
    await _prepare(database)
    await _notify(client, _event("수율 이상", detected_at="2021-01-21T03:00:00Z"))
    before = datetime.now(UTC)
    await _notify(client, _event())

    deviation, trend = (await _list(client, A))["items"]
    assert trend["created_at"] == "2021-01-21T12:00:00+09:00"
    assert deviation["created_at"].endswith("+09:00")
    created_at = datetime.fromisoformat(deviation["created_at"])
    assert abs(created_at - before) < timedelta(minutes=1)


async def test_later_keeps_unread_and_read_is_recorded_once(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    await _notify(client, _event("수율 이상"))
    await _notify(client, _event())

    # 나중에 보기·알림 센터 닫기는 API를 부르지 않는다 → 그대로 2건
    center = await _list(client, A)
    assert center["unread_count"] == 2
    target = center["items"][0]["notification_id"]

    first = await _read(client, target, A)
    assert first["unread_count"] == 1
    assert first["notification"]["read"] is True
    read_at = first["notification"]["read_at"]

    again = await _read(client, target, A)
    assert again["unread_count"] == 1
    assert again["notification"]["read_at"] == read_at  # 최초 한 번만 기록

    badge = await client.get(f"{URL}/unread-count", params={"recipient_id": B})
    assert badge.json() == {"unread_count": 1}


async def test_recipients_are_independent_and_offline_alerts_arrive(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    service = _service(database)
    trend = await _notify(client, _event("수율 이상"))
    last_seen = _id_for(trend, B)  # B가 이상 추세 알림까지 받고 연결이 끊김

    # B 오프라인 동안 수율 일탈 발생, A는 읽음
    deviation = await _notify(client, _event())
    await _read(client, _id_for(deviation, A), A)
    assert (await _list(client, A))["unread_count"] == 1

    b_center = await _list(client, B)
    assert b_center["unread_count"] == 2
    assert [n["notification_id"] for n in b_center["items"]] == [
        _id_for(deviation, B),
        last_seen,
    ]

    # 재연결(Last-Event-ID = 마지막으로 받은 ID) → 끊긴 동안 만든 알림부터
    async with aclosing(await service.watch(B, last_seen)) as stream:
        missed = await _next_event(stream)
    assert missed.content.notification_id == _id_for(deviation, B)
    assert missed.unread_count == 2


async def test_other_recipient_cannot_read_and_bad_input_is_422(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    created = await _notify(client, _event(recipient_ids=[A]))
    [notification] = created["notifications"]
    await login(client, B)

    response = await client.post(
        f"{URL}/{notification['notification_id']}/read", params={"recipient_id": A}
    )
    assert response.status_code == 404
    assert (await _list(client, A))["unread_count"] == 1

    unknown_step = await client.post(f"{URL}/yield-events", json=_event(step_no=99))
    assert unknown_step.status_code == 422
    unknown_person = await client.post(f"{URL}/yield-events", json=_event(recipient_ids=[A, 999]))
    assert unknown_person.status_code == 422
    async with database.transaction() as session:
        assert len(list(await session.scalars(select(Notification)))) == 1


async def test_incident_id_follows_the_incident(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    order = FOCUS_ORDER - 1  # 아직 사건이 없는 배치
    created = await _notify(client, _event(order_id=order, recipient_ids=[A]))
    [notification] = created["notifications"]
    assert notification["target"]["incident_id"] is None

    async def add(incident_id: int, incident_type: str) -> None:
        await seed.add_incident(
            database,
            incident_id,
            order,
            incident_no=f"INC-{incident_id}",
            incident_type=incident_type,
            engineer_id=None,
            qa_id=None,
        )

    async def incident_id() -> int | None:
        body = await _read(client, notification["notification_id"], A)
        return body["notification"]["target"]["incident_id"]

    await add(31, "수율 이상")  # 유형이 다른 사건뿐이면 그것이라도
    assert await incident_id() == 31
    await add(32, "수율 일탈")
    await add(33, "수율 이상")  # 더 최신이지만 알림과 유형이 다르다
    assert await incident_id() == 32
    await add(34, "수율 일탈")
    assert await incident_id() == 34

    # 사건이 여러 건이어도 알림은 1건
    assert len((await _list(client, A))["items"]) == 1


async def test_list_pages_without_overlap(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    same_time = "2021-01-22T04:13:00"
    for order in (1, 2, 3, 4):  # 발생 시각이 같은 알림 4건
        await _notify(client, _event(order_id=order, detected_at=same_time))
    # 나중에 만들었지만 발생 시각은 더 이르다 → ID 순서와 목록 순서가 다르다
    await _notify(client, _event(order_id=5, detected_at="2021-01-20T00:00:00"))
    expected = [n["notification_id"] for n in (await _list(client, A))["items"]]

    async def page(before_id: int | None) -> dict:
        params = {"limit": 2} | ({"before_id": before_id} if before_id else {})
        response = await client.get(URL, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    first = await page(None)
    seen = [n["notification_id"] for n in first["items"]]
    assert first["next_before_id"] == seen[-1]
    await _notify(client, _event(order_id=6))  # 보는 동안 새 알림 도착
    cursor = first["next_before_id"]
    sizes = [len(seen)]
    while cursor is not None:
        body = await page(cursor)
        assert body["unread_count"] == 6
        seen += [n["notification_id"] for n in body["items"]]
        sizes.append(len(body["items"]))
        cursor = body["next_before_id"]

    assert seen == expected
    assert sizes == [2, 2, 1]


async def test_last_page_that_fills_limit_has_no_next(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    await _notify(client, _event("수율 이상"))
    await _notify(client, _event())
    await login(client, A)
    body = (await client.get(URL, params={"limit": 2})).json()
    assert (len(body["items"]), body["next_before_id"]) == (2, None)


async def test_before_id_must_be_my_notification(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    created = await _notify(client, _event())
    await login(client, A)
    for before_id in (_id_for(created, B), 9999):
        response = await client.get(URL, params={"before_id": before_id})
        assert response.status_code == 404
    assert (await client.get(URL, params={"before_id": 0})).status_code == 422


async def test_service_call_matches_http(database: Database) -> None:
    """감지 모듈이 같은 프로세스에서 서비스를 직접 불러도 같은 결과."""
    await _prepare(database)
    service = _service(database)
    result = await service.notify_yield_event(
        YieldEventRequest.model_validate(
            _event(recipient_ids=[A, A], detected_at=datetime(2021, 1, 22, 4, 12))
        )
    )
    assert result.created == 1
    [item] = result.notifications
    assert item.created_at == datetime(2021, 1, 22, 4, 12)
    listed = await service.list_for(A)
    assert [n.notification_id for n in listed.items] == [item.notification_id]


def _id_for(result: dict, recipient_id: int) -> int:
    return next(
        n["notification_id"] for n in result["notifications"] if n["recipient_id"] == recipient_id
    )


async def test_recipient_defaults_to_batch_engineer(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    body = _event()
    del body["recipient_ids"]

    response = await client.post(f"{URL}/yield-events", json=body)
    assert response.status_code == 422
    assert "담당 공정 엔지니어" in response.json()["detail"]

    async with database.transaction() as session:
        await session.execute(
            update(ManufacturingOrder)
            .where(ManufacturingOrder.order_id == FOCUS_ORDER)
            .values(engineer_id=A, qa_id=B)
        )
    created = await _notify(client, body)  # 담당 공정 엔지니어·품질 담당자
    assert [n["recipient_id"] for n in created["notifications"]] == [A, B]

    explicit = await _notify(client, _event(recipient_ids=[B]))
    assert [n["recipient_id"] for n in explicit["notifications"]] == [B]


async def test_stored_notifications_of_stopped_types_are_still_listed(
    client: AsyncClient, database: Database
) -> None:
    """더 만들지 않는 유형도 이미 저장된 알림은 목록과 SSE로 읽힌다."""
    await _prepare(database)
    stopped = ["RCA 보고서", "CAPA 보고서", "CAPA 수행 완료", "완료 보고서"]
    async with database.transaction() as session:
        for kind in stopped:
            session.add(
                Notification(
                    notification_type=kind,
                    title=f"{kind}, Batch B8",
                    summary="예전 알림",
                    recipient_id=A,
                    order_id=FOCUS_ORDER,
                    step_no=TABLETING,
                )
            )
            await session.flush()

    body = await _list(client, A)
    assert [n["notification_type"] for n in reversed(body["items"])] == stopped
    async with aclosing(await _service(database).watch(A, after_id=0)) as stream:
        for kind in stopped:
            assert (await _next_event(stream)).content.notification_type == kind
