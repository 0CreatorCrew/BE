"""보고서 관리 목록·집계 조회 (사건 = 발생보고서 1건 + 붙은 RCA·CAPA·완료보고서).

목록 한 행은 여러 테이블을 가로지르므로 ORM 객체 대신 열 이름 dict 행을 돌려준다.
조인·필터·정렬은 SQL에서 한다.
"""

from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (
    CapaAction,
    CapaPlan,
    CompletionReport,
    IncidentReport,
    ManufacturingOrder,
    MoStep,
    People,
    Process,
    Product,
    ProductStandard,
    RcaReport,
)
from app.models.incident import CAPA_ACTION_DONE
from app.schemas.incident import IncidentSortKey

type Row = dict[str, Any]

ir = IncidentReport.__table__
mo = ManufacturingOrder.__table__
ms = MoStep.__table__
proc = Process.__table__
pstd = ProductStandard.__table__
prod = Product.__table__
rr = RcaReport.__table__
cp = CapaPlan.__table__
ca = CapaAction.__table__
cr = CompletionReport.__table__
eng = aliased(People.__table__, name="engineer")
qa = aliased(People.__table__, name="qa")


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


def _actions_subquery():
    return (
        select(
            ca.c.rca_id,
            func.count().label("n_actions"),
            func.count().filter(ca.c.status == CAPA_ACTION_DONE).label("n_actions_done"),
        )
        .group_by(ca.c.rca_id)
        .subquery("actions")
    )


class IncidentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _rows(self) -> Select[Any]:
        actions = _actions_subquery()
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
                cp.c.capa_id,
                cp.c.capa_no,
                cr.c.completion_no,
                func.coalesce(actions.c.n_actions, 0).label("n_actions"),
                func.coalesce(actions.c.n_actions_done, 0).label("n_actions_done"),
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
            .outerjoin(actions, actions.c.rca_id == rr.c.rca_id)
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
        stmt = self._rows().where(or_(ir.c.engineer_id == person_id, ir.c.qa_id == person_id))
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


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
