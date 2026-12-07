"""CAPA 계획·조치·후속 평가 배치·유효성 평가 조회와 저장.

CAPA는 RCA를 거쳐 사건에 붙는다 (capa_plan.rca_id → rca_report.incident_id).
"""

from typing import Any

from sqlalchemy import and_, case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (
    BrStep,
    CapaAction,
    CapaEffectivenessReview,
    CapaEvalBatch,
    CapaPlan,
    ManufacturingOrder,
    MoStep,
    People,
    ProductStandard,
    RcaReport,
)

type Row = dict[str, Any]

ACTION_ORDER = case((CapaAction.action_type == "시정조치", 0), else_=1)
"""원인 번호 → 시정조치 → 예방조치 순."""


class CapaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── 계획 ─────────────────────────────────────────────────────────────────

    async def get_plan(self, incident_id: int) -> CapaPlan | None:
        stmt = (
            select(CapaPlan)
            .join(RcaReport, RcaReport.rca_id == CapaPlan.rca_id)
            .where(RcaReport.incident_id == incident_id)
        )
        return await self._session.scalar(stmt)

    async def update_plan(self, capa_id: int, values: dict[str, Any]) -> None:
        await self._session.execute(
            update(CapaPlan)
            .where(CapaPlan.capa_id == capa_id)
            .values(**values, updated_at=func.localtimestamp())
        )

    # ── 조치 ─────────────────────────────────────────────────────────────────

    async def list_actions(self, rca_id: int) -> list[Row]:
        """조치 + 담당자 이름."""
        stmt = (
            select(CapaAction, People.person_name.label("assignee_name"))
            .outerjoin(People, People.person_id == CapaAction.assignee_id)
            .where(CapaAction.rca_id == rca_id)
            .order_by(CapaAction.cause_no, ACTION_ORDER)
        )
        return [
            {"action": action, "assignee_name": name}
            for action, name in (await self._session.execute(stmt)).all()
        ]

    async def update_action(
        self, rca_id: int, action_type: str, cause_no: int, values: dict[str, Any]
    ) -> None:
        await self._session.execute(
            update(CapaAction)
            .where(
                CapaAction.rca_id == rca_id,
                CapaAction.action_type == action_type,
                CapaAction.cause_no == cause_no,
            )
            .values(**values)
        )

    async def list_eval_batches(self, rca_id: int) -> list[Row]:
        """조치별 후속 평가 배치와 그 공정의 수율·하한."""
        eb = CapaEvalBatch.__table__
        mo = ManufacturingOrder.__table__
        ms = MoStep.__table__
        bs = BrStep.__table__
        stmt = (
            select(
                eb.c.action_type,
                eb.c.cause_no,
                eb.c.order_id,
                eb.c.step_no,
                mo.c.batch_no,
                bs.c.yield_pct,
                bs.c.work_end,
                ms.c.yield_lower_limit,
                ms.c.yield_upper_limit,
            )
            .select_from(eb)
            .join(mo, mo.c.order_id == eb.c.order_id)
            .join(ms, and_(ms.c.order_id == eb.c.order_id, ms.c.step_no == eb.c.step_no))
            .join(bs, and_(bs.c.order_id == eb.c.order_id, bs.c.step_no == eb.c.step_no))
            .where(eb.c.rca_id == rca_id)
            .order_by(bs.c.work_end.asc().nulls_last(), mo.c.batch_no)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    # ── 유효성 평가 차트 ─────────────────────────────────────────────────────

    async def batch_points(self, order_ids: list[int], step_no: int) -> list[Row]:
        """배치들의 같은 공정 수율·하한·작업 시각 (조치 전후 차트)."""
        if not order_ids:
            return []
        mo = ManufacturingOrder.__table__
        ms = MoStep.__table__
        bs = BrStep.__table__
        stmt = (
            select(
                mo.c.order_id,
                mo.c.batch_no,
                bs.c.yield_pct,
                bs.c.work_start,
                bs.c.work_end,
                bs.c.startup_waste_count,
                bs.c.reject_count,
                ms.c.yield_lower_limit,
            )
            .select_from(mo)
            .join(ms, and_(ms.c.order_id == mo.c.order_id, ms.c.step_no == step_no))
            .join(bs, and_(bs.c.order_id == mo.c.order_id, bs.c.step_no == step_no))
            .where(mo.c.order_id.in_(order_ids))
            .order_by(bs.c.work_start.asc().nulls_last(), mo.c.batch_no)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def previous_order_ids(self, order_id: int, step_no: int, *, limit: int) -> list[int]:
        """같은 제품·공정에서 이 배치보다 먼저 시작한 배치 (가까운 순)."""
        mo = ManufacturingOrder.__table__
        ms = MoStep.__table__
        bs = BrStep.__table__
        pstd = ProductStandard.__table__
        focus = (
            select(bs.c.work_start, pstd.c.product_id, ms.c.process_id)
            .select_from(bs)
            .join(ms, and_(ms.c.order_id == bs.c.order_id, ms.c.step_no == bs.c.step_no))
            .join(mo, mo.c.order_id == bs.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .where(bs.c.order_id == order_id, bs.c.step_no == step_no)
            .subquery("focus")
        )
        stmt = (
            select(bs.c.order_id)
            .select_from(bs)
            .join(ms, and_(ms.c.order_id == bs.c.order_id, ms.c.step_no == bs.c.step_no))
            .join(mo, mo.c.order_id == bs.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .join(
                focus,
                and_(
                    focus.c.product_id == pstd.c.product_id,
                    focus.c.process_id == ms.c.process_id,
                    bs.c.work_start < focus.c.work_start,
                ),
            )
            .where(bs.c.order_id != order_id, bs.c.yield_pct.is_not(None))
            .order_by(bs.c.work_start.desc())
            .limit(limit)
        )
        return list(await self._session.scalars(stmt))

    # ── 유효성 평가 ──────────────────────────────────────────────────────────

    async def get_review(self, capa_id: int) -> Row | None:
        r = CapaEffectivenessReview
        reviewer = aliased(People)
        stmt = (
            select(r, reviewer.person_name.label("reviewer_name"))
            .outerjoin(reviewer, reviewer.person_id == r.reviewer_id)
            .where(r.capa_id == capa_id)
            # upsert(Core)는 세션에 올라온 객체를 갱신하지 않는다 → 항상 DB 값으로 다시 채운다
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).first()
        return {"review": row[0], "reviewer_name": row[1]} if row is not None else None

    async def upsert_review(self, capa_id: int, values: dict[str, Any]) -> None:
        """유효성 평가 칸 저장. 행이 없으면 만든다."""
        stmt = pg_insert(CapaEffectivenessReview).values(capa_id=capa_id, **values)
        stmt = stmt.on_conflict_do_update(
            constraint="capa_effectiveness_review_pkey",
            set_={**values, "updated_at": func.localtimestamp()},
        )
        await self._session.execute(stmt)
