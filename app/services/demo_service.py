"""라이브 시연 배치 적재 (`POST /demo/batches/{batch_no}`).

`data/dump.sql` 2·3단계(851·852)를 psql 없이 API로 넣는다. 타정 기록은 같은 CSV에서 읽고,
제품·캠페인·담당자·설비·원료 로트·공정 목록은 먼저 적재된 배치 850의 것을 그대로 쓴다.
수율이 하한·상한을 벗어나면 담당 공정 엔지니어·품질 담당자에게 수율 일탈 알림을 만든다.
한 번의 호출이 트랜잭션 하나라, 실패하면 아무것도 남지 않는다.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import anyio

from app.core.exceptions import DemoBatchNotFoundError, DemoConflictError
from app.db import Database
from app.models import (
    BrIpcResult,
    BrMaterialUsage,
    BrStep,
    BrStepEquipment,
    BrStepLoss,
    BrTabletingLog,
    MoStep,
)
from app.repositories.demo_repository import DemoRepository
from app.repositories.notification_repository import NotificationRepository
from app.schemas.demo import DemoBatchLoaded
from app.schemas.incident import YieldJudgment
from app.schemas.notification import DEVIATION, YieldEventRequest
from app.services.demo_source import SOURCE_REF, DemoTrace, read_trace
from app.services.incident_report_service import judge
from app.services.notification_service import notify_yield

logger = logging.getLogger(__name__)

BASELINE_BATCH = "850"
"""제품·담당자 등을 가져오는 배치이자 수율을 비교하는 정상 배치."""
INCIDENT_BATCH = "851"
PREVIOUS_BATCH = {INCIDENT_BATCH: BASELINE_BATCH, "852": INCIDENT_BATCH}
"""시연 배치 → 먼저 적재돼 있어야 하는 배치. 여기 있는 배치만 적재·삭제할 수 있다."""
TABLETING = "타정"
DEVIATED: tuple[YieldJudgment, ...] = ("하한 미달", "상한 초과")
EARLIER_STEP_HOURS = {1: (6, 5), 2: (4, 1)}
"""타정 전에 끝난 공정(칭량·혼합)의 시작·종료가 타정 시작 몇 시간 전인지."""


class DemoService:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def load(self, batch_no: str) -> DemoBatchLoaded:
        if batch_no not in PREVIOUS_BATCH:
            raise DemoBatchNotFoundError(batch_no, PREVIOUS_BATCH)
        trace = await anyio.to_thread.run_sync(
            lambda: read_trace(batch_no, with_trial=batch_no == INCIDENT_BATCH)
        )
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
            batch = await _insert_batch(repo, batch_no, trace)
            notified = await _detect(NotificationRepository(session), batch)
        logger.info("demo batch loaded", extra={"batch_no": batch_no})
        return DemoBatchLoaded(
            batch_no=batch_no,
            order_id=batch.order_id,
            process_name=TABLETING,
            yield_pct=batch.yield_pct,
            yield_lower_limit=batch.lower,
            yield_upper_limit=batch.upper,
            judgment=batch.judgment,
            notified=notified,
        )


@dataclass(frozen=True)
class InsertedBatch:
    """막 적재한 배치의 수율 공정."""

    order_id: int
    step_no: int
    yield_pct: Decimal
    lower: Decimal
    upper: Decimal | None

    @property
    def judgment(self) -> YieldJudgment:
        return judge(self.yield_pct, self.lower, self.upper)


async def _detect(notifications: NotificationRepository, batch: InsertedBatch) -> list[int]:
    """수율을 하한·상한과 대조해 벗어났으면 담당 공정 엔지니어·품질 담당자에게 알린다."""
    if batch.judgment not in DEVIATED:
        return []
    result = await notify_yield(
        notifications,
        YieldEventRequest(
            notification_type=DEVIATION,
            order_id=batch.order_id,
            step_no=batch.step_no,
            yield_pct=batch.yield_pct,
        ),
    )
    return [n.recipient_id for n in result.notifications]


async def _insert_batch(repo: DemoRepository, batch_no: str, trace: DemoTrace) -> InsertedBatch:
    """제조지시부터 타정 요약까지 배치 기록 전부."""
    base = await repo.get_order(BASELINE_BATCH)
    steps = await repo.list_steps(base.order_id) if base is not None else []
    tableting = next((s for s in steps if s["process_name"] == TABLETING), None)
    equipment_id = (
        await repo.get_equipment_id(base.order_id, tableting["step_no"])
        if base is not None and tableting is not None
        else None
    )
    item_ids = await repo.ipc_item_ids()
    if (
        base is None
        or tableting is None
        or equipment_id is None
        or not {r["item_code"] for r in trace.ipc} <= item_ids.keys()
    ):
        raise DemoConflictError(
            f"배치 {BASELINE_BATCH}의 시연 데이터가 없습니다. "
            "1단계 시연 데이터를 먼저 적재해 주세요."
        )

    step_no = tableting["step_no"]
    order_id = await repo.insert_order(
        {
            "batch_no": batch_no,
            "campaign_id": base.campaign_id,
            "ps_id": base.ps_id,
            "batch_size": trace.batch_size,
            "batch_size_unit": base.batch_size_unit,
            "source_type": base.source_type,
            "instructor_id": base.instructor_id,
            "instructed_date": trace.first_at.date() - timedelta(days=1),
            "engineer_id": base.engineer_id,
            "qa_id": base.qa_id,
        }
    )
    step = {"order_id": order_id, "step_no": step_no}
    await repo.insert(
        MoStep,
        [
            {
                "order_id": order_id,
                "step_no": s["step_no"],
                "process_id": s["process_id"],
                "yield_lower_limit": trace.lower_limit,
                "yield_upper_limit": s["yield_upper_limit"],
            }
            for s in steps
        ],
    )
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
                "work_desc": "타정 및 깨짐 선별",
                "actual_output": trace.good_qty,
                "yield_pct": trace.yield_pct,
                "work_start": trace.first_at,
                "work_end": trace.last_at,
                "yield_basis_qty": trace.batch_size,
                "yield_basis_unit": base.batch_size_unit,
                "yield_basis_type": "제조지시 수량",
                "yield_out_reason": "깨짐 선별 후 수율 하한 미달" if below else None,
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
                "loss_seq": 1,
                "loss_type": "깨짐",
                "loss_qty": trace.chipped,
                "loss_unit": base.batch_size_unit,
                "scope_type": "STEP_TOTAL",
                "source_ref": SOURCE_REF,
            }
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
    await repo.insert_tableting_summary(order_id, step_no, weekend_run=trace.weekend_run)
    return InsertedBatch(
        order_id=order_id,
        step_no=step_no,
        yield_pct=trace.yield_pct,
        lower=trace.lower_limit,
        upper=tableting["yield_upper_limit"],
    )
