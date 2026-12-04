"""알림 (화면 1 수율 일탈 알림 창, 2 알림 센터, 종 배지).

수신자는 인증 전이라 query `recipient_id`(= people.person_id)로 받는다. JWT를 도입하면
토큰의 사용자로 바꾼다 (`get_authenticated_user_id`). 다른 수신자의 알림은 404.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import StreamingResponse

from app.api import sse
from app.api.deps import NotificationServiceDep
from app.schemas.notification import (
    NotificationListResponse,
    NotificationReadResponse,
    NotificationStreamEvent,
    UnreadCountResponse,
    YieldEventRequest,
    YieldEventResult,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])

RecipientId = Annotated[int, Query(description="수신자 ID (people.person_id). 인증 전 임시")]

_SSE_RESPONSE = sse.response_doc(
    "SSE. 새 알림마다 `id: <notification_id>` / `event: notification` / "
    "`data: <NotificationStreamEvent JSON>`. 알림 ID는 목록 API와 같다. 새 알림이 없으면 15초마다 "
    "`: ping`. 10분이 지나면 닫히고, EventSource가 `Last-Event-ID`로 재연결하면 끊긴 동안 만든 "
    "알림부터 받는다."
)


@router.post(
    "/yield-events",
    status_code=status.HTTP_201_CREATED,
    summary="수율 감지 결과 → 수신자별 알림 (수율 감지 모듈용)",
    description=(
        "수율 일탈 또는 이상 추세(`수율 이상`) 한 건을 받아 수신자마다 알림을 만든다. "
        "같은 수신자·배치·공정·유형의 알림이 이미 있으면 새로 만들지 않고 기존 알림을 돌려준다 "
        "(RCA를 다시 실행하거나 같은 감지 결과를 다시 보내도 건수·읽음 상태 유지). "
        "없는 배치 공정·수신자는 422."
    ),
)
async def create_yield_notifications(
    event: YieldEventRequest, service: NotificationServiceDep
) -> YieldEventResult:
    return await service.notify_yield_event(event)


@router.get("", summary="알림 목록 (최신순) + 미읽음 건수")
async def list_notifications(
    recipient_id: RecipientId,
    service: NotificationServiceDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> NotificationListResponse:
    return await service.list_for(recipient_id, limit=limit)


@router.get("/unread-count", summary="종 배지: 미읽음 알림 건수")
async def get_unread_count(
    recipient_id: RecipientId, service: NotificationServiceDep
) -> UnreadCountResponse:
    return await service.unread_count(recipient_id)


@router.get(
    "/events",
    summary="새 알림 구독 (SSE)",
    description=(
        "알림이 DB에 저장된 뒤 이 수신자의 연결로 보낸다. 시작 위치: `Last-Event-ID` 헤더 → "
        "`after_id` → 없으면 연결한 뒤 만든 알림부터 (그 전 알림은 목록 API)."
    ),
    response_class=StreamingResponse,
    responses=_SSE_RESPONSE,
)
async def stream_notifications(
    recipient_id: RecipientId,
    service: NotificationServiceDep,
    after_id: Annotated[
        int | None, Query(ge=0, description="마지막으로 받은 알림 ID. 이 뒤의 알림부터")
    ] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    cursor = int(last_event_id) if last_event_id and last_event_id.isdigit() else after_id
    events = await service.watch(recipient_id, cursor)
    return sse.sse_response(_notification_sse(events))


async def _notification_sse(
    events: AsyncIterator[NotificationStreamEvent | None],
) -> AsyncIterator[str]:
    yield sse.retry()
    async for event in events:
        if event is None:
            yield sse.PING
            continue
        yield sse.event(event.type, event, id=event.content.notification_id)


@router.post(
    "/{notification_id}/read",
    summary="알림 읽음 (지금 확인하기 · 수율 대시보드에서 보기로 배치를 열 때)",
    description=(
        "`read_at`을 처음 한 번만 기록한다. 같은 알림을 다시 열어도 그대로다. "
        "나중에 보기·알림 센터 닫기는 이 API를 부르지 않는다 (알림 상태 유지)."
    ),
)
async def mark_notification_read(
    notification_id: int, recipient_id: RecipientId, service: NotificationServiceDep
) -> NotificationReadResponse:
    return await service.mark_read(notification_id, recipient_id)
