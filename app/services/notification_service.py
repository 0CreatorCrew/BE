"""알림 공통 모듈: 수율 감지 결과 → 수신자별 알림, 목록·미읽음 배지·읽음, 실시간 구독.

- 수율 알림(수율 일탈·이상 추세)은 **수율 감지 결과로만** 만든다. RCA 실행·CAPA는 수율 알림을
  만들거나 지우지 않는다. 같은 수신자·배치·공정·유형 알림은 1건(`notification_dedup_key`)이라, 같은
  감지 결과를 다시 받거나 RCA를 다시 실행해도 건수와 읽음 상태가 그대로다. 이상 추세 → 수율 일탈은
  유형이 달라 2건.
- 진행 알림은 각 단계가 상태 변경과 같은 트랜잭션에서 `notify_report`로 만든다 (수신자마다 사건당
  유형별 1건). Agent 작업이 끝나면 공정 엔지니어·품질 담당자에게, 품질 담당자가 승인하면 공정
  엔지니어에게만 보낸다: `RCA 완료`(`RcaService`) → `RCA 승인`(`RcaReportService.approve`)
  → `CAPA 완료`(`CapaAgentService`) → `CAPA 승인`(`CapaService.approve`) → `유효성 평가`
  (`CapaAgentService`) → `CAPA 보고서 승인`(`CapaService.approve_report`) → `완료보고서 승인`
  (`CompletionService.approve`). 버튼이 열 보고서는 `target.report`.
- 읽음: 지금 확인하기·수율 대시보드에서 보기로 배치를 열 때 `read_at`을 처음 한 번 기록한다.
  나중에 보기·알림 센터 닫기는 API를 부르지 않는다. 종 배지 = 미읽음 건수.
- 실시간: 알림을 DB에 커밋한 뒤, 구독은 DB를 폴링해 그 수신자의 새 알림을 보낸다 (RCA 진행 SSE와
  같은 방식). 워커 메모리로 밀어 주지 않으므로 워커가 여럿이어도, 연결이 끊겼다 다시 붙어도
  (`after_id` = 마지막으로 받은 알림 ID) 놓치는 알림이 없다.

트랜잭션: 호출마다 `Database.transaction()`으로 짧게 연다 (SSE 폴링이 세션을 붙잡지 않도록).
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import (
    NotificationInputError,
    NotificationNotFoundError,
    ReportNotFoundError,
)
from app.db import Database
from app.models import IncidentReport
from app.repositories.incident_repository import IncidentRepository
from app.repositories.notification_repository import NotificationRepository, NotificationRow
from app.schemas.notification import (
    DEVIATION,
    REPORT_SUMMARIES,
    TARGET_REPORTS,
    TYPE_LABELS,
    NotificationItem,
    NotificationListResponse,
    NotificationReadResponse,
    NotificationStreamEvent,
    NotificationTarget,
    NotificationType,
    UnreadCountResponse,
    YieldDetail,
    YieldEventRequest,
    YieldEventResult,
)

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 15.0
"""알림 SSE에서 새 알림이 없을 때 연결 유지 신호를 보내는 간격 (프록시·ALB idle 끊김 방지)."""
MAX_STREAM_SECONDS = 600.0
"""알림 SSE 한 연결의 최대 길이. 지나면 닫고 EventSource가 Last-Event-ID로 재연결한다."""
STREAM_BATCH = 50
"""폴링 한 번에 읽는 새 알림 수 (넘으면 다음 폴링에서 이어 읽는다)."""
LIST_LIMIT_MAX = 200
TITLE_MAX = 100
SUMMARY_MAX = 200

type RepositoryFactory = Callable[[AsyncSession], NotificationRepository]


def build_text(
    notification_type: str,
    *,
    batch_no: str,
    process_name: str,
    yield_pct: Decimal,
    yield_lower_limit: Decimal,
    yield_upper_limit: Decimal | None = None,
) -> tuple[str, str]:
    """알림 제목·한 줄 요약.

    >>> build_text("수율 일탈", batch_no="851", process_name="타정",
    ...            yield_pct=Decimal("96.506"), yield_lower_limit=Decimal("97.684"))
    ('수율 일탈, Batch 851', '타정 수율 96.506, 하한 97.684 아래')
    """
    title = f"{TYPE_LABELS[notification_type]}, Batch {batch_no}"
    if notification_type != DEVIATION:
        position = f"하한 {yield_lower_limit} 가까움"
    elif yield_upper_limit is not None and yield_pct > yield_upper_limit:
        position = f"상한 {yield_upper_limit} 위"
    else:
        position = f"하한 {yield_lower_limit} 아래"
    summary = f"{process_name} 수율 {yield_pct}, {position}"
    return title[:TITLE_MAX], summary[:SUMMARY_MAX]


def build_report_text(
    *,
    batch_no: str,
    process_name: str,
    document_no: str,
    notification_type: NotificationType,
) -> tuple[str, str]:
    """진행 알림 제목·한 줄 요약.

    >>> build_report_text(batch_no="851", process_name="타정", document_no="RCA-2021-0122-851",
    ...                   notification_type="RCA 완료")[0]
    'RCA 보고서 작성 완료, Batch 851'
    """
    title = f"{TYPE_LABELS[notification_type]}, Batch {batch_no}"
    summary = REPORT_SUMMARIES[notification_type].format(process=process_name, doc=document_no)
    return title[:TITLE_MAX], summary[:SUMMARY_MAX]


async def notify_report(
    session: AsyncSession,
    incident: IncidentReport,
    notification_type: NotificationType,
    document_no: str,
    recipients: Sequence[int | None],
) -> set[int]:
    """진행 알림. 담당자가 비어 있으면 건너뛰고, 같은 사건에 다시 보내도 수신자마다
    유형별 1건 (`notification_dedup_key`). 새로 만든 알림 ID."""
    people = [p for p in dict.fromkeys(recipients) if p is not None]
    if not people:
        return set()
    row = await IncidentRepository(session).get_row(incident.incident_id)
    if row is None:
        raise ReportNotFoundError(incident.incident_id, "incident")
    title, summary = build_report_text(
        batch_no=row["batch_no"],
        process_name=row["process_name"],
        document_no=document_no,
        notification_type=notification_type,
    )
    return await NotificationRepository(session).insert_ignore_duplicates(
        [
            {
                "notification_type": notification_type,
                "title": title,
                "summary": summary,
                "order_id": incident.order_id,
                "step_no": incident.step_no,
                "recipient_id": person_id,
            }
            for person_id in people
        ]
    )


def to_item(row: NotificationRow) -> NotificationItem:
    """DB 행 → 응답. 부족분(%p) = 적용 하한 − 실제 수율 (하한에 못 미친 수율 일탈만)."""
    detail = None
    if row["yield_pct"] is not None and row["yield_lower_limit"] is not None:
        shortfall = (
            row["yield_lower_limit"] - row["yield_pct"]
            if row["notification_type"] == DEVIATION and row["yield_pct"] < row["yield_lower_limit"]
            else None
        )
        detail = YieldDetail(
            process_name=row["process_name"],
            yield_pct=row["yield_pct"],
            yield_lower_limit=row["yield_lower_limit"],
            shortfall=shortfall,
        )
    type_label = TYPE_LABELS.get(row["notification_type"], row["notification_type"])
    return NotificationItem(
        notification_id=row["notification_id"],
        recipient_id=row["recipient_id"],
        notification_type=row["notification_type"],  # type: ignore[arg-type]
        type_label=type_label,
        title=row["title"],
        popup_title=f"Batch {row['batch_no']} {type_label}",
        summary=row["summary"],
        created_at=row["created_at"],
        read=row["read_at"] is not None,
        read_at=row["read_at"],
        target=NotificationTarget(
            order_id=row["order_id"],
            batch_no=row["batch_no"],
            step_no=row["step_no"],
            process_name=row["process_name"],
            incident_id=row["incident_id"],
            report=TARGET_REPORTS.get(row["notification_type"]),
        ),
        yield_detail=detail,
    )


async def notify_yield(repo: NotificationRepository, event: YieldEventRequest) -> YieldEventResult:
    """수율 일탈·이상 추세 한 건 → 수신자별 알림. 이미 있는 알림은 그대로 둔다.

    수신자를 생략하면 그 배치의 담당 공정 엔지니어·품질 담당자에게 보낸다. 커밋은 부른 쪽이 한다.
    """
    step = await repo.get_step(event.order_id, event.step_no)
    if step is None:
        raise NotificationInputError(
            f"배치 공정을 찾을 수 없습니다 (제조 ID {event.order_id}, 공정 순서 {event.step_no})"
        )
    recipient_ids = event.recipient_ids
    if recipient_ids is None:
        if step["engineer_id"] is None:
            raise NotificationInputError(
                f"배치 {step['batch_no']}에 담당 공정 엔지니어가 없습니다. 수신자를 지정해 주세요."
            )
        recipient_ids = [
            p for p in dict.fromkeys((step["engineer_id"], step["qa_id"])) if p is not None
        ]
    missing = set(recipient_ids) - await repo.existing_people(recipient_ids)
    if missing:
        raise NotificationInputError(f"없는 수신자입니다: {', '.join(map(str, sorted(missing)))}")

    lower = (
        event.yield_lower_limit
        if event.yield_lower_limit is not None
        else step["yield_lower_limit"]
    )
    title, summary = build_text(
        event.notification_type,
        batch_no=step["batch_no"],
        process_name=step["process_name"],
        yield_pct=event.yield_pct,
        yield_lower_limit=lower,
        yield_upper_limit=step["yield_upper_limit"],
    )
    common: dict[str, object] = {
        "notification_type": event.notification_type,
        "title": title,
        "summary": summary,
        "order_id": event.order_id,
        "step_no": event.step_no,
        "yield_pct": event.yield_pct,
        "yield_lower_limit": lower,
    }
    if event.detected_at is not None:
        common["created_at"] = event.detected_at
    created = await repo.insert_ignore_duplicates(
        [{**common, "recipient_id": rid} for rid in recipient_ids]
    )
    rows = await repo.find(
        recipient_ids=recipient_ids,
        order_id=event.order_id,
        step_no=event.step_no,
        notification_type=event.notification_type,
    )

    logger.info(
        "notifications created",
        extra={
            "notification_type": event.notification_type,
            "recipients": len(recipient_ids),
            "created_count": len(created),
        },
    )
    return YieldEventResult(notifications=[to_item(r) for r in rows], created=len(created))


class NotificationService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        repository_factory: RepositoryFactory = NotificationRepository,
    ) -> None:
        self._database = database
        self._settings = settings
        self._repository = repository_factory

    # ── 생성 (수율 감지 모듈이 부른다) ──────────────────────────────────────

    async def notify_yield_event(self, event: YieldEventRequest) -> YieldEventResult:
        """수율 일탈·이상 추세 한 건 → 수신자별 알림. 이미 있는 알림은 그대로 둔다.

        수신자를 생략하면 그 배치의 담당 공정 엔지니어·품질 담당자에게 보낸다.

        커밋한 뒤 돌려준다. SSE 구독은 커밋된 알림을 다음 폴링에서 보낸다.
        """
        async with self._database.transaction() as session:
            return await notify_yield(self._repository(session), event)

    # ── 조회 ─────────────────────────────────────────────────────────────────

    async def list_for(
        self, recipient_id: int, *, limit: int = 50, before_id: int | None = None
    ) -> NotificationListResponse:
        """최신순 한 쪽. `before_id`(앞 쪽의 마지막 알림)보다 이전 알림부터.

        보는 동안 새 알림이 와도 쪽 경계가 밀리지 않게 offset 대신 알림 ID로 이어 읽는다.
        """
        limit = min(limit, LIST_LIMIT_MAX)
        async with self._database.transaction() as session:
            repo = self._repository(session)
            before = None
            if before_id is not None:
                cursor = await repo.get_for(before_id, recipient_id)
                if cursor is None:
                    raise NotificationNotFoundError(before_id)
                before = (cursor["created_at"], cursor["notification_id"])
            # 1건 더 읽어 다음 쪽이 있는지 본다
            rows = await repo.list_for(recipient_id, limit=limit + 1, before=before)
            unread = await repo.count_unread(recipient_id)
        page = rows[:limit]
        return NotificationListResponse(
            items=[to_item(r) for r in page],
            unread_count=unread,
            next_before_id=page[-1]["notification_id"] if len(rows) > limit else None,
        )

    async def unread_count(self, recipient_id: int) -> UnreadCountResponse:
        async with self._database.transaction() as session:
            unread = await self._repository(session).count_unread(recipient_id)
        return UnreadCountResponse(unread_count=unread)

    # ── 읽음 ─────────────────────────────────────────────────────────────────

    async def mark_read(self, notification_id: int, recipient_id: int) -> NotificationReadResponse:
        """배치를 열었을 때. `read_at`은 처음 한 번만 기록한다 (다시 열어도 그대로)."""
        async with self._database.transaction() as session:
            repo = self._repository(session)
            await repo.mark_read(notification_id, recipient_id)
            row = await repo.get_for(notification_id, recipient_id)
            if row is None:
                raise NotificationNotFoundError(notification_id)
            unread = await repo.count_unread(recipient_id)
        return NotificationReadResponse(notification=to_item(row), unread_count=unread)

    # ── 실시간 구독 ───────────────────────────────────────────────────────────

    async def watch(
        self, recipient_id: int, after_id: int | None = None
    ) -> AsyncIterator[NotificationStreamEvent | None]:
        """수신자의 새 알림 구독. 시작 커서는 스트림 전에 읽는다.

        `after_id`(재연결 시 마지막으로 받은 알림 ID)가 있으면 그 뒤의 알림부터, 없으면 구독을
        연 뒤에 만든 알림부터 보낸다 (그 전 알림은 목록 API로 읽는다). `None`은 연결 유지 신호.
        """
        if after_id is None:
            async with self._database.transaction() as session:
                after_id = await self._repository(session).max_id(recipient_id)
        return self._watch(recipient_id, after_id)

    async def _watch(
        self, recipient_id: int, cursor: int
    ) -> AsyncIterator[NotificationStreamEvent | None]:
        loop = asyncio.get_running_loop()
        opened = last_sent = loop.time()
        first = True
        while loop.time() - opened < MAX_STREAM_SECONDS:
            if not first:
                await asyncio.sleep(self._settings.NOTIFICATION_POLL_SECONDS)
            first = False
            events = await self._poll(recipient_id, cursor)
            if not events:
                if loop.time() - last_sent >= HEARTBEAT_SECONDS:
                    last_sent = loop.time()
                    yield None
                continue
            for event in events:
                cursor = event.content.notification_id
                yield event
            last_sent = loop.time()

    async def _poll(self, recipient_id: int, cursor: int) -> list[NotificationStreamEvent]:
        async with self._database.transaction() as session:
            repo = self._repository(session)
            rows = await repo.list_after(recipient_id, cursor, limit=STREAM_BATCH)
            if not rows:
                return []
            unread = await repo.count_unread(recipient_id)
        return [NotificationStreamEvent(content=to_item(row), unread_count=unread) for row in rows]
