"""시연 배치 적재·삭제. 값은 서비스가 만들거나 SQL 파일에서 읽고, 여기서는 넣고 지우기만 한다."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Table,
    delete,
    func,
    insert,
    or_,
    select,
    text,
    tuple_,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import Base
from app.models import (
    BrStep,
    BrStepEquipment,
    BrTabletingLog,
    IncidentReport,
    IpcItem,
    ManufacturingOrder,
    MoStep,
    People,
    Process,
    RcaReport,
)

type Row = dict[str, Any]


def _belongs_to(table: Table, order_ids: Sequence[int]) -> ColumnElement[bool] | None:
    """이 표에서 제조지시에 딸린 행 (FK를 거슬러 올라간다). 제조지시와 무관한 표면 None."""
    root = ManufacturingOrder.__table__
    if table is root:
        return root.c.order_id.in_(order_ids)
    conditions = []
    for fk in table.foreign_key_constraints:
        parent_rows = _belongs_to(fk.referred_table, order_ids)
        if parent_rows is not None:
            parent = select(*(e.column for e in fk.elements)).where(parent_rows)
            conditions.append(tuple_(*fk.columns).in_(parent))
    return or_(*conditions) if conditions else None


class DemoRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self) -> None:
        """시연 데이터 쓰기를 한 번에 하나씩 (`data/dump.sql`과 같은 잠금). 커밋하면 풀린다."""
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('powder_trace.seed', 0))")
        )

    async def get_order(self, batch_no: str) -> ManufacturingOrder | None:
        return await self._session.scalar(
            select(ManufacturingOrder).where(ManufacturingOrder.batch_no == batch_no)
        )

    async def list_steps(self, order_id: int) -> list[Row]:
        """배치의 공정 기준 (공정 순서, 공정, 수율 상한)."""
        stmt = (
            select(
                MoStep.step_no, MoStep.process_id, MoStep.yield_upper_limit, Process.process_name
            )
            .join(Process, Process.process_id == MoStep.process_id)
            .where(MoStep.order_id == order_id)
            .order_by(MoStep.step_no)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def get_limits(
        self, order_id: int, step_no: int
    ) -> tuple[Decimal | None, Decimal | None]:
        """배치 공정의 수율 하한·상한."""
        row = (
            await self._session.execute(
                select(MoStep.yield_lower_limit, MoStep.yield_upper_limit).where(
                    MoStep.order_id == order_id, MoStep.step_no == step_no
                )
            )
        ).one_or_none()
        return (row[0], row[1]) if row else (None, None)

    async def get_equipment_id(self, order_id: int, step_no: int) -> int | None:
        return await self._session.scalar(
            select(BrStepEquipment.equipment_id)
            .where(BrStepEquipment.order_id == order_id, BrStepEquipment.step_no == step_no)
            .order_by(BrStepEquipment.equipment_id)
            .limit(1)
        )

    async def get_yield(self, order_id: int, step_no: int) -> Decimal | None:
        return await self._session.scalar(
            select(BrStep.yield_pct).where(BrStep.order_id == order_id, BrStep.step_no == step_no)
        )

    async def get_max_ejection(self, order_id: int, step_no: int) -> Decimal | None:
        log = BrTabletingLog
        return await self._session.scalar(
            select(func.max(log.ejection)).where(log.order_id == order_id, log.step_no == step_no)
        )

    async def get_department(self, person_id: int | None) -> str | None:
        return await self._session.scalar(
            select(People.department).where(People.person_id == person_id)
        )

    async def ipc_item_ids(self) -> dict[str, int]:
        rows = await self._session.execute(select(IpcItem.item_code, IpcItem.ipc_item_id))
        return {code: item_id for code, item_id in rows}

    async def run_sql(self, statements: Sequence[str]) -> None:
        """배치 기록 SQL 파일의 문장들. 바인드 변수 해석 없이 드라이버로 그대로 보낸다."""
        connection = await self._session.connection()
        for statement in statements:
            await connection.exec_driver_sql(statement)

    async def insert(self, model: type, rows: Sequence[Row]) -> None:
        """같은 열을 가진 행들을 넣는다."""
        if rows:
            await self._session.execute(insert(model), list(rows))

    async def insert_incident(self, values: Row) -> int:
        stmt = insert(IncidentReport).values(values).returning(IncidentReport.incident_id)
        return await self._session.scalar(stmt)

    # ── 삭제 ─────────────────────────────────────────────────────────────────

    async def lock_incidents(self, order_ids: Sequence[int]) -> list[int]:
        """배치의 사건을 잠근다 (RCA·CAPA의 결과 저장과 순서를 맞춘다)."""
        stmt = (
            select(IncidentReport.incident_id)
            .where(IncidentReport.order_id.in_(order_ids))
            .order_by(IncidentReport.incident_id)
            .with_for_update()
        )
        return list(await self._session.scalars(stmt))

    async def list_rca_ids(self, incident_ids: Sequence[int]) -> list[int]:
        stmt = select(RcaReport.rca_id).where(RcaReport.incident_id.in_(incident_ids))
        return list(await self._session.scalars(stmt))

    async def delete_orders(self, order_ids: Sequence[int]) -> dict[str, int]:
        """제조지시와 거기 딸린 모든 행(배치 기록·알림·보고서)을 자식 표부터 지운다.

        딸린 표는 FK로 찾으므로 표가 늘어도 고치지 않는다. 표 이름 → 지운 행 수 (0건은 뺀다).
        """
        deleted: dict[str, int] = {}
        for table in reversed(Base.metadata.sorted_tables):
            rows = _belongs_to(table, order_ids)
            if rows is None:
                continue
            result = await self._session.execute(delete(table).where(rows))
            if result.rowcount:
                deleted[table.name] = result.rowcount
        return deleted
