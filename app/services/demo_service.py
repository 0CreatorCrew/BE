"""라이브 시연: 배치 적재·삭제 (`POST`·`DELETE /demo/batches/{batch_no}`)와 CAPA 조치 수행
(`POST /demo/batches/{batch_no}/actions/{action_type}`).

1단계(`data/dump.sql`, 716·717·718·850) 뒤에 요청에 따라 2단계(851)·3단계(852)를 넣는다.
배치 기록은 `data/powder_trace/02_insert_851.sql`·`03_insert_852.sql`을 그대로 실행하고,
타정 기록·IPC는 `data/csv/13_powder_trace.csv`에서 읽는다.
담당자·설비·수율 상한은 배치 850의 것을 쓴다.
수율이 하한·상한을 벗어나면 발생보고서 초안을 쓰고 담당 공정 엔지니어·품질 담당자에게 알린다.
한 번의 호출이 트랜잭션 하나라, 실패하면 아무것도 남지 않는다.

조치 수행은 현장 대신 CA 또는 PA 조치를 모두 완료로 기록한다. CA·PA가 모두 끝나면 커밋한 뒤
CAPA Agent의 유효성 평가를 시작한다.
"""

import logging
from dataclasses import dataclass
from decimal import Decimal

import anyio
from sqlalchemy import func

from app.core.exceptions import DemoBatchNotFoundError, DemoConflictError, NotFoundError
from app.db import Database
from app.models import BrIpcResult, BrTabletingLog, ManufacturingOrder
from app.models.incident import CAPA_ACTION_DONE
from app.repositories.capa_repository import CapaRepository
from app.repositories.demo_repository import DemoRepository
from app.repositories.incident_repository import IncidentRepository
from app.repositories.notification_repository import NotificationRepository
from app.schemas.capa_agent import ACTION_CODES
from app.schemas.demo import ActionCode, DemoActionsPerformed, DemoBatchDeleted, DemoBatchLoaded
from app.schemas.incident import YieldJudgment
from app.schemas.notification import DEVIATION, YieldEventRequest
from app.services import report_workflow as wf
from app.services.capa_agent_service import CapaAgentService, capa_runs
from app.services.demo_source import DemoTrace, read_batch_sql, read_trace
from app.services.incident_draft import DEVIATED, DraftFacts, EjectionWindow, draft_texts
from app.services.incident_report_service import judge
from app.services.notification_service import notify_yield
from app.services.rca_service import rca_runs

logger = logging.getLogger(__name__)

BASELINE_BATCH = "850"
"""제품·담당자 등을 가져오는 배치이자 수율을 비교하는 정상 배치."""
INCIDENT_BATCH = "851"
RECOVERY_BATCH = "852"
"""조치 후 배치. 851 사건의 CAPA 보고서 작성 완료(승인)가 커밋되면 자동으로 적재한다."""
PREVIOUS_BATCH = {INCIDENT_BATCH: BASELINE_BATCH, RECOVERY_BATCH: INCIDENT_BATCH}
"""시연 배치 → 먼저 적재돼 있어야 하는 배치. 여기 있는 배치만 적재·삭제할 수 있다."""
TABLETING = "타정"


class DemoService:
    def __init__(self, database: Database, capa: CapaAgentService) -> None:
        self._database = database
        self._capa = capa

    async def load(self, batch_no: str) -> DemoBatchLoaded:
        _require_demo_batch(batch_no)
        trace = await anyio.to_thread.run_sync(
            lambda: read_trace(batch_no, with_trial=batch_no == INCIDENT_BATCH)
        )
        statements = await anyio.to_thread.run_sync(read_batch_sql, batch_no)
        async with self._database.transaction() as session:
            repo = DemoRepository(session)
            await repo.lock()
            if await repo.get_order(batch_no) is not None:
                raise DemoConflictError(
                    f"배치 {batch_no}은 이미 적재되어 있습니다. 먼저 삭제해 주세요."
                )
            previous = PREVIOUS_BATCH[batch_no]
            if await repo.get_order(previous) is None:
                raise DemoConflictError(f"배치 {previous}을 먼저 적재해 주세요.")
            base = await _get_baseline(repo)
            order_id = await _insert_batch(repo, batch_no, statements, trace, base)
            # 수율 기준은 배치 기록 SQL이 넣은 이 배치의 mo_step 값 (알림 문구와 같은 값)
            lower, upper = await repo.get_limits(order_id, base.step_no)
            if lower is None:
                raise DemoConflictError(f"배치 {batch_no}의 배치 기록 SQL에 수율 하한이 없습니다.")
            judgment = judge(trace.yield_pct, lower, upper)
            incident_id: int | None = None
            notified: list[int] = []
            if judgment in DEVIATED:
                # 발생보고서를 먼저 만들어 알림의 target.incident_id가 처음부터 있게 한다
                incident_id = await _insert_incident(
                    repo, batch_no, order_id, trace, base, judgment, (lower, upper)
                )
                result = await notify_yield(
                    NotificationRepository(session),
                    YieldEventRequest(
                        notification_type=DEVIATION,
                        order_id=order_id,
                        step_no=base.step_no,
                        yield_pct=trace.yield_pct,
                    ),
                )
                notified = [n.recipient_id for n in result.notifications]
        logger.info("demo batch loaded", extra={"batch_no": batch_no, "incident_id": incident_id})
        return DemoBatchLoaded(
            batch_no=batch_no,
            order_id=order_id,
            process_name=TABLETING,
            yield_pct=trace.yield_pct,
            yield_lower_limit=lower,
            yield_upper_limit=upper,
            judgment=judgment,
            incident_id=incident_id,
            notified=notified,
        )

    async def load_after_capa_approval(self, order_id: int) -> None:
        """851 사건의 CAPA 보고서가 승인되면 조치 후 배치 852를 넣는다.

        승인 응답을 깨지 않도록 실패는 로그만 남긴다. 이미 있으면(다시 시연·직접 적재) 건너뛴다.
        """
        async with self._database.transaction() as session:
            incident_order = await DemoRepository(session).get_order(INCIDENT_BATCH)
        if incident_order is None or incident_order.order_id != order_id:
            return
        try:
            await self.load(RECOVERY_BATCH)
        except DemoConflictError:
            logger.info("demo batch skipped", extra={"batch_no": RECOVERY_BATCH})
        except Exception:
            logger.exception("demo batch load failed", extra={"batch_no": RECOVERY_BATCH})

    async def delete(self, batch_no: str) -> DemoBatchDeleted:
        """배치와 그 배치에서 생긴 알림·보고서를 모두 지운다. 뒤 배치도 함께 지운다."""
        _require_demo_batch(batch_no)
        async with self._database.transaction() as session:
            repo = DemoRepository(session)
            await repo.lock()
            if await repo.get_order(batch_no) is None:
                raise NotFoundError(f"배치 {batch_no}은 적재되어 있지 않습니다.")
            orders = [order for b in _with_later(batch_no) if (order := await repo.get_order(b))]
            order_ids = [o.order_id for o in orders]
            incident_ids = await repo.lock_incidents(order_ids)
            rca_ids = await repo.list_rca_ids(incident_ids)
            deleted = await repo.delete_orders(order_ids)
        # 실행 중인 분석·작성을 멈춘다. 다른 워커의 실행은 결과를 저장할 때 사건이 없어 버려진다.
        for incident_id in incident_ids:
            await rca_runs.cancel(incident_id)
        for rca_id in rca_ids:
            await capa_runs.cancel(rca_id)
        logger.info("demo batch deleted", extra={"batch_no": batch_no, "orders": len(order_ids)})
        return DemoBatchDeleted(batch_nos=[o.batch_no for o in orders], deleted=deleted)

    async def perform_actions(self, batch_no: str, code: ActionCode) -> DemoActionsPerformed:
        """이 유형의 조치를 모두 완료로 기록한다. 남은 조치가 없으면 유효성 평가를 시작한다."""
        _require_demo_batch(batch_no)
        async with self._database.transaction() as session:
            repo, capa = DemoRepository(session), CapaRepository(session)
            incidents = IncidentRepository(session)
            order = await repo.get_order(batch_no)
            if order is None:
                raise NotFoundError(f"배치 {batch_no}은 적재되어 있지 않습니다.")
            incident_ids = await repo.lock_incidents([order.order_id])
            incident = await incidents.get(incident_ids[0]) if incident_ids else None
            plan = await capa.get_plan(incident.incident_id) if incident else None
            if incident is None or plan is None:
                raise NotFoundError(f"배치 {batch_no}의 CAPA 보고서가 없습니다.")
            if incident.status != wf.CAPA_RUNNING:
                raise DemoConflictError(
                    f"'{incident.status}' 상태에서는 조치를 수행할 수 없습니다 "
                    f"(가능한 상태: {wf.CAPA_RUNNING})."
                )
            remaining = [
                r["action"]
                for r in await capa.list_actions(plan.rca_id)
                if r["action"].status != CAPA_ACTION_DONE
            ]
            todo = [a for a in remaining if ACTION_CODES[a.action_type] == code]
            if not todo:
                raise DemoConflictError(f"{code} 조치는 이미 모두 수행했습니다.")
            ids = [wf.action_code(a.action_type, a.cause_no) for a in todo]
            pending = [
                wf.action_code(a.action_type, a.cause_no) for a in remaining if a not in todo
            ]
            for action, action_id in zip(todo, ids, strict=True):
                await capa.update_action(
                    plan.rca_id,
                    action.action_type,
                    action.cause_no,
                    {
                        "status": CAPA_ACTION_DONE,
                        "status_updated_date": func.current_date(),
                        "actual_done_date": action.actual_done_date or func.current_date(),
                        "execution_evidence": action.execution_evidence
                        or f"시연 수행 기록 ({action_id})",
                    },
                )
            incident_id = incident.incident_id
            await incidents.update_incident(incident_id, {})
        logger.info(
            "demo capa actions performed",
            extra={"incident_id": incident_id, "count": len(ids), "pending": len(pending)},
        )
        # 커밋 뒤에 시작한다 (같은 트랜잭션이면 사건 잠금을 기다려 교착)
        started = not pending and await self._capa.start_evaluation(incident_id)
        return DemoActionsPerformed(
            batch_no=batch_no,
            incident_id=incident_id,
            action_type=code,
            actions=ids,
            pending_actions=pending,
            evaluation_started=started,
        )


def _require_demo_batch(batch_no: str) -> None:
    if batch_no not in PREVIOUS_BATCH:
        raise DemoBatchNotFoundError(batch_no, PREVIOUS_BATCH)


def _with_later(batch_no: str) -> list[str]:
    """이 배치와, 이 배치가 있어야 적재할 수 있는 배치들."""
    later = [b for b, previous in PREVIOUS_BATCH.items() if previous == batch_no]
    return [batch_no, *(x for b in later for x in _with_later(b))]


@dataclass(frozen=True)
class Baseline:
    """비교 배치 850. 시연 배치의 제품·담당자·설비·공정도 여기서 가져온다."""

    order: ManufacturingOrder
    step_no: int
    """타정 공정 순서."""
    equipment_id: int
    yield_pct: Decimal
    ejection_max: Decimal


async def _get_baseline(repo: DemoRepository) -> Baseline:
    missing = DemoConflictError(
        f"배치 {BASELINE_BATCH}의 시연 데이터가 없습니다. 1단계 시연 데이터를 먼저 적재해 주세요."
    )
    order = await repo.get_order(BASELINE_BATCH)
    if order is None:
        raise missing
    steps = await repo.list_steps(order.order_id)
    step = next((s for s in steps if s["process_name"] == TABLETING), None)
    if step is None:
        raise missing
    key = (order.order_id, step["step_no"])
    equipment_id = await repo.get_equipment_id(*key)
    yield_pct = await repo.get_yield(*key)
    ejection_max = await repo.get_max_ejection(*key)
    if equipment_id is None or yield_pct is None or ejection_max is None:
        raise missing
    return Baseline(
        order=order,
        step_no=step["step_no"],
        equipment_id=equipment_id,
        yield_pct=yield_pct,
        ejection_max=ejection_max,
    )


async def _insert_incident(
    repo: DemoRepository,
    batch_no: str,
    order_id: int,
    trace: DemoTrace,
    base: Baseline,
    judgment: YieldJudgment,
    limits: tuple[Decimal, Decimal | None],
) -> int:
    """발생보고서 초안. 필수 칸까지 모두 채워 담당 공정 엔지니어가 바로 승인할 수 있다."""
    order = base.order
    lower, upper = limits
    window = None
    over = [x["observed_at"] for x in trace.logs if (x["ejection"] or 0) > base.ejection_max]
    if over:
        first_at, last_at = min(over), max(over)
        window = EjectionWindow(first_at, last_at, trace.chipped_between(first_at, last_at))
    facts = DraftFacts(
        process_name=TABLETING,
        judgment=judgment,
        yield_pct=trace.yield_pct,
        lower=lower,
        upper=upper,
        batch_size=trace.batch_size,
        good_qty=trace.good_qty,
        chipped=trace.chipped,
        ejection_max=max(x["ejection"] for x in trace.logs if x["ejection"] is not None),
        baseline_batch=BASELINE_BATCH,
        baseline_yield=base.yield_pct,
        baseline_ejection_max=base.ejection_max,
        window=window,
    )
    now = func.localtimestamp()
    return await repo.insert_incident(
        {
            **draft_texts(facts),
            "incident_no": f"INC-POWDER-{batch_no}",
            "incident_type": DEVIATION,
            "status": wf.INCIDENT_REVIEW,
            "order_id": order_id,
            "step_no": base.step_no,
            "equipment_id": base.equipment_id,
            "engineer_id": order.engineer_id,
            "qa_id": order.qa_id,
            "reporter_id": order.engineer_id,
            "initial_action_person_id": order.engineer_id,
            "department": await repo.get_department(order.engineer_id),
            "occurred_from": trace.first_at,
            "occurred_to": trace.last_at,
            "discovered_at": now,
            "reported_at": now,
            "initial_action_from": now,
            "yield_calc_basis": "COUNT",
            "yield_lower_limit": lower,
            "yield_upper_limit": upper,
            "compare_batch_count": 1,
            "compare_avg_yield": base.yield_pct,
        }
    )


async def _insert_batch(
    repo: DemoRepository,
    batch_no: str,
    statements: list[str],
    trace: DemoTrace,
    baseline: Baseline,
) -> int:
    """배치 기록 SQL을 실행하고 CSV의 타정 기록·IPC를 넣는다. 제조 ID를 돌려준다."""
    item_ids = await repo.ipc_item_ids()
    unknown = {r["item_code"] for r in trace.ipc} - item_ids.keys()
    if unknown:
        raise DemoConflictError("시연 IPC 항목이 없습니다. 1단계 시연 데이터를 먼저 적재해 주세요.")
    await repo.run_sql(statements)
    order = await repo.get_order(batch_no)
    if order is None:
        raise DemoConflictError(f"배치 {batch_no}의 배치 기록 SQL에 제조지시가 없습니다.")
    await insert_csv_records(
        repo, order.order_id, baseline.step_no, baseline.equipment_id, trace, item_ids
    )
    return order.order_id


async def insert_csv_records(
    repo: DemoRepository,
    order_id: int,
    step_no: int,
    equipment_id: int,
    trace: DemoTrace,
    item_ids: dict[str, int],
) -> None:
    """CSV의 타정 기록·IPC. `data/dump.sql`이 1단계 배치에 하는 변환과 같은 값이다."""
    step = {"order_id": order_id, "step_no": step_no}
    await repo.insert(
        BrTabletingLog, [{**step, "equipment_id": equipment_id, **x} for x in trace.logs]
    )
    await repo.insert(
        BrIpcResult,
        [
            {
                **step,
                "ipc_item_id": item_ids[r["item_code"]],
                **{k: v for k, v in r.items() if k != "item_code"},
            }
            for r in trace.ipc
        ],
    )
