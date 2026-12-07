"""배치 카드 조회 (수율 대시보드, 읽기 전용)."""

from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (
    BatchRecord,
    BrMaterialUsage,
    BrStep,
    IncidentReport,
    ManufacturingOrder,
    Material,
    MoStep,
    Process,
    Product,
    ProductStandard,
)

type Row = dict[str, Any]

mo = ManufacturingOrder.__table__
ms = MoStep.__table__
bs = BrStep.__table__
br = BatchRecord.__table__
mu = BrMaterialUsage.__table__
mat = Material.__table__
proc = Process.__table__
pstd = ProductStandard.__table__
prod = Product.__table__
ir = IncidentReport.__table__


class BatchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_batch(self, batch_no: str) -> Row | None:
        stmt = (
            select(
                mo.c.order_id,
                mo.c.batch_no,
                prod.c.product_id,
                prod.c.product_code,
                prod.c.product_name,
            )
            .select_from(mo)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .join(prod, prod.c.product_id == pstd.c.product_id)
            .where(mo.c.batch_no == batch_no)
        )
        row = (await self._session.execute(stmt)).mappings().first()
        return dict(row) if row is not None else None

    async def list_steps(self, order_id: int) -> list[Row]:
        """제조지시의 공정과 그 기록 (공정 순서). 기록이 없는 공정은 기록 열이 NULL."""
        stmt = (
            select(
                ms.c.step_no,
                ms.c.process_id,
                proc.c.process_name,
                ms.c.yield_lower_limit,
                ms.c.yield_upper_limit,
                bs.c.yield_pct,
                bs.c.work_start,
                bs.c.work_end,
                bs.c.actual_output,
                bs.c.yield_basis_qty,
                bs.c.yield_basis_unit,
            )
            .select_from(ms)
            .join(proc, proc.c.process_id == ms.c.process_id)
            .outerjoin(bs, and_(bs.c.step_no == ms.c.step_no, bs.c.order_id == ms.c.order_id))
            .where(ms.c.order_id == order_id)
            .order_by(ms.c.step_no)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def list_incidents(self, order_id: int, *, closed_status: str) -> list[Row]:
        """이 배치의 사건. `closed_status`가 아닌 것 먼저, 그다음 최신순."""
        stmt = (
            select(
                ir.c.incident_id,
                ir.c.incident_no,
                ir.c.incident_type,
                ir.c.status,
                ir.c.step_no,
            )
            .where(ir.c.order_id == order_id)
            .order_by(ir.c.status == closed_status, ir.c.incident_id.desc())
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def list_same_lot_orders(self, order_id: int, *, product_id: int) -> list[int]:
        """같은 주성분 로트(원료 + 로트 번호)를 하나라도 쓴 같은 제품의 다른 배치."""
        mine_record, mine = aliased(br, name="mine_record"), aliased(mu, name="mine")
        stmt = (
            select(br.c.order_id)
            .distinct()
            .select_from(mine_record)
            .join(mine, mine.c.record_id == mine_record.c.record_id)
            .join(mat, mat.c.material_id == mine.c.material_id)
            .join(
                mu,
                and_(
                    mu.c.material_lot_no == mine.c.material_lot_no,
                    mu.c.material_id == mine.c.material_id,
                ),
            )
            .join(br, br.c.record_id == mu.c.record_id)
            .join(mo, mo.c.order_id == br.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .where(
                mine_record.c.order_id == order_id,
                mat.c.is_active_ingredient.is_(True),
                br.c.order_id != order_id,
                pstd.c.product_id == product_id,
            )
            .order_by(br.c.order_id)
        )
        return list(await self._session.scalars(stmt))
