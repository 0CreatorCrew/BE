"""알림(`notification`). 목록·SSE·읽음은 모두 같은 행 모양(`NotificationRow`)을 돌려준다."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, TypedDict

from sqlalchemy import ScalarSelect, Select, and_, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    IncidentReport,
    ManufacturingOrder,
    MoStep,
    Notification,
    People,
    Process,
)


class StepInfo(TypedDict):
    batch_no: str
    engineer_id: int | None
    qa_id: int | None
    process_name: str
    yield_lower_limit: Decimal
    yield_upper_limit: Decimal | None


class NotificationRow(TypedDict):
    notification_id: int
    notification_type: str
    title: str
    summary: str
    created_at: datetime
    read_at: datetime | None
    recipient_id: int
    order_id: int
    step_no: int | None
    yield_pct: Decimal | None
    yield_lower_limit: Decimal | None
    batch_no: str
    process_name: str | None
    incident_id: int | None


def _incident_id() -> ScalarSelect[int]:
    """알림의 배치·공정에 생긴 사건. 알림과 유형이 같은 것을 먼저, 그다음 최신 1건.

    (배치, 공정)마다 사건이 하나라는 제약이 없어, 조인하면 알림이 여러 줄로 늘어난다.
    """
    i, n = IncidentReport, Notification
    return (
        select(i.incident_id)
        .where(i.order_id == n.order_id, i.step_no == n.step_no)
        .order_by((i.incident_type == n.notification_type).desc(), i.incident_id.desc())
        .limit(1)
        .correlate(n)
        .scalar_subquery()
    )


def _rows_query() -> Select[Any]:
    n = Notification
    return (
        select(
            n.notification_id,
            n.notification_type,
            n.title,
            n.summary,
            n.created_at,
            n.read_at,
            n.recipient_id,
            n.order_id,
            n.step_no,
            n.yield_pct,
            n.yield_lower_limit,
            ManufacturingOrder.batch_no,
            Process.process_name,
            _incident_id().label("incident_id"),
        )
        .join(ManufacturingOrder, ManufacturingOrder.order_id == n.order_id)
        .outerjoin(MoStep, and_(MoStep.order_id == n.order_id, MoStep.step_no == n.step_no))
        .outerjoin(Process, Process.process_id == MoStep.process_id)
    )


class NotificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _rows(self, stmt: Select[Any]) -> list[NotificationRow]:
        result = await self._session.execute(stmt)
        return [NotificationRow(**row) for row in result.mappings()]

    # ── 생성 ─────────────────────────────────────────────────────────────────

    async def get_step(self, order_id: int, step_no: int) -> StepInfo | None:
        """배치 공정 기준 (배치 번호, 담당 공정 엔지니어·품질 담당자, 공정 이름, 하한·상한)."""
        stmt = (
            select(
                ManufacturingOrder.batch_no,
                ManufacturingOrder.engineer_id,
                ManufacturingOrder.qa_id,
                Process.process_name,
                MoStep.yield_lower_limit,
                MoStep.yield_upper_limit,
            )
            .join(ManufacturingOrder, ManufacturingOrder.order_id == MoStep.order_id)
            .join(Process, Process.process_id == MoStep.process_id)
            .where(MoStep.order_id == order_id, MoStep.step_no == step_no)
        )
        row = (await self._session.execute(stmt)).mappings().first()
        return StepInfo(**row) if row is not None else None

    async def existing_people(self, person_ids: Sequence[int]) -> set[int]:
        stmt = select(People.person_id).where(People.person_id.in_(person_ids))
        return set(await self._session.scalars(stmt))

    async def insert_ignore_duplicates(self, rows: Sequence[dict[str, Any]]) -> set[int]:
        """알림을 넣는다. 같은 수신자·배치·공정·유형이 이미 있으면 건너뛴다.

        새로 만든 알림 ID를 돌려준다.
        """
        stmt = (
            insert(Notification)
            .values(list(rows))
            .on_conflict_do_nothing(constraint="notification_dedup_key")
            .returning(Notification.notification_id)
        )
        return set(await self._session.scalars(stmt))

    async def find(
        self, *, recipient_ids: Sequence[int], order_id: int, step_no: int, notification_type: str
    ) -> list[NotificationRow]:
        """같은 배치·공정·유형의 수신자별 알림."""
        n = Notification
        stmt = (
            _rows_query()
            .where(
                n.recipient_id.in_(recipient_ids),
                n.order_id == order_id,
                n.step_no == step_no,
                n.notification_type == notification_type,
            )
            .order_by(n.recipient_id)
        )
        return await self._rows(stmt)

    # ── 조회 ─────────────────────────────────────────────────────────────────

    async def list_for(
        self, recipient_id: int, *, limit: int, before: tuple[datetime, int] | None = None
    ) -> list[NotificationRow]:
        """수신자의 알림, 최신순 (발생 시각, 같으면 나중에 만든 것 먼저).

        `before`(발생 시각, 알림 ID)를 주면 그보다 뒤에 나올 알림부터.
        """
        n = Notification
        stmt = (
            _rows_query()
            .where(n.recipient_id == recipient_id)
            .order_by(n.created_at.desc(), n.notification_id.desc())
            .limit(limit)
        )
        if before is not None:
            stmt = stmt.where(tuple_(n.created_at, n.notification_id) < before)
        return await self._rows(stmt)

    async def list_after(
        self, recipient_id: int, after_id: int, *, limit: int
    ) -> list[NotificationRow]:
        """`after_id`보다 나중에 만든 알림, 만든 순서대로 (SSE 전달용)."""
        n = Notification
        stmt = (
            _rows_query()
            .where(n.recipient_id == recipient_id, n.notification_id > after_id)
            .order_by(n.notification_id)
            .limit(limit)
        )
        return await self._rows(stmt)

    async def get_for(self, notification_id: int, recipient_id: int) -> NotificationRow | None:
        n = Notification
        stmt = _rows_query().where(
            n.notification_id == notification_id, n.recipient_id == recipient_id
        )
        rows = await self._rows(stmt)
        return rows[0] if rows else None

    async def count_unread(self, recipient_id: int) -> int:
        n = Notification
        stmt = (
            select(func.count())
            .select_from(n)
            .where(n.recipient_id == recipient_id, n.read_at.is_(None))
        )
        return int(await self._session.scalar(stmt) or 0)

    async def max_id(self, recipient_id: int) -> int:
        """수신자의 가장 최근 알림 ID (없으면 0). SSE 시작 커서."""
        n = Notification
        stmt = select(func.coalesce(func.max(n.notification_id), 0)).where(
            n.recipient_id == recipient_id
        )
        return int(await self._session.scalar(stmt) or 0)

    # ── 읽음 ─────────────────────────────────────────────────────────────────

    async def mark_read(self, notification_id: int, recipient_id: int) -> None:
        """읽은 일시를 처음 한 번만 기록한다 (이미 읽었으면 그대로)."""
        n = Notification
        await self._session.execute(
            update(n)
            .where(
                n.notification_id == notification_id,
                n.recipient_id == recipient_id,
                n.read_at.is_(None),
            )
            .values(read_at=func.now())
        )
