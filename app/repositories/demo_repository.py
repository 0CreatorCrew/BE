"""시연 배치 적재·삭제. 값은 서비스가 만들고 여기서는 넣고 지우기만 한다."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Numeric,
    Table,
    cast,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import Base
from app.models import (
    BatchRecord,
    BrMaterialUsage,
    BrStep,
    BrStepEquipment,
    BrTabletingLog,
    BrTabletingSummary,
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

    async def is_recorded(self, order_id: int) -> bool:
        """배치 기록이 있는지. 없으면 예정 제조지시다 (적재 전이거나 삭제로 되돌린 배치)."""
        stmt = select(BatchRecord.record_id).where(BatchRecord.order_id == order_id).limit(1)
        return await self._session.scalar(stmt) is not None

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

    async def get_equipment_id(self, order_id: int, step_no: int) -> int | None:
        return await self._session.scalar(
            select(BrStepEquipment.equipment_id)
            .where(BrStepEquipment.order_id == order_id, BrStepEquipment.step_no == step_no)
            .order_by(BrStepEquipment.equipment_id)
            .limit(1)
        )

    async def get_step_end(self, order_id: int, step_no: int) -> datetime | None:
        """공정 작업 종료 일시."""
        return await self._session.scalar(
            select(BrStep.work_end).where(BrStep.order_id == order_id, BrStep.step_no == step_no)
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

    async def list_lots(self, order_id: int) -> list[Row]:
        """배치가 쓴 원료 로트."""
        stmt = (
            select(BrMaterialUsage.material_lot_no, BrMaterialUsage.material_id)
            .join(BatchRecord, BatchRecord.record_id == BrMaterialUsage.record_id)
            .where(BatchRecord.order_id == order_id)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def ipc_item_ids(self) -> dict[str, int]:
        rows = await self._session.execute(select(IpcItem.item_code, IpcItem.ipc_item_id))
        return {code: item_id for code, item_id in rows}

    async def insert(self, model: type, rows: Sequence[Row]) -> None:
        """같은 열을 가진 행들을 넣는다."""
        if rows:
            await self._session.execute(insert(model), list(rows))

    async def insert_order(self, values: Row) -> int:
        stmt = insert(ManufacturingOrder).values(values).returning(ManufacturingOrder.order_id)
        return await self._session.scalar(stmt)

    async def update_order(self, order_id: int, values: Row) -> None:
        await self._session.execute(
            update(ManufacturingOrder).where(ManufacturingOrder.order_id == order_id).values(values)
        )

    async def update_step(self, order_id: int, step_no: int, values: Row) -> None:
        """공정 기준 (하한·상한)."""
        await self._session.execute(
            update(MoStep)
            .where(MoStep.order_id == order_id, MoStep.step_no == step_no)
            .values(values)
        )

    async def insert_record(self, values: Row) -> int:
        stmt = insert(BatchRecord).values(values).returning(BatchRecord.record_id)
        return await self._session.scalar(stmt)

    async def insert_incident(self, values: Row) -> int:
        stmt = insert(IncidentReport).values(values).returning(IncidentReport.incident_id)
        return await self._session.scalar(stmt)

    async def insert_tableting_summary(
        self, order_id: int, step_no: int, *, weekend_run: bool, setup: Row
    ) -> None:
        """타정 속도 > 0인 타정 기록 → 타정 요약 (소수 넷째 자리까지). 셋업·정지 값은 `setup`."""
        log = BrTabletingLog

        def rounded(value: Any) -> Any:
            return func.round(cast(value, Numeric), 4)

        values = {
            "order_id": literal(order_id),
            "step_no": literal(step_no),
            "tbl_speed_mean": rounded(func.avg(log.tbl_speed)),
            "fom_mean": rounded(func.avg(log.fom)),
            "main_comp_force_mean": rounded(func.avg(log.main_comp)),
            "main_comp_force_sd": rounded(func.stddev_samp(log.main_comp)),
            "main_comp_force_median": rounded(
                func.percentile_cont(0.5).within_group(log.main_comp)
            ),
            "pre_comp_force_mean": rounded(func.avg(log.pre_comp)),
            "tbl_fill_mean": rounded(func.avg(log.tbl_fill)),
            "tbl_fill_sd": rounded(func.stddev_samp(log.tbl_fill)),
            "cyl_height_mean": rounded(func.avg(log.main_cyl_height)),
            "stiffness_mean": rounded(func.avg(log.stiffness)),
            "stiffness_max": func.max(log.stiffness),
            "stiffness_min": func.min(log.stiffness),
            "ejection_mean": rounded(func.avg(log.ejection)),
            "ejection_max": func.max(log.ejection),
            "ejection_min": func.min(log.ejection),
            "srel_production_mean": rounded(func.avg(log.srel)),
            "srel_production_max": func.max(log.srel),
            "weekend_run": literal(weekend_run),
            **{
                name: literal(value, BrTabletingSummary.__table__.c[name].type)
                for name, value in setup.items()
            },
        }
        summary = select(*values.values()).where(
            log.order_id == order_id, log.step_no == step_no, log.tbl_speed > 0
        )
        await self._session.execute(insert(BrTabletingSummary).from_select(list(values), summary))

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

    async def delete_orders(
        self, order_ids: Sequence[int], *, keep: Sequence[Table] = ()
    ) -> dict[str, int]:
        """제조지시와 거기 딸린 모든 행(배치 기록·알림·보고서)을 자식 표부터 지운다.
        `keep`의 표는 남긴다 (예: 제조지시·공정 기준을 남겨 예정 배치로 되돌린다).

        딸린 표는 FK로 찾으므로 표가 늘어도 고치지 않는다. 표 이름 → 지운 행 수 (0건은 뺀다).
        """
        deleted: dict[str, int] = {}
        for table in reversed(Base.metadata.sorted_tables):
            if table in keep:
                continue
            rows = _belongs_to(table, order_ids)
            if rows is None:
                continue
            result = await self._session.execute(delete(table).where(rows))
            if result.rowcount:
                deleted[table.name] = result.rowcount
        return deleted
