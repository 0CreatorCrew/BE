"""컨텍스트 조회 툴의 계산층.

서비스가 미리 적재한 InvestigationContext에서 값을 찾아 준다 (DB 조회 없음).

- `get_focus_batch`  — 조사 대상 배치 카드 값과 비교 범위
- `get_batch_values` — 여러 배치의 변수 값을 나란히 (유사 사례 비교 표) + 평소 값
- `get_batch_records` — 숫자가 아닌 기록 (설비, 주성분 로트, 정지 사유, 이탈 사유)
- `find_batches`     — 같은 주성분 로트·설비를 쓴 배치 찾기 (유사 사례 후보)

표 밖(다른 제품·공정, 기준 범위 밖 배치)은 볼 수 없다. 표에 없는 배치를 물으면 `ContextLookupError`.
"""

import difflib
import re
import statistics
from collections.abc import Sequence
from typing import Any

from app.agents.tools.analysis import _num, _resolve, _var
from app.core.exceptions import ContextLookupError
from app.schemas.investigation import InvestigationContext

MAX_BATCHES_PER_CALL = 10
_BATCH_PREFIX = re.compile(r"^\s*batch\s*", re.IGNORECASE)


def _normalize_batch(batch_no: str) -> str:
    """'Batch 851', ' 851 ' → '851'."""
    return _BATCH_PREFIX.sub("", batch_no).strip()


def _resolve_batches(ctx: InvestigationContext, batch_nos: Sequence[str]) -> list[str]:
    """표에 있는 배치만 통과. 없으면 이유를 구별해 `ContextLookupError(code=...)`.

    - `batch_not_found`: DB에 없는 배치 (컨텍스트를 만들 때 확인한 `missing_batch_nos`)
    - `batch_out_of_scope`: DB에는 있지만 표 범위 밖 (`excluded_batches`의 사유, 또는 최근 범위 밖)
    """
    if not batch_nos:
        raise ContextLookupError("batch_nos가 비었습니다.")
    resolved = list(dict.fromkeys(_normalize_batch(b) for b in batch_nos))
    if len(resolved) > MAX_BATCHES_PER_CALL:
        raise ContextLookupError(f"한 번에 {MAX_BATCHES_PER_CALL}개 배치까지 조회할 수 있습니다.")
    known = set(ctx.table.row_ids)
    for batch in resolved:
        if batch in known:
            continue
        if batch in ctx.missing_batch_nos:
            raise ContextLookupError(
                f"존재하지 않는 배치 '{batch}'. 제조 기록에 이 배치 번호가 없습니다.",
                code="batch_not_found",
            )
        if batch in ctx.excluded_batches:
            raise ContextLookupError(
                f"배치 '{batch}'는 분석 범위 밖입니다: {ctx.excluded_batches[batch]}. "
                f"표에는 {ctx.scope.product_code} · {ctx.scope.process_name} 배치만 있습니다.",
                code="batch_out_of_scope",
            )
        close = difflib.get_close_matches(batch, ctx.table.row_ids, n=3, cutoff=0.5)
        hint = f" 비슷한 번호: {close}." if close else ""
        raise ContextLookupError(
            f"분석 표에 없는 배치 '{batch}'.{hint} 표에는 {ctx.scope.product_code} · "
            f"{ctx.scope.process_name} 배치 {len(ctx.table.row_ids)}개만 있습니다.",
            code="batch_out_of_scope",
        )
    return resolved


def _scope_summary(ctx: InvestigationContext) -> dict[str, Any]:
    row_ids = ctx.table.row_ids
    return {
        "product_code": ctx.scope.product_code,
        "process_name": ctx.scope.process_name,
        "n_batches": len(row_ids),
        "n_reference_batches": ctx.scope.n_reference_batches,
        "first_batch": row_ids[0],
        "last_batch": row_ids[-1],
    }


async def get_focus_batch(ctx: InvestigationContext) -> dict[str, Any]:
    return {"focus": ctx.focus.model_dump(), "scope": _scope_summary(ctx)}


async def get_batch_values(
    ctx: InvestigationContext,
    *,
    batch_nos: Sequence[str],
    variables: Sequence[str] | None = None,
) -> dict[str, Any]:
    """배치별 값을 나란히. `usual`은 조사 대상 배치를 뺀 나머지 배치의 중앙값."""
    batches = _resolve_batches(ctx, batch_nos)
    names = [ctx.outcome, *ctx.factor_names()] if variables is None else _resolve(ctx, variables)
    table = ctx.table
    index = {row_id: i for i, row_id in enumerate(table.row_ids)}
    focus = set(table.focus_row_ids)

    rows = []
    for name in names:
        values = table.features[name]
        reference = [
            v
            for row_id, v in zip(table.row_ids, values, strict=True)
            if row_id not in focus and v is not None
        ]
        rows.append(
            {
                **_var(ctx, name),
                "values": {b: _num(values[index[b]]) for b in batches},
                "usual": _num(statistics.median(reference)) if reference else None,
            }
        )
    return {
        "batches": batches,
        "focus_batches": [b for b in batches if b in focus],
        "rows": rows,
        "note": "null = 기록 없음. usual = 조사 대상 배치를 뺀 비교 배치 중앙값",
    }


async def get_batch_records(
    ctx: InvestigationContext, *, batch_nos: Sequence[str]
) -> dict[str, Any]:
    batches = _resolve_batches(ctx, batch_nos)
    focus = set(ctx.table.focus_row_ids)
    records = []
    missing = []
    for batch in batches:
        facts = ctx.records.get(batch)
        if facts is None:
            missing.append(batch)
            continue
        records.append({**facts.model_dump(), "is_focus": batch in focus})
    return {
        "records": records,
        "not_loaded": missing,
        "note": "stop_reason·yield_out_reason가 null이면 기록 없음 (화면: 기록 없음)",
    }


async def find_batches(
    ctx: InvestigationContext,
    *,
    material_lot: str | None = None,
    equipment: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """같은 주성분 로트·설비를 쓴 배치. 조건은 AND. 결과는 표 순서(오래된 것부터)."""
    if material_lot is None and equipment is None:
        raise ContextLookupError("material_lot 또는 equipment 중 하나는 있어야 합니다.")
    if limit < 1:
        raise ContextLookupError("limit은 1 이상이어야 합니다.")
    focus = set(ctx.table.focus_row_ids)
    outcome = ctx.table.features[ctx.outcome]
    matches = []
    for i, batch in enumerate(ctx.table.row_ids):
        facts = ctx.records.get(batch)
        if facts is None:
            continue
        if material_lot is not None and material_lot not in facts.material_lots:
            continue
        if equipment is not None and equipment not in facts.equipment:
            continue
        matches.append(
            {
                "batch_no": batch,
                "is_focus": batch in focus,
                "material_lots": facts.material_lots,
                "equipment": facts.equipment,
                ctx.outcome: _num(outcome[i]),
            }
        )
    return {
        "criteria": {"material_lot": material_lot, "equipment": equipment},
        "outcome": _var(ctx, ctx.outcome),
        "batches": matches[-limit:],
        "n_matches_total": len(matches),
    }
