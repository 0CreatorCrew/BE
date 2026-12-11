"""보고서 관리 목록·집계 조회 (사건 = 발생보고서 1건 + 붙은 RCA·CAPA·완료보고서).

목록 한 행은 여러 테이블을 가로지르므로 ORM 객체 대신 열 이름 dict 행을 돌려준다.
조인·필터·정렬은 SQL에서 한다.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import ColumnElement, Select, and_, case, delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (
    BrStep,
    CapaAction,
    CapaEffectivenessReview,
    CapaEvalBatch,
    CapaPlan,
    CompletionReport,
    Equipment,
    IncidentLoss,
    IncidentReport,
    ManufacturingOrder,
    MoStep,
    People,
    Process,
    Product,
    ProductStandard,
    RcaAgentRun,
    RcaDataSource,
    RcaReport,
    RcaRootCause,
)
from app.schemas.incident import IncidentSortKey

type Row = dict[str, Any]

ir = IncidentReport.__table__
mo = ManufacturingOrder.__table__
ms = MoStep.__table__
proc = Process.__table__
pstd = ProductStandard.__table__
prod = Product.__table__
rr = RcaReport.__table__
run = RcaAgentRun.__table__
cp = CapaPlan.__table__
ca = CapaAction.__table__
cr = CompletionReport.__table__
bs = BrStep.__table__
eq = Equipment.__table__
eng = aliased(People.__table__, name="engineer")
qa = aliased(People.__table__, name="qa")
assignee = aliased(People.__table__, name="assignee")


def _sort_column(
    sort: IncidentSortKey, *, status_order: Sequence[str], engineer_statuses: Sequence[str]
) -> ColumnElement[Any]:
    """정렬 열. 상태는 진행 순서, 담당자는 지금 단계를 맡은 사람 이름으로 정렬한다."""
    match sort:
        case "incident_type":
            return ir.c.incident_type
        case "product":
            return prod.c.product_code
        case "batch":
            return mo.c.batch_no
        case "status":
            return case({s: i for i, s in enumerate(status_order)}, value=ir.c.status, else_=-1)
        case "assignee":
            return case(
                (ir.c.status.in_(engineer_statuses), eng.c.person_name), else_=qa.c.person_name
            )
        case "updated_at":
            return ir.c.updated_at


def _assigned_to(person_id: int) -> ColumnElement[bool]:
    return or_(ir.c.engineer_id == person_id, ir.c.qa_id == person_id)


def _latest_run_status():
    """최신 RCA 실행 상태 (없으면 null). 실행이 여러 번이어도 행이 늘지 않게 JOIN하지 않는다."""
    return (
        select(run.c.status)
        .where(run.c.incident_id == ir.c.incident_id)
        .order_by(run.c.run_no.desc())
        .limit(1)
        .correlate(ir)
        .scalar_subquery()
        .label("rca_run_status")
    )


class IncidentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _rows(self) -> Select[Any]:
        return (
            select(
                ir.c.incident_id,
                ir.c.incident_no,
                ir.c.incident_type,
                ir.c.status,
                ir.c.updated_at,
                ir.c.order_id,
                ir.c.step_no,
                ir.c.engineer_id,
                ir.c.qa_id,
                eng.c.person_name.label("engineer_name"),
                qa.c.person_name.label("qa_name"),
                mo.c.batch_no,
                prod.c.product_code,
                prod.c.product_name,
                proc.c.process_name,
                rr.c.rca_id,
                rr.c.rca_no,
                _latest_run_status(),
                cp.c.capa_id,
                cp.c.capa_no,
                cr.c.completion_no,
            )
            .select_from(ir)
            .join(mo, mo.c.order_id == ir.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .join(prod, prod.c.product_id == pstd.c.product_id)
            .join(ms, and_(ms.c.step_no == ir.c.step_no, ms.c.order_id == ir.c.order_id))
            .join(proc, proc.c.process_id == ms.c.process_id)
            .outerjoin(rr, rr.c.incident_id == ir.c.incident_id)
            .outerjoin(cp, cp.c.rca_id == rr.c.rca_id)
            .outerjoin(cr, cr.c.incident_id == ir.c.incident_id)
            .outerjoin(eng, eng.c.person_id == ir.c.engineer_id)
            .outerjoin(qa, qa.c.person_id == ir.c.qa_id)
        )

    async def list_incidents(
        self,
        *,
        person_id: int,
        statuses: Sequence[str] = (),
        incident_types: Sequence[str] = (),
        product_codes: Sequence[str] = (),
        q: str | None = None,
        sort: IncidentSortKey = "updated_at",
        descending: bool = True,
        status_order: Sequence[str] = (),
        engineer_statuses: Sequence[str] = (),
        limit: int,
        offset: int,
    ) -> tuple[list[Row], int]:
        """이 사람이 담당(공정 엔지니어 또는 품질 담당자)인 사건. (행, 전체 건수).

        `status_order`(진행 순서)·`engineer_statuses`(공정 엔지니어 단계)는
        상태·담당자 정렬에만 쓴다.
        """
        stmt = self._rows().where(_assigned_to(person_id))
        if statuses:
            stmt = stmt.where(ir.c.status.in_(statuses))
        if incident_types:
            stmt = stmt.where(ir.c.incident_type.in_(incident_types))
        if product_codes:
            stmt = stmt.where(prod.c.product_code.in_(product_codes))
        if q:
            pattern = f"%{_escape_like(q.strip())}%"
            stmt = stmt.where(
                or_(
                    *(
                        col.ilike(pattern, escape="\\")
                        for col in (
                            ir.c.incident_no,
                            rr.c.rca_no,
                            cp.c.capa_no,
                            cr.c.completion_no,
                            mo.c.batch_no,
                        )
                    )
                )
            )
        total = await self._session.scalar(select(func.count()).select_from(stmt.subquery()))
        key = _sort_column(sort, status_order=status_order, engineer_statuses=engineer_statuses)
        stmt = stmt.order_by(
            key.desc().nulls_last() if descending else key.asc().nulls_last(),
            ir.c.incident_id.desc(),
        )
        rows = (await self._session.execute(stmt.limit(limit).offset(offset))).mappings()
        return [dict(r) for r in rows], int(total or 0)

    async def list_assigned(self, person_id: int) -> list[Row]:
        """이 사람이 담당인 사건의 목록 행 전부 (사건 ID 순). 목록이 바뀌었는지 비교할 때 쓴다."""
        stmt = self._rows().where(_assigned_to(person_id)).order_by(ir.c.incident_id)
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def count_by_status(
        self, person_id: int, *, column: Literal["engineer", "qa"]
    ) -> dict[str, int]:
        """이 사람이 그 역할로 담당한 사건의 상태별 건수 (보고서 관리 카드)."""
        owner = ir.c.engineer_id if column == "engineer" else ir.c.qa_id
        stmt = select(ir.c.status, func.count()).where(owner == person_id).group_by(ir.c.status)
        return {status: n for status, n in (await self._session.execute(stmt)).all()}

    async def get_row(self, incident_id: int) -> Row | None:
        """목록 한 행과 같은 모양 (대시보드 단계, 보고서 상세 머리)."""
        stmt = self._rows().where(ir.c.incident_id == incident_id)
        row = (await self._session.execute(stmt)).mappings().first()
        return dict(row) if row is not None else None

    async def list_cases(self, statuses: Sequence[str] = (), *, limit: int) -> list[Row]:
        """사건 발생 일시 최신순 `limit`건 (`statuses`가 없으면 상태 무관): 목록 행 + 발생 일시·
        공정 수율·하한·승인 일시 + `root_causes` + `actions`(CAPA 조치·담당자·기한·수행 기록)
        + `review`(유효성 평가, 없으면 None) + `eval_batches`(조치 후 평가 배치)
        + `factors`(분석 변수가 있는 RCA 조사 데이터, 화면의 영향을 준 인자 순).
        RCA가 없는 사건은 목록이 비어 있다. 조회는 사건 수와 관계없이 6번."""
        stmt = (
            self._rows()
            .add_columns(
                ir.c.occurred_from,
                ir.c.yield_lower_limit,
                bs.c.yield_pct,
                cp.c.approved_date.label("capa_approved_date"),
                cp.c.report_approved_at.label("capa_report_approved_at"),
                cr.c.qa_approved_at.label("completion_approved_at"),
            )
            .outerjoin(bs, and_(bs.c.step_no == ir.c.step_no, bs.c.order_id == ir.c.order_id))
            .order_by(ir.c.occurred_from.desc(), ir.c.incident_id.desc())
            .limit(limit)
        )
        if statuses:
            stmt = stmt.where(ir.c.status.in_(statuses))
        cases = [
            {
                **r,
                "root_causes": [],
                "actions": [],
                "review": None,
                "eval_batches": [],
                "factors": [],
            }
            for r in (await self._session.execute(stmt)).mappings()
        ]
        by_rca: dict[int, Row] = {c["rca_id"]: c for c in cases if c["rca_id"] is not None}
        if not by_rca:
            return cases
        rc = RcaRootCause.__table__
        causes = await self._session.execute(
            select(rc.c.rca_id, rc.c.cause_no, rc.c.category_6m, rc.c.cause_desc)
            .where(rc.c.rca_id.in_(by_rca))
            .order_by(rc.c.cause_no)
        )
        actions = await self._session.execute(
            select(
                ca.c.rca_id,
                ca.c.action_type,
                ca.c.cause_no,
                ca.c.action_desc,
                ca.c.scope,
                ca.c.status,
                ca.c.actual_done_date,
                ca.c.execution_evidence,
                ca.c.effectiveness,
                ca.c.judgment_basis,
                ca.c.due_date,
                assignee.c.person_name.label("assignee_name"),
            )
            .outerjoin(assignee, assignee.c.person_id == ca.c.assignee_id)
            .where(ca.c.rca_id.in_(by_rca))
            .order_by(ca.c.cause_no, case((ca.c.action_type == "시정조치", 0), else_=1))
        )
        er = CapaEffectivenessReview.__table__
        reviews = await self._session.execute(
            select(
                cp.c.rca_id,
                er.c.overall_judgment,
                er.c.evidence_summary,
                er.c.approved_at,
            )
            .select_from(er)
            .join(cp, cp.c.capa_id == er.c.capa_id)
            .where(cp.c.rca_id.in_(by_rca))
        )
        eb = CapaEvalBatch.__table__
        eval_batches = await self._session.execute(
            select(eb.c.rca_id, mo.c.batch_no, bs.c.yield_pct, ms.c.yield_lower_limit)
            .distinct()
            .select_from(eb)
            .join(mo, mo.c.order_id == eb.c.order_id)
            .join(ms, and_(ms.c.order_id == eb.c.order_id, ms.c.step_no == eb.c.step_no))
            .outerjoin(bs, and_(bs.c.order_id == eb.c.order_id, bs.c.step_no == eb.c.step_no))
            .where(eb.c.rca_id.in_(by_rca))
            .order_by(eb.c.rca_id, mo.c.batch_no)
        )
        ds = RcaDataSource.__table__
        factors = await self._session.execute(
            select(
                ds.c.rca_id,
                ds.c.data_item,
                ds.c.current_value,
                ds.c.usual_value,
                ds.c.related_causes,
                ds.c.variable_name,
            )
            .where(ds.c.rca_id.in_(by_rca), ds.c.variable_name.is_not(None))
            .order_by(ds.c.rca_id, ds.c.factor_order.nulls_last(), ds.c.data_source_id)
        )
        for r in causes.mappings():
            by_rca[r["rca_id"]]["root_causes"].append(dict(r))
        for r in actions.mappings():
            by_rca[r["rca_id"]]["actions"].append(dict(r))
        for r in reviews.mappings():
            by_rca[r["rca_id"]]["review"] = dict(r)
        for r in eval_batches.mappings():
            by_rca[r["rca_id"]]["eval_batches"].append(dict(r))
        for r in factors.mappings():
            by_rca[r["rca_id"]]["factors"].append(dict(r))
        return cases

    async def list_capa_actions(self, rca_id: int) -> list[Row]:
        """CAPA 조치 요약 (대시보드 CAPA 칸). 원인 번호 → 시정조치 → 예방조치 순."""
        stmt = (
            select(
                ca.c.action_type,
                ca.c.cause_no,
                ca.c.action_desc,
                ca.c.status,
                ca.c.actual_done_date,
            )
            .where(ca.c.rca_id == rca_id)
            .order_by(ca.c.cause_no, case((ca.c.action_type == "시정조치", 0), else_=1))
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    # ── 발생보고서 (상세·편집·승인) ────────────────────────────────────────────

    async def lock(self, incident_id: int) -> IncidentReport | None:
        """저장·승인 판단 동안 같은 사건의 동시 변경을 막는다 (SELECT … FOR UPDATE)."""
        stmt = (
            select(IncidentReport)
            .where(IncidentReport.incident_id == incident_id)
            .with_for_update()
        )
        return await self._session.scalar(stmt)

    async def get(self, incident_id: int) -> IncidentReport | None:
        return await self._session.get(IncidentReport, incident_id)

    async def get_report_extras(self, incident_id: int) -> Row | None:
        """발생보고서 화면에 필요한 조인 값: 배치·제품·공정·설비·기록 수율·사람 이름."""
        reporter = aliased(People.__table__, name="reporter")
        action_person = aliased(People.__table__, name="action_person")
        approver = aliased(People.__table__, name="approver")
        stmt = (
            select(
                mo.c.batch_no,
                prod.c.product_code,
                prod.c.product_name,
                proc.c.process_name,
                eq.c.equipment_name,
                bs.c.yield_pct.label("recorded_yield_pct"),
                reporter.c.person_name.label("reporter_name"),
                action_person.c.person_name.label("initial_action_person_name"),
                approver.c.person_name.label("approver_name"),
            )
            .select_from(ir)
            .join(mo, mo.c.order_id == ir.c.order_id)
            .join(pstd, pstd.c.ps_id == mo.c.ps_id)
            .join(prod, prod.c.product_id == pstd.c.product_id)
            .join(ms, and_(ms.c.step_no == ir.c.step_no, ms.c.order_id == ir.c.order_id))
            .join(proc, proc.c.process_id == ms.c.process_id)
            .join(bs, and_(bs.c.step_no == ir.c.step_no, bs.c.order_id == ir.c.order_id))
            .outerjoin(eq, eq.c.equipment_id == ir.c.equipment_id)
            .outerjoin(reporter, reporter.c.person_id == ir.c.reporter_id)
            .outerjoin(action_person, action_person.c.person_id == ir.c.initial_action_person_id)
            .outerjoin(approver, approver.c.person_id == ir.c.approver_id)
            .where(ir.c.incident_id == incident_id)
        )
        row = (await self._session.execute(stmt)).mappings().first()
        return dict(row) if row is not None else None

    async def list_losses(self, incident_id: int) -> list[IncidentLoss]:
        stmt = (
            select(IncidentLoss)
            .where(IncidentLoss.incident_id == incident_id)
            .order_by(IncidentLoss.loss_seq)
        )
        return list(await self._session.scalars(stmt))

    async def replace_losses(self, incident_id: int, losses: Sequence[tuple[str, Any]]) -> None:
        """손실 내역을 통째로 바꾼다. 순번은 1부터 다시 매긴다."""
        await self._session.execute(
            delete(IncidentLoss).where(IncidentLoss.incident_id == incident_id)
        )
        if losses:
            await self._session.execute(
                insert(IncidentLoss),
                [
                    {
                        "loss_seq": seq,
                        "incident_id": incident_id,
                        "loss_type": loss_type,
                        "loss_mass_kg": mass,
                    }
                    for seq, (loss_type, mass) in enumerate(losses, start=1)
                ],
            )

    async def update_incident(self, incident_id: int, values: dict[str, Any]) -> datetime:
        """칸을 바꾸고 최근 갱신 일시(updated_at)를 지금으로 올린다. 새 값을 돌려준다.

        다른 표(RCA·CAPA·완료 보고서)만 바뀐 저장은 빈 `values`로 불러 갱신 일시만 올린다.
        """
        stmt = (
            update(IncidentReport)
            .where(IncidentReport.incident_id == incident_id)
            .values(**values, updated_at=func.clock_timestamp())
            .returning(IncidentReport.updated_at)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).scalar_one()

    async def person_name(self, person_id: int) -> str | None:
        return await self._session.scalar(
            select(People.person_name).where(People.person_id == person_id)
        )

    async def existing_people(self, person_ids: Sequence[int]) -> set[int]:
        if not person_ids:
            return set()
        stmt = select(People.person_id).where(People.person_id.in_(person_ids))
        return set(await self._session.scalars(stmt))


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
