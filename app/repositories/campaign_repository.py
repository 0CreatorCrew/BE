"""캠페인별 배치 수율 조회 (수율 대시보드 상단 그래프, 읽기 전용)."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    BrStep,
    Campaign,
    IncidentReport,
    ManufacturingOrder,
    MoStep,
    Process,
    Product,
    ProductStandard,
)

type Row = dict[str, Any]

camp = Campaign.__table__
mo = ManufacturingOrder.__table__
ms = MoStep.__table__
bs = BrStep.__table__
proc = Process.__table__
pstd = ProductStandard.__table__
ir = IncidentReport.__table__


class CampaignRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_product(self, product_code: str) -> Product | None:
        return await self._session.scalar(
            select(Product).where(Product.product_code == product_code)
        )

    async def list_batches(
        self,
        *,
        product_id: int,
        campaign_statuses: Sequence[str],
        process_name: str,
        closed_status: str,
    ) -> list[Row]:
        """이 제품의 배치 중 캠페인 상태가 `campaign_statuses`에 있는 것 전부. 캠페인 → 시작순.

        공정 기준·기록이 없는 배치도 나온다 (그 열은 NULL). 공정 단계와 사건은 배치마다 한 행만
        골라(LATERAL … LIMIT 1) 배치가 중복되지 않는다. 사건은 `closed_status`가 아닌 것이 먼저다.
        """
        step = (
            select(
                ms.c.step_no,
                proc.c.process_name,
                ms.c.yield_lower_limit,
                ms.c.yield_upper_limit,
                bs.c.yield_pct,
                bs.c.work_start,
                bs.c.work_end,
            )
            .select_from(ms)
            .join(proc, proc.c.process_id == ms.c.process_id)
            .outerjoin(bs, and_(bs.c.step_no == ms.c.step_no, bs.c.order_id == ms.c.order_id))
            .where(ms.c.order_id == mo.c.order_id, proc.c.process_name == process_name)
            .order_by(ms.c.step_no.desc())
            .limit(1)
            .correlate(mo)
            .lateral("step")
        )
        incident = (
            select(ir.c.incident_id, ir.c.status.label("incident_status"))
            .where(ir.c.order_id == mo.c.order_id, ir.c.step_no == step.c.step_no)
            .order_by(ir.c.status == closed_status, ir.c.incident_id.desc())
            .limit(1)
            .correlate(mo, step)
            .lateral("incident")
        )
        stmt = (
            select(
                camp.c.campaign_id,
                camp.c.campaign_no,
                camp.c.status.label("campaign_status"),
                mo.c.order_id,
                mo.c.batch_no,
                step.c.process_name,
                step.c.yield_lower_limit,
                step.c.yield_upper_limit,
                step.c.yield_pct,
                step.c.work_start,
                step.c.work_end,
                incident.c.incident_id,
                incident.c.incident_status,
            )
            .select_from(mo)
            .join(camp, camp.c.campaign_id == mo.c.campaign_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .outerjoin(step, true())
            .outerjoin(incident, true())
            .where(pstd.c.product_id == product_id, camp.c.status.in_(campaign_statuses))
            .order_by(camp.c.campaign_id, step.c.work_start.asc().nulls_last(), mo.c.order_id)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]
