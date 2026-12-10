"""라이브 시연: 배치 적재·삭제 (`POST`·`DELETE /demo/batches/{batch_no}`)와 CAPA 조치 수행
(`POST /demo/capa/{incident_id}/actions`).

851·852는 운영 중 캠페인(850~861)의 예정 배치로 `data/dump.sql`이 제조지시·공정 기준만 넣어 둔다.
적재는 그 예정 제조지시에 배치 기록을 채우고, 삭제는 기록만 지워 다시 예정으로 되돌린다
— 캠페인의 배치는 시연 API를 몇 번 불러도 그대로다.
타정 기록은 `data/dump.sql`과 같은 CSV에서 같은 규칙으로 읽고,
담당자·설비·원료 로트·공정 목록은 먼저 적재된 배치 850의 것을 그대로 쓴다.
수율이 하한·상한을 벗어나면 발생보고서 초안을 쓰고 담당 공정 엔지니어·품질 담당자에게 알린다.
한 번의 호출이 트랜잭션 하나라, 실패하면 아무것도 남지 않는다.

조치 수행은 CAPA 보고서(사건) 단위다: 현장 대신 그 사건의 CA·PA를 한 번에 모두 완료로 기록하고,
조치 후 배치(851 사건이면 852)가 아직 예정이면 같은 트랜잭션에서 적재한다. 커밋한 뒤 CAPA Agent의
유효성 평가를 시작한다 — 시연 순서가 '조치 수행 → 조치 후 배치 생산 → 유효성 평가'가 되도록.
한 배치에 사건이 여럿일 수 있어 배치 번호가 아니라 사건 ID로 대상을 정한다
(다른 보고서 API `/capa/{incident_id}/…`와 같다).
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import anyio
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    DemoBatchNotFoundError,
    DemoConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.timezone import KST, to_naive_kst
from app.db import Database
from app.models import (
    BrIpcResult,
    BrMaterialUsage,
    BrStep,
    BrStepEquipment,
    BrStepLoss,
    BrTabletingLog,
    ManufacturingOrder,
    MoStep,
)
from app.models.incident import CAPA_ACTION_DONE
from app.repositories.capa_repository import CapaRepository
from app.repositories.demo_repository import DemoRepository
from app.repositories.incident_repository import IncidentRepository
from app.repositories.notification_repository import NotificationRepository
from app.schemas.auth import UserProfile
from app.schemas.demo import DemoActionsPerformed, DemoBatchDeleted, DemoBatchLoaded
from app.schemas.incident import YieldJudgment
from app.schemas.notification import DEVIATION, YieldEventRequest
from app.services import report_workflow as wf
from app.services.capa_agent_service import CapaAgentService, capa_runs
from app.services.demo_source import DemoTrace, read_trace, shift_trace
from app.services.incident_draft import DEVIATED, DraftFacts, EjectionWindow, draft_texts
from app.services.incident_report_service import judge
from app.services.notification_service import notify_yield
from app.services.rca_service import rca_runs

logger = logging.getLogger(__name__)

BASELINE_BATCH = "850"
"""제품·담당자 등을 가져오는 배치이자 수율을 비교하는 정상 배치."""
INCIDENT_BATCH = "851"
PREVIOUS_BATCH = {INCIDENT_BATCH: BASELINE_BATCH, "852": INCIDENT_BATCH}
"""시연 배치 → 먼저 적재돼 있어야 하는 배치. 여기 있는 배치만 적재·삭제할 수 있다."""
NEXT_BATCH = {
    previous: batch for batch, previous in PREVIOUS_BATCH.items() if previous in PREVIOUS_BATCH
}
"""사건 배치 → 조치 후 배치 (조치를 수행할 때 없으면 적재한다)."""
TABLETING = "타정"
EARLIER_STEP_HOURS = {1: (6, 5), 2: (4, 1)}
"""타정 전에 끝난 공정(칭량·혼합)의 시작·종료가 타정 시작 몇 시간 전인지."""
PREVIOUS_GAP = timedelta(minutes=1)
"""앞 배치의 타정 종료와 이 배치의 타정 시작 사이 최소 간격 (같은 타정기)."""
PLANNED_TABLES = (ManufacturingOrder.__table__, MoStep.__table__)
"""삭제해도 남기는 표. 제조지시·공정 기준만 남으면 예정 배치다."""


class DemoService:
    def __init__(self, database: Database, capa: CapaAgentService) -> None:
        self._database = database
        self._capa = capa

    async def load(self, batch_no: str) -> DemoBatchLoaded:
        _require_demo_batch(batch_no)
        trace = await _read_trace(batch_no)
        async with self._database.transaction() as session:
            repo = DemoRepository(session)
            await repo.lock()
            loaded = await _load_batch(session, repo, batch_no, trace)
        logger.info(
            "demo batch loaded", extra={"batch_no": batch_no, "incident_id": loaded.incident_id}
        )
        return loaded

    async def delete(self, batch_no: str) -> DemoBatchDeleted:
        """배치 기록과 그 배치에서 생긴 알림·보고서를 모두 지워 예정 배치로 되돌린다.
        제조지시·공정 기준은 남는다 (캠페인의 배치 수 그대로). 뒤 배치도 함께 되돌린다."""
        _require_demo_batch(batch_no)
        async with self._database.transaction() as session:
            repo = DemoRepository(session)
            await repo.lock()
            if await _loaded_order(repo, batch_no) is None:
                raise NotFoundError(f"배치 {batch_no}은 적재되어 있지 않습니다.")
            orders = [o for b in _with_later(batch_no) if (o := await _loaded_order(repo, b))]
            order_ids = [o.order_id for o in orders]
            incident_ids = await repo.lock_incidents(order_ids)
            rca_ids = await repo.list_rca_ids(incident_ids)
            deleted = await repo.delete_orders(order_ids, keep=PLANNED_TABLES)
        # 실행 중인 분석·작성을 멈춘다. 다른 워커의 실행은 결과를 저장할 때 사건이 없어 버려진다.
        for incident_id in incident_ids:
            await rca_runs.cancel(incident_id)
        for rca_id in rca_ids:
            await capa_runs.cancel(rca_id)
        logger.info("demo batch deleted", extra={"batch_no": batch_no, "orders": len(order_ids)})
        return DemoBatchDeleted(batch_nos=[o.batch_no for o in orders], deleted=deleted)

    async def perform_actions(self, incident_id: int, profile: UserProfile) -> DemoActionsPerformed:
        """이 사건의 남은 CA·PA를 모두 완료로 기록하고, 조치 후 배치(`NEXT_BATCH`)가 없으면
        같은 트랜잭션에서 적재한다. 커밋한 뒤 유효성 평가를 시작한다.

        검사 순서: 사건 없음·시연 배치가 아님 404 → 담당자가 아님 403 → CAPA 보고서 없음 404
        → 'CAPA 진행 중'이 아님·이미 수행함 409. 현장 대신 누르는 시연 버튼이라 역할은 묻지 않는다
        (그 배치의 공정 엔지니어·품질 담당자 모두 가능)."""
        async with self._database.transaction() as session:
            incidents, capa = IncidentRepository(session), CapaRepository(session)
            demo = DemoRepository(session)
            # 잠금 순서: 시연 데이터 → 사건 (delete와 같다. 반대로 잡으면 교착)
            await demo.lock()
            incident = await incidents.lock(incident_id)
            row = await incidents.get_row(incident_id) if incident is not None else None
            if incident is None or row is None or row["batch_no"] not in PREVIOUS_BATCH:
                raise NotFoundError(f"사건 {incident_id}은 시연 사건이 아니거나 없습니다.")
            if profile.person_id not in (incident.engineer_id, incident.qa_id):
                raise PermissionDeniedError("이 배치를 맡은 담당자만 조치를 수행할 수 있습니다.")
            plan = await capa.get_plan(incident_id)
            if plan is None:
                raise NotFoundError(f"사건 {incident_id}의 CAPA 보고서가 없습니다.")
            if incident.status != wf.CAPA_RUNNING:
                raise DemoConflictError(
                    f"'{incident.status}' 상태에서는 조치를 수행할 수 없습니다 "
                    f"(가능한 상태: {wf.CAPA_RUNNING})."
                )
            todo = [
                r["action"]
                for r in await capa.list_actions(plan.rca_id)
                if r["action"].status != CAPA_ACTION_DONE
            ]
            if not todo:
                raise DemoConflictError("이 사건의 조치는 이미 모두 수행했습니다.")
            ids = [wf.action_code(a.action_type, a.cause_no) for a in todo]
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
            await incidents.update_incident(incident_id, {})
            # 유효성 평가가 볼 조치 후 배치. 이미 적재했으면 그대로 쓴다
            loaded: DemoBatchLoaded | None = None
            after = NEXT_BATCH.get(row["batch_no"])
            if after is not None and await _loaded_order(demo, after) is None:
                loaded = await _load_batch(session, demo, after, await _read_trace(after))
        logger.info(
            "demo capa actions performed",
            extra={
                "incident_id": incident_id,
                "count": len(ids),
                "loaded_batch_no": loaded.batch_no if loaded else None,
            },
        )
        # 커밋 뒤에 시작한다 (같은 트랜잭션이면 사건 잠금을 기다려 교착)
        started = await self._capa.start_evaluation(incident_id)
        return DemoActionsPerformed(
            incident_id=incident_id,
            batch_no=row["batch_no"],
            actions=ids,
            loaded_batch=loaded,
            evaluation_started=started,
        )


async def _read_trace(batch_no: str) -> DemoTrace:
    """CSV 읽기는 스레드에서 (이벤트 루프를 막지 않게)."""
    return await anyio.to_thread.run_sync(
        lambda: read_trace(batch_no, with_trial=batch_no == INCIDENT_BATCH)
    )


async def _load_batch(
    session: AsyncSession, repo: DemoRepository, batch_no: str, trace: DemoTrace
) -> DemoBatchLoaded:
    """시연 잠금(`repo.lock()`)을 잡은 트랜잭션 안에서 배치 하나를 적재한다.

    배치 기록 → 수율 판정 → 벗어나면 발생보고서 초안 → 알림. 초안을 먼저 만들어
    알림의 target.incident_id가 처음부터 있다."""
    if await _loaded_order(repo, batch_no) is not None:
        raise DemoConflictError(f"배치 {batch_no}은 이미 적재되어 있습니다. 먼저 삭제해 주세요.")
    previous = PREVIOUS_BATCH[batch_no]
    if await _loaded_order(repo, previous) is None:
        raise DemoConflictError(f"배치 {previous}을 먼저 적재해 주세요.")
    base = await _get_baseline(repo)
    trace = await _stamp_load_time(repo, previous, trace, base.step_no)
    order_id = await _insert_batch(repo, batch_no, trace, base)
    judgment = judge(trace.yield_pct, trace.lower_limit, base.yield_upper_limit)
    incident_id: int | None = None
    notified: list[int] = []
    if judgment in DEVIATED:
        incident_id = await _insert_incident(repo, batch_no, order_id, trace, base, judgment)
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
    return DemoBatchLoaded(
        batch_no=batch_no,
        order_id=order_id,
        process_name=TABLETING,
        yield_pct=trace.yield_pct,
        yield_lower_limit=trace.lower_limit,
        yield_upper_limit=base.yield_upper_limit,
        judgment=judgment,
        incident_id=incident_id,
        notified=notified,
    )


async def _stamp_load_time(
    repo: DemoRepository, previous: str, trace: DemoTrace, step_no: int
) -> DemoTrace:
    """기록의 모든 일시를 적재 시각 기준으로 옮긴다: 타정 종료 = 지금(분 단위).

    같은 타정기라 타정 시작이 앞 배치의 타정 종료보다 이르면 앞 배치 종료 1분 뒤에 시작하게 민다
    (이때만 종료가 지금보다 늦다)."""
    end_at = to_naive_kst(datetime.now(KST)).replace(second=0, microsecond=0)
    order = await repo.get_order(previous)
    previous_end = await repo.get_step_end(order.order_id, step_no) if order else None
    if previous_end is not None:
        end_at = max(end_at, previous_end + PREVIOUS_GAP + (trace.last_at - trace.first_at))
    return shift_trace(trace, end_at)


async def _loaded_order(repo: DemoRepository, batch_no: str) -> ManufacturingOrder | None:
    """배치 기록까지 있는 제조지시. 예정 배치(제조지시만 있음)나 없는 배치는 None."""
    order = await repo.get_order(batch_no)
    if order is None or not await repo.is_recorded(order.order_id):
        return None
    return order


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
    steps: list[dict[str, Any]]
    step_no: int
    """타정 공정 순서."""
    yield_upper_limit: Decimal | None
    equipment_id: int
    yield_pct: Decimal
    ejection_max: Decimal


async def _get_baseline(repo: DemoRepository) -> Baseline:
    missing = DemoConflictError(
        f"배치 {BASELINE_BATCH}의 시연 데이터가 없습니다. data/dump.sql을 먼저 실행해 주세요."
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
        steps=steps,
        step_no=step["step_no"],
        yield_upper_limit=step["yield_upper_limit"],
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
) -> int:
    """발생보고서 초안. 필수 칸까지 모두 채워 담당 공정 엔지니어가 바로 승인할 수 있다."""
    order = base.order
    window = None
    over = [x["observed_at"] for x in trace.logs if (x["ejection"] or 0) > base.ejection_max]
    if over:
        first_at, last_at = min(over), max(over)
        window = EjectionWindow(first_at, last_at, trace.rejected_between(first_at, last_at))
    facts = DraftFacts(
        process_name=TABLETING,
        judgment=judgment,
        yield_pct=trace.yield_pct,
        lower=trace.lower_limit,
        upper=base.yield_upper_limit,
        batch_size=trace.batch_size,
        good_qty=trace.good_qty,
        rejected=trace.rejected,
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
            "yield_lower_limit": trace.lower_limit,
            "yield_upper_limit": base.yield_upper_limit,
            "compare_batch_count": 1,
            "compare_avg_yield": base.yield_pct,
        }
    )


async def _insert_batch(
    repo: DemoRepository, batch_no: str, trace: DemoTrace, baseline: Baseline
) -> int:
    """배치 기록 전부. 제조 ID를 돌려준다.

    예정 제조지시가 있으면 그것을 채운다 (캠페인·지시일 그대로, 배치 크기·하한은 CSV 값으로,
    상한은 850의 기준으로 맞춘다).
    없으면 850의 캠페인으로 제조지시·공정 기준부터 만든다."""
    base, steps = baseline.order, baseline.steps
    step_no, equipment_id = baseline.step_no, baseline.equipment_id
    item_ids = await repo.ipc_item_ids()
    unknown = {r["item_code"] for r in trace.ipc} - item_ids.keys()
    if unknown:
        raise DemoConflictError("시연 IPC 항목이 없습니다. data/dump.sql을 먼저 실행해 주세요.")

    from_csv = {"batch_size": trace.batch_size}
    limits = {
        s["step_no"]: {
            "yield_lower_limit": trace.lower_limit,
            "yield_upper_limit": s["yield_upper_limit"],
        }
        for s in steps
    }
    planned = await repo.get_order(batch_no)
    if planned is not None:
        order_id = planned.order_id
        await repo.update_order(order_id, from_csv)  # 지시일은 dump.sql의 예정 값 그대로
        for no, values in limits.items():
            await repo.update_step(order_id, no, values)
    else:
        order_id = await repo.insert_order(
            {
                **from_csv,
                "instructed_date": trace.first_at.date() - timedelta(days=1),
                "batch_no": batch_no,
                "campaign_id": base.campaign_id,
                "ps_id": base.ps_id,
                "batch_size_unit": base.batch_size_unit,
                "source_type": base.source_type,
                "instructor_id": base.instructor_id,
                "engineer_id": base.engineer_id,
                "qa_id": base.qa_id,
            }
        )
        await repo.insert(
            MoStep,
            [
                {
                    "order_id": order_id,
                    "step_no": s["step_no"],
                    "process_id": s["process_id"],
                    **limits[s["step_no"]],
                }
                for s in steps
            ],
        )
    step = {"order_id": order_id, "step_no": step_no}
    record_id = await repo.insert_record(
        {
            "order_id": order_id,
            "recorder_id": base.engineer_id,
            "mfg_date": trace.last_at.date(),
            "batch_yield": trace.yield_pct,
        }
    )
    lots = await repo.list_lots(base.order_id)
    await repo.insert(BrMaterialUsage, [{**lot, "record_id": record_id} for lot in lots])

    people = {"operator_id": base.engineer_id, "verifier_id": base.qa_id}
    below = trace.yield_pct < trace.lower_limit
    await repo.insert(
        BrStep,
        [
            {
                **step,
                **people,
                "work_desc": "타정 및 외관 선별",
                "actual_output": trace.good_qty,
                "yield_pct": trace.yield_pct,
                "work_start": trace.first_at,
                "work_end": trace.last_at,
                "yield_basis_qty": trace.batch_size,
                "yield_basis_unit": base.batch_size_unit,
                "yield_basis_type": "제조지시 수량",
                "yield_out_reason": "선별 불량 폐기 후 수율 하한 미달" if below else None,
                "startup_waste_count": trace.startup_waste,
                "startup_waste_source": f"{trace.source} · waste",
                "reject_count": trace.rejected,
            }
        ],
    )
    await repo.insert(
        BrStep,
        [
            {
                **people,
                "order_id": order_id,
                "step_no": s["step_no"],
                "work_desc": s["process_name"],
                "work_start": trace.first_at - timedelta(hours=EARLIER_STEP_HOURS[s["step_no"]][0]),
                "work_end": trace.first_at - timedelta(hours=EARLIER_STEP_HOURS[s["step_no"]][1]),
            }
            for s in steps
            if s["step_no"] in EARLIER_STEP_HOURS
        ],
    )
    await repo.insert(BrStepEquipment, [{**step, "equipment_id": equipment_id}])
    await repo.insert(
        BrTabletingLog, [{**step, "equipment_id": equipment_id, **log} for log in trace.logs]
    )
    await repo.insert(
        BrStepLoss,
        [
            {
                **step,
                "loss_seq": seq,
                "loss_type": loss_type,
                "loss_qty": qty,
                "loss_unit": base.batch_size_unit,
                "scope_type": "STEP_TOTAL",
                "source_ref": f"{trace.source} · {column}",
            }
            for seq, loss_type, qty, column in (
                (1, "선별 불량", trace.rejected, "reject_qty_interval"),
                (2, "기타 폐기", trace.waste, "waste"),
            )
        ],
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
    await repo.insert_tableting_summary(
        order_id, step_no, weekend_run=trace.weekend_run, setup=trace.setup
    )
    return order_id
