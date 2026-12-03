"""배치 비교 분석용 조회 (읽기 전용). RCA·CAPA 분석 컨텍스트의 원천 데이터.

조인·집계는 SQL에서 하고, 행 → FeatureTable 피벗은 서비스(`InvestigationContextService`)가 한다.
반환은 열 이름 그대로의 dict 행이다 (ORM 객체 아님 — 여러 테이블을 가로지르는 분석 행이라서).
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Integer, Select, and_, cast, extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.batch_variables import TABLETING_COLUMNS
from app.models import (
    BatchRecord,
    BrIpcResult,
    BrMaterialUsage,
    BrStep,
    BrTabletingSummary,
    Equipment,
    IncidentReport,
    IpcItem,
    ManufacturingOrder,
    Material,
    MaterialLotTestResult,
    MaterialTestItem,
    MoStep,
    Process,
    Product,
    ProductStandard,
)

type Row = dict[str, Any]

ir = IncidentReport.__table__
mo = ManufacturingOrder.__table__
ms = MoStep.__table__
bs = BrStep.__table__
ts = BrTabletingSummary.__table__
br = BatchRecord.__table__
mu = BrMaterialUsage.__table__
mat = Material.__table__
mlt = MaterialLotTestResult.__table__
mti = MaterialTestItem.__table__
ipr = BrIpcResult.__table__
ipi = IpcItem.__table__
proc = Process.__table__
pstd = ProductStandard.__table__
prod = Product.__table__
eq = Equipment.__table__


class BatchAnalysisRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_focus_batch(self, incident_id: int) -> Row | None:
        """발생보고서의 배치·공정·제품·설비 (배치 카드 값)."""
        stmt = (
            select(
                ir.c.incident_id,
                ir.c.incident_no,
                ir.c.incident_type,
                ir.c.order_id,
                ir.c.step_no,
                ir.c.yield_lower_limit,
                mo.c.batch_no,
                mo.c.batch_size,
                mo.c.batch_size_unit,
                prod.c.product_id,
                prod.c.product_code,
                prod.c.product_name,
                proc.c.process_id,
                proc.c.process_name,
                eq.c.equipment_name,
                bs.c.work_start,
                bs.c.work_end,
                bs.c.yield_pct,
            )
            .select_from(ir)
            .join(bs, and_(bs.c.step_no == ir.c.step_no, bs.c.order_id == ir.c.order_id))
            .join(ms, and_(ms.c.step_no == ir.c.step_no, ms.c.order_id == ir.c.order_id))
            .join(proc, proc.c.process_id == ms.c.process_id)
            .join(mo, mo.c.order_id == ir.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .join(prod, prod.c.product_id == pstd.c.product_id)
            .outerjoin(eq, eq.c.equipment_id == ir.c.equipment_id)
            .where(ir.c.incident_id == incident_id)
        )
        row = (await self._session.execute(stmt)).mappings().first()
        return dict(row) if row is not None else None

    async def list_active_ingredient_lots(self, order_id: int) -> list[str]:
        stmt = (
            select(mu.c.material_lot_no)
            .select_from(mu)
            .join(br, br.c.record_id == mu.c.record_id)
            .join(mat, mat.c.material_id == mu.c.material_id)
            .where(br.c.order_id == order_id, mat.c.is_active_ingredient.is_(True))
            .order_by(mu.c.material_lot_no)
        )
        return list(await self._session.scalars(stmt))

    async def list_recent_batch_rows(
        self, *, product_id: int, process_id: int, limit: int
    ) -> list[Row]:
        """같은 제품·공정에서 수율이 기록된(끝난) 배치를 최근 순으로 `limit`개."""
        stmt = (
            self._batch_rows_stmt(process_id)
            .where(pstd.c.product_id == product_id, bs.c.yield_pct.is_not(None))
            .order_by(
                func.coalesce(bs.c.work_end, cast(br.c.mfg_date, bs.c.work_end.type))
                .desc()
                .nulls_last(),
                mo.c.order_id.desc(),
            )
            .limit(limit)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def get_batch_rows(self, *, order_ids: Sequence[int], process_id: int) -> list[Row]:
        """지정한 배치의 같은 공정 행. focus 배치, CAPA 조치 후 배치 등 (수율 미기록이어도 포함)."""
        if not order_ids:
            return []
        stmt = self._batch_rows_stmt(process_id).where(mo.c.order_id.in_(order_ids))
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def list_material_test_values(self, order_ids: Sequence[int]) -> list[Row]:
        """배치별 주성분 로트 시험값 (항목별 평균. 로트가 여럿이거나 재시험이면 평균)."""
        if not order_ids:
            return []
        stmt = (
            select(
                br.c.order_id,
                mti.c.item_code,
                mti.c.item_name,
                mti.c.unit,
                func.avg(mlt.c.measured_value).label("value"),
            )
            .select_from(mu)
            .join(br, br.c.record_id == mu.c.record_id)
            .join(mat, mat.c.material_id == mu.c.material_id)
            .join(
                mlt,
                and_(
                    mlt.c.material_lot_no == mu.c.material_lot_no,
                    mlt.c.material_id == mu.c.material_id,
                ),
            )
            .join(mti, mti.c.mt_item_id == mlt.c.mt_item_id)
            .where(br.c.order_id.in_(order_ids), mat.c.is_active_ingredient.is_(True))
            .group_by(br.c.order_id, mti.c.item_code, mti.c.item_name, mti.c.unit)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def list_ipc_values(self, *, order_ids: Sequence[int], process_id: int) -> list[Row]:
        """배치별 해당 공정 IPC 측정값 (항목별 평균)."""
        if not order_ids:
            return []
        stmt = (
            select(
                ipr.c.order_id,
                ipi.c.item_code,
                ipi.c.item_name,
                ipi.c.unit,
                func.avg(ipr.c.measured_value).label("value"),
            )
            .select_from(ipr)
            .join(ipi, ipi.c.ipc_item_id == ipr.c.ipc_item_id)
            .join(ms, and_(ms.c.step_no == ipr.c.step_no, ms.c.order_id == ipr.c.order_id))
            .where(
                ipr.c.order_id.in_(order_ids),
                ms.c.process_id == process_id,
                ipr.c.measured_value.is_not(None),
            )
            .group_by(ipr.c.order_id, ipi.c.item_code, ipi.c.item_name, ipi.c.unit)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    @staticmethod
    def _batch_rows_stmt(process_id: int) -> Select:
        """배치 × (공정 기록 + 타정 요약) 한 행. 타정 요약이 없으면 그 열은 NULL."""
        start_hour = extract("hour", bs.c.work_start) + extract("minute", bs.c.work_start) / 60.0
        tableting_cols = [
            cast(ts.c[name], Integer).label(name) if name == "weekend_run" else ts.c[name]
            for name in TABLETING_COLUMNS
        ]
        return (
            select(
                mo.c.order_id,
                mo.c.batch_no,
                bs.c.step_no,
                bs.c.yield_pct,
                bs.c.startup_waste_count,
                start_hour.label("work_start_hour"),
                *tableting_cols,
            )
            .select_from(bs)
            .join(ms, and_(ms.c.step_no == bs.c.step_no, ms.c.order_id == bs.c.order_id))
            .join(mo, mo.c.order_id == bs.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .outerjoin(br, br.c.order_id == mo.c.order_id)
            .outerjoin(ts, and_(ts.c.step_no == bs.c.step_no, ts.c.order_id == bs.c.order_id))
            .where(ms.c.process_id == process_id)
        )
