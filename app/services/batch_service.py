"""수율 대시보드 배치 카드: 공정 진행 상태, 지금 볼 공정, 같은 주성분 로트 배치 평균과의 비교."""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from math import ceil
from statistics import fmean
from typing import Any

from app.core import batch_variables
from app.core.exceptions import BatchNotFoundError
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.repositories.batch_repository import BatchRepository
from app.schemas.batch import (
    BatchCardResponse,
    BatchIncident,
    BatchStep,
    CurrentStep,
    LotComparison,
    LotComparisonRow,
    StepState,
)
from app.schemas.notification import TYPE_LABELS
from app.services.incident_report_service import judge
from app.services.report_workflow import CLOSED

type Row = Mapping[str, Any]

COMPARED_VARIABLES = (
    batch_variables.OUTCOME,
    "startup_waste_count",
    "setup_duration_min",
    "trial_run_count",
    "tbl_speed_mean",
    "ejection_max",
    "main_comp_force_mean",
)
"""같은 로트 평균과 비교하는 항목 (화면 순서). 이번 값과 평균이 모두 없으면 보여 주지 않는다."""

COUNT_UNIT = "정"
"""낱개로 세는 단위. 최소 양품 수를 올림한다."""


def step_state(step: Row, open_steps: Collection[int]) -> StepState:
    if step["step_no"] in open_steps:
        return "진행 중"
    if step["work_end"] is not None:
        return "완료"
    if step["work_start"] is not None:
        return "진행 중"
    # 작업 시각 없이 수율만 적재된 기록 (Lek 원본)
    return "수행 전" if step["yield_pct"] is None else "완료"


def current_step(steps: Sequence[Row], open_steps: Collection[int]) -> Row | None:
    """카드가 보여 줄 공정. 조건마다 가장 뒤 공정을 고른다."""
    for matches in (
        lambda s: s["step_no"] in open_steps,
        lambda s: step_state(s, ()) == "진행 중",
        lambda s: s["yield_pct"] is not None,
        lambda s: step_state(s, ()) == "완료",
    ):
        found = [s for s in steps if matches(s)]
        if found:
            return found[-1]
    return None


def good_quantities(step: Row) -> tuple[float | None, float | None]:
    """(최소 양품 수, 부족한 양품 수). 기록이 없으면 0으로 계산하지 않고 None."""
    basis: Decimal | None = step["yield_basis_qty"]
    if basis is None:
        return None, None
    minimum = basis * step["yield_lower_limit"] / 100
    if step["yield_basis_unit"] == COUNT_UNIT:
        minimum = Decimal(ceil(minimum))
    good: Decimal | None = step["actual_output"]
    short = None if good is None else max(minimum - good, Decimal(0))
    return float(minimum), None if short is None else float(short)


def compare_row(
    variable: str, label: str, unit: str | None, value: Any, others: Sequence[Any]
) -> LotComparisonRow | None:
    """비교 표 한 줄. 이번 값과 평균이 모두 없으면 None."""
    used = [float(v) for v in others if v is not None]
    if value is None and not used:
        return None
    mine = None if value is None else round(float(value), 3)
    average = round(fmean(used), 3) if used else None
    return LotComparisonRow(
        variable=variable,
        label=label,
        unit=unit,
        value=mine,
        average=average,
        diff=None if mine is None or average is None else round(mine - average, 3),
        n_used=len(used),
    )


class BatchService:
    def __init__(self, repository: BatchRepository, analysis: BatchAnalysisRepository) -> None:
        self._repository = repository
        self._analysis = analysis

    async def get_card(self, batch_no: str) -> BatchCardResponse:
        batch = await self._repository.get_batch(batch_no)
        if batch is None:
            raise BatchNotFoundError(batch_no)
        order_id = batch["order_id"]
        steps = await self._repository.list_steps(order_id)
        incidents = await self._repository.list_incidents(order_id, closed_status=CLOSED)
        open_steps = {i["step_no"] for i in incidents if i["status"] != CLOSED}
        step = current_step(steps, open_steps)

        current = comparison = None
        if step is not None:
            lots = list(
                dict.fromkeys(
                    r["material_lot_no"]
                    for r in await self._analysis.list_active_ingredient_lots([order_id])
                )
            )
            current = await self._current(order_id, step, lots)
            comparison = await self._compare_lot(batch, step, lots)
        return BatchCardResponse(
            order_id=order_id,
            batch_no=batch["batch_no"],
            product_code=batch["product_code"],
            product_name=batch["product_name"],
            incident=_incident(incidents[0]) if incidents else None,
            steps=_steps(steps, open_steps, current=step),
            current=current,
            lot_comparison=comparison,
        )

    async def _current(self, order_id: int, step: Row, lots: list[str]) -> CurrentStep:
        equipment = await self._analysis.list_step_equipment(
            order_ids=[order_id], process_id=step["process_id"]
        )
        value, lower, upper = (
            step["yield_pct"],
            step["yield_lower_limit"],
            step["yield_upper_limit"],
        )
        judgment = judge(value, lower, upper)
        minimum, short = good_quantities(step)
        return CurrentStep(
            step_no=step["step_no"],
            process_name=step["process_name"],
            yield_pct=value,
            yield_lower_limit=lower,
            yield_upper_limit=upper,
            judgment=judgment,
            shortfall_pct=lower - value if judgment == "하한 미달" else None,
            excess_pct=value - upper if judgment == "상한 초과" else None,
            min_good_qty=minimum,
            good_qty=step["actual_output"],
            short_qty=short,
            qty_unit=step["yield_basis_unit"],
            equipment=list(dict.fromkeys(r["equipment_name"] for r in equipment)),
            material_lots=lots,
            work_start=step["work_start"],
            work_end=step["work_end"],
        )

    async def _compare_lot(self, batch: Row, step: Row, lots: list[str]) -> LotComparison:
        order_id = batch["order_id"]
        same_lot = await self._repository.list_same_lot_orders(
            order_id, product_id=batch["product_id"]
        )
        rows = await self._analysis.get_batch_rows(
            order_ids=[order_id, *same_lot], process_id=step["process_id"]
        )
        mine = next(
            (r for r in rows if r["order_id"] == order_id and r["step_no"] == step["step_no"]), {}
        )
        # 배치마다 한 행, 수율이 기록된(끝난) 배치만
        others = {
            r["order_id"]: r
            for r in rows
            if r["order_id"] != order_id and r["yield_pct"] is not None
        }
        ordered = sorted(
            others.values(), key=lambda r: (r["work_start"] or datetime.max, r["order_id"])
        )
        result = []
        for name in COMPARED_VARIABLES if ordered else ():
            info = batch_variables.FIXED_VARIABLES[name]
            is_yield = name == batch_variables.OUTCOME
            label = f"{step['process_name']} 수율" if is_yield else info.label
            row = compare_row(name, label, info.unit, mine.get(name), [r[name] for r in ordered])
            if row is not None:
                result.append(row)
        return LotComparison(
            material_lots=lots, batch_nos=[r["batch_no"] for r in ordered], rows=result
        )


def _incident(row: Row) -> BatchIncident:
    return BatchIncident(
        incident_id=row["incident_id"],
        incident_no=row["incident_no"],
        incident_type=row["incident_type"],
        type_label=TYPE_LABELS.get(row["incident_type"], row["incident_type"]),
        status=row["status"],
    )


def _steps(
    steps: Sequence[Row], open_steps: Collection[int], *, current: Row | None
) -> list[BatchStep]:
    result: list[BatchStep] = []
    previous: int | None = None
    for step in steps:
        state = step_state(step, open_steps)
        result.append(
            BatchStep(
                **{k: step[k] for k in BatchStep.model_fields if k in step},
                state=state,
                on_hold=state == "수행 전" and previous in open_steps,
                is_current=step is current,
                judgment=judge(
                    step["yield_pct"], step["yield_lower_limit"], step["yield_upper_limit"]
                ),
            )
        )
        previous = step["step_no"]
    return result
