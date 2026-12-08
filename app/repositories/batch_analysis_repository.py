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
    BrStepEquipment,
    BrStepLoss,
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
from app.models.batch_record import CHIPPED_LOSS, STEP_TOTAL

type Row = dict[str, Any]

ir = IncidentReport.__table__
mo = ManufacturingOrder.__table__
ms = MoStep.__table__
bs = BrStep.__table__
bse = BrStepEquipment.__table__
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
bsl = BrStepLoss.__table__

chipped_pct = (
    select(func.sum(bsl.c.loss_qty) * 100 / func.nullif(bs.c.yield_basis_qty, 0))
    .where(
        bsl.c.order_id == bs.c.order_id,
        bsl.c.step_no == bs.c.step_no,
        bsl.c.loss_type == CHIPPED_LOSS,
        bsl.c.scope_type == STEP_TOTAL,
    )
    .scalar_subquery()
    .label("chipped_pct")
)
"""깨짐 수량 / 투입(수율 기준 수량) × 100. 깨짐 기록이 없으면 NULL."""


class BatchAnalysisRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_focus_batch(self, incident_id: int) -> Row | None:
        """발생보고서의 배치·공정·제품·설비 (배치 카드 값)와 관할 부서."""
        stmt = (
            select(
                ir.c.incident_id,
                ir.c.incident_no,
                ir.c.incident_type,
                ir.c.department,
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
                chipped_pct,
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

    async def find_batch_steps(self, batch_nos: Sequence[str]) -> list[Row]:
        """배치 번호로 배치·제품과 그 배치의 공정 단계. 배치 × 공정 단계마다 한 행.

        제조지시 공정(mo_step)이 없는 배치는 공정 열이 NULL인 행 하나.
        `has_step_record`: 그 공정의 기록(br_step)이 있는지 — 없으면 분석 표에 들어갈 수 없다.
        """
        if not batch_nos:
            return []
        stmt = (
            select(
                mo.c.order_id,
                mo.c.batch_no,
                mo.c.batch_size,
                mo.c.batch_size_unit,
                prod.c.product_id,
                prod.c.product_code,
                prod.c.product_name,
                ms.c.step_no,
                ms.c.process_id,
                proc.c.process_name,
                ms.c.yield_lower_limit,
                bs.c.yield_pct,
                bs.c.work_start,
                bs.c.work_end,
                bs.c.order_id.is_not(None).label("has_step_record"),
            )
            .select_from(mo)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .join(prod, prod.c.product_id == pstd.c.product_id)
            .outerjoin(ms, ms.c.order_id == mo.c.order_id)
            .outerjoin(proc, proc.c.process_id == ms.c.process_id)
            .outerjoin(bs, and_(bs.c.step_no == ms.c.step_no, bs.c.order_id == ms.c.order_id))
            .where(mo.c.batch_no.in_(batch_nos))
            .order_by(mo.c.order_id, ms.c.step_no)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def get_latest_batch_no(self) -> str | None:
        """수율이 기록된(끝난) 가장 최근 배치 번호. 물어보기에서 대상 배치가 없을 때 범위 기준."""
        stmt = (
            select(mo.c.batch_no)
            .select_from(bs)
            .join(mo, mo.c.order_id == bs.c.order_id)
            .outerjoin(br, br.c.order_id == mo.c.order_id)
            .where(bs.c.yield_pct.is_not(None))
            .order_by(
                func.coalesce(bs.c.work_end, cast(br.c.mfg_date, bs.c.work_end.type))
                .desc()
                .nulls_last(),
                mo.c.order_id.desc(),
            )
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def list_active_ingredient_lots(self, order_ids: Sequence[int]) -> list[Row]:
        """배치별 주성분 로트 번호 (order_id, material_lot_no)."""
        if not order_ids:
            return []
        stmt = (
            select(br.c.order_id, mu.c.material_lot_no)
            .select_from(mu)
            .join(br, br.c.record_id == mu.c.record_id)
            .join(mat, mat.c.material_id == mu.c.material_id)
            .where(br.c.order_id.in_(order_ids), mat.c.is_active_ingredient.is_(True))
            .order_by(br.c.order_id, mu.c.material_lot_no)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def list_step_equipment(self, *, order_ids: Sequence[int], process_id: int) -> list[Row]:
        """배치별 해당 공정에서 쓴 설비 이름 (order_id, equipment_name)."""
        if not order_ids:
            return []
        stmt = (
            select(bse.c.order_id, eq.c.equipment_name)
            .select_from(bse)
            .join(eq, eq.c.equipment_id == bse.c.equipment_id)
            .join(ms, and_(ms.c.step_no == bse.c.step_no, ms.c.order_id == bse.c.order_id))
            .where(bse.c.order_id.in_(order_ids), ms.c.process_id == process_id)
            .order_by(bse.c.order_id, eq.c.equipment_name)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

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

    async def list_next_batches(self, focus: Row, *, limit: int) -> list[Row]:
        """일탈 배치(`get_focus_batch` 행) 다음에 같은 제품·공정에서 만든 배치를 만든 순으로
        `limit`개. 수율이 기록된(끝난) 공정만. CAPA 유효성 평가의 조치 후 배치.
        만든 시각 = 공정 종료 시각, 없으면 제조일 (최근 배치 조회와 같은 기준)."""
        made_at = func.coalesce(bs.c.work_end, cast(br.c.mfg_date, bs.c.work_end.type))
        focus_br = br.alias("focus_br")
        focus_at = (
            focus["work_end"]
            if focus.get("work_end") is not None
            else select(cast(focus_br.c.mfg_date, bs.c.work_end.type))
            .where(focus_br.c.order_id == focus["order_id"])
            .scalar_subquery()
        )
        stmt = (
            select(
                mo.c.order_id,
                mo.c.batch_no,
                bs.c.step_no,
                bs.c.yield_pct,
                ms.c.yield_lower_limit,
                bs.c.work_end,
                chipped_pct,
            )
            .select_from(bs)
            .join(ms, and_(ms.c.step_no == bs.c.step_no, ms.c.order_id == bs.c.order_id))
            .join(mo, mo.c.order_id == bs.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .outerjoin(br, br.c.order_id == mo.c.order_id)
            .where(
                pstd.c.product_id == focus["product_id"],
                ms.c.process_id == focus["process_id"],
                mo.c.order_id != focus["order_id"],
                bs.c.yield_pct.is_not(None),
                made_at > focus_at,
            )
            .order_by(made_at, mo.c.order_id)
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
        """배치 × (공정 기록 + 타정 요약) 한 행. 타정 요약이 없으면 그 열은 NULL.

        숫자 열은 FeatureTable로, 텍스트·시각 열(work_*, *_reason, *_source)은 BatchFacts로 간다.
        """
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
                bs.c.work_start,
                bs.c.work_end,
                bs.c.yield_out_reason,
                bs.c.startup_waste_source,
                ts.c.stop_reason,
            )
            .select_from(bs)
            .join(ms, and_(ms.c.step_no == bs.c.step_no, ms.c.order_id == bs.c.order_id))
            .join(mo, mo.c.order_id == bs.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .outerjoin(br, br.c.order_id == mo.c.order_id)
            .outerjoin(ts, and_(ts.c.step_no == bs.c.step_no, ts.c.order_id == bs.c.order_id))
            .where(ms.c.process_id == process_id)
        )
