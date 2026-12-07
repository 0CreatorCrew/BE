"""에이전트에 넘길 배치 분석 컨텍스트를 만든다.

- `build_context(incident_id)`: RCA·CAPA — 발생보고서의 배치를 focus로.
- `build_batch_context(batch_nos)`: 물어보기(Chat) — 질문에 나온 배치 번호를 focus로.
  없는 배치·범위 밖 배치는 컨텍스트에 따로 남겨 툴이 "존재하지 않음"과 "범위 밖"을 구별하게 한다.

repository의 SQL 결과(배치 행, 원료 시험값, IPC 값)를 배치 × 변수 `FeatureTable`로 피벗하고
변수 카탈로그(`app.core.batch_variables`)로 이름·단위·6M을 붙인다.
에이전트 서비스는 이 결과를 그래프 입력 state에 넣고, 툴은 state에서 읽기만 한다.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Any

from app.core import batch_variables
from app.core.exceptions import BatchDataNotFoundError, IncidentNotFoundError
from app.repositories.batch_analysis_repository import BatchAnalysisRepository, Row
from app.schemas.investigation import (
    BatchContextSet,
    BatchFacts,
    ComparisonScope,
    FocusBatch,
    InvestigationContext,
    VariableInfo,
)
from app.schemas.stats import FeatureTable

DEFAULT_MAX_BATCHES = 200
DEFAULT_MAX_GROUPS = 3


def _group(rows: list[Row]) -> dict[int, list[str]]:
    """(order_id, 값) 행 → order_id별 값 목록 (중복 제거, 순서 유지)."""
    grouped: dict[int, list[str]] = defaultdict(list)
    for order_id, value in (tuple(row.values()) for row in rows):
        if value not in grouped[order_id]:
            grouped[order_id].append(value)
    return grouped


def _group_steps(rows: list[Row]) -> dict[str, list[Row]]:
    """find_batch_steps 행 → 배치 번호별 공정 단계 행."""
    grouped: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        grouped[row["batch_no"]].append(row)
    return grouped


def _pick_step(steps: list[Row], process_name: str | None) -> Row | None:
    """범위로 쓸 공정 단계.

    이름을 주면 그 공정, 아니면 수율이 기록된 첫 공정, 없으면 기록이 있는 첫 공정.
    """
    recorded = [s for s in steps if s["process_id"] is not None and s["has_step_record"]]
    if process_name is not None:
        named = [s for s in recorded if s["process_name"] == process_name]
        return named[0] if named else None
    with_yield = [s for s in recorded if s["yield_pct"] is not None]
    return (with_yield or recorded or [None])[0]


def _pick_anchor(
    batch_nos: list[str], steps_by_batch: dict[str, list[Row]], process_name: str | None
) -> Row | None:
    """범위 기준이 될 (배치, 공정) 행. 순서대로 처음 고를 수 있는 배치."""
    for batch in batch_nos:
        step = _pick_step(steps_by_batch.get(batch, []), process_name)
        if step is not None:
            return step
    return None


def _scope_check(steps: list[Row], anchor: Row, process_name: str | None) -> tuple[str | None, Row]:
    """대상 배치가 anchor 범위(같은 제품·공정 기록)에 들어가는지. (사유 | None, 그 공정 행).

    사유는 사용자가 지정한 공정 → 제품 → 범위 공정 순으로 본다 (가장 직접적인 이유를 알려 준다).
    """
    first = steps[0]
    recorded = [s for s in steps if s["process_id"] is not None and s["has_step_record"]]
    if process_name is not None and not any(s["process_name"] == process_name for s in recorded):
        return f"{process_name} 공정 기록 없음", first
    if first["product_id"] != anchor["product_id"]:
        return f"다른 제품 ({first['product_code']} {first['product_name']})", first
    same = [s for s in recorded if s["process_id"] == anchor["process_id"]]
    if not same:
        return f"{anchor['process_name']} 공정 기록 없음", first
    return None, same[0]


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


class InvestigationContextService:
    def __init__(self, repository: BatchAnalysisRepository) -> None:
        self._repository = repository

    async def build_context(
        self,
        incident_id: int,
        *,
        max_batches: int = DEFAULT_MAX_BATCHES,
        include_order_ids: Iterable[int] = (),
    ) -> InvestigationContext:
        """발생보고서의 배치를 focus로, 같은 제품·공정의 최근 끝난 배치 `max_batches`개를 기준으로.

        `include_order_ids`: 기준 범위 밖이어도 표에 넣을 배치 (CAPA 조치 후 배치 등).
        focus는 아니다.
        """
        focus_row = await self._repository.get_focus_batch(incident_id)
        if focus_row is None:
            raise IncidentNotFoundError(incident_id)
        return await self._assemble(
            focus_row,
            focus_batch_nos=[focus_row["batch_no"]],
            extra_order_ids=include_order_ids,
            max_batches=max_batches,
            keep_empty_columns=False,
        )

    async def list_next_batches(self, incident_id: int, *, limit: int) -> list[Row]:
        """발생보고서 배치 다음에 같은 제품·공정에서 만든 배치 (CAPA 유효성 평가의 조치 후 배치)."""
        focus_row = await self._repository.get_focus_batch(incident_id)
        if focus_row is None:
            raise IncidentNotFoundError(incident_id)
        return await self._repository.list_next_batches(focus_row, limit=limit)

    async def build_batch_context(
        self,
        batch_nos: Sequence[str],
        *,
        process_name: str | None = None,
        max_batches: int = DEFAULT_MAX_BATCHES,
    ) -> InvestigationContext:
        """배치 번호로 만든 컨텍스트 (물어보기).

        - 범위: 요청 순서상 처음 찾은 배치의 제품 × 공정(`process_name`이 있으면 그 공정,
          없으면 수율이 기록된 공정). 같은 제품·공정의 최근 배치 `max_batches`개 + 대상 배치.
        - focus 행(`focus_row_ids`): 범위 안의 대상 배치 전부. `focus`(배치 카드)는 그중 첫 배치.
        - 대상 배치가 없거나 하나도 못 찾으면 가장 최근 배치의 범위로 만들고 focus 행은 비운다.
        - DB에 없는 번호 → `missing_batch_nos`, 다른 제품·공정 기록 없음 → `excluded_batches`.
        - 값이 하나도 없는 고정 열도 남긴다 (측정값 누락을 "알 수 없는 변수"와 구별하기 위해).
        """
        requested = list(dict.fromkeys(b.strip() for b in batch_nos if b.strip()))
        steps_by_batch = _group_steps(await self._repository.find_batch_steps(requested))
        missing = [b for b in requested if b not in steps_by_batch]
        targets = [b for b in requested if b in steps_by_batch]

        anchor = _pick_anchor(targets, steps_by_batch, process_name)
        if anchor is None:
            anchor = await self._latest_anchor(process_name)

        in_scope: list[Row] = []
        excluded: dict[str, str] = {}
        for batch in targets:
            reason, step = _scope_check(steps_by_batch[batch], anchor, process_name)
            if reason is None:
                in_scope.append(step)
            else:
                excluded[batch] = reason

        focus_row = in_scope[0] if in_scope else anchor
        ctx = await self._assemble(
            focus_row,
            focus_batch_nos=[row["batch_no"] for row in in_scope],
            extra_order_ids=[row["order_id"] for row in in_scope],
            max_batches=max_batches,
            keep_empty_columns=True,
        )
        return ctx.model_copy(update={"missing_batch_nos": missing, "excluded_batches": excluded})

    async def build_batch_contexts(
        self,
        batch_nos: Sequence[str],
        *,
        process_name: str | None = None,
        max_groups: int = DEFAULT_MAX_GROUPS,
        max_batches: int = DEFAULT_MAX_BATCHES,
    ) -> BatchContextSet:
        """여러 제품의 배치를 함께 다룰 때 (물어보기 세션의 관심 배치).

        - 배치를 (제품, 공정) 그룹으로 묶고 그룹마다 `build_batch_context`와 같은 방식으로
          컨텍스트를 만든다. 공정은 `process_name`이 있으면 그 공정, 없으면 수율이 기록된 공정.
        - 그룹은 요청 순서로 최대 `max_groups`개. 넘치는 배치와 그 공정 기록이 없는 배치는
          `excluded_batches`, DB에 없는 번호는 `missing_batch_nos`.
        - 대상이 없으면 빈 세트 (지식 질문처럼 배치 데이터가 필요 없는 경우, 빈 DB 포함).
        """
        requested = list(dict.fromkeys(b.strip() for b in batch_nos if b.strip()))
        if not requested:
            return BatchContextSet()
        steps_by_batch = _group_steps(await self._repository.find_batch_steps(requested))
        missing = [b for b in requested if b not in steps_by_batch]

        groups: dict[tuple[int, int], list[Row]] = {}
        excluded: dict[str, str] = {}
        for batch in (b for b in requested if b in steps_by_batch):
            step = _pick_step(steps_by_batch[batch], process_name)
            if step is None:
                excluded[batch] = f"{process_name or '분석할'} 공정 기록 없음"
                continue
            key = (step["product_id"], step["process_id"])
            if key not in groups and len(groups) >= max_groups:
                excluded[batch] = f"한 번에 다룰 수 있는 제품·공정 {max_groups}개 초과"
                continue
            groups.setdefault(key, []).append(step)

        contexts = []
        for steps in groups.values():
            ctx = await self._assemble(
                steps[0],
                focus_batch_nos=[row["batch_no"] for row in steps],
                extra_order_ids=[row["order_id"] for row in steps],
                max_batches=max_batches,
                keep_empty_columns=True,
            )
            contexts.append(
                ctx.model_copy(update={"missing_batch_nos": missing, "excluded_batches": excluded})
            )
        return BatchContextSet(
            contexts=contexts, missing_batch_nos=missing, excluded_batches=excluded
        )

    async def _latest_anchor(self, process_name: str | None) -> Row:
        """대상 배치로 범위를 못 정하면 가장 최근 배치의 범위. 공정 이름은 가능하면 따른다."""
        latest = await self._repository.get_latest_batch_no()
        if latest is None:
            raise BatchDataNotFoundError()
        steps = _group_steps(await self._repository.find_batch_steps([latest]))
        anchor = _pick_anchor([latest], steps, process_name) or _pick_anchor([latest], steps, None)
        if anchor is None:
            raise BatchDataNotFoundError()
        return anchor

    async def _assemble(
        self,
        focus_row: Row,
        *,
        focus_batch_nos: list[str],
        extra_order_ids: Iterable[int],
        max_batches: int,
        keep_empty_columns: bool,
    ) -> InvestigationContext:
        """focus 행(배치·제품·공정)을 기준으로 표·변수·기록을 모은다."""
        process_id = focus_row["process_id"]
        batch_rows = await self._batch_rows(focus_row, max_batches, extra_order_ids)
        order_ids = [row["order_id"] for row in batch_rows]
        lots = _group(await self._repository.list_active_ingredient_lots(order_ids))
        equipment = _group(
            await self._repository.list_step_equipment(order_ids=order_ids, process_id=process_id)
        )
        material_rows = await self._repository.list_material_test_values(order_ids)
        ipc_rows = await self._repository.list_ipc_values(
            order_ids=order_ids, process_id=process_id
        )

        # 발생보고서 행은 보고된 설비(equipment_name 키)를 그대로 쓴다.
        # 배치 번호 행에는 그 키가 없으므로 그 공정에서 쓴 첫 설비를 배치 카드에 보인다.
        if "equipment_name" not in focus_row:
            focus_equipment = equipment.get(focus_row["order_id"], [])
            first_equipment = focus_equipment[0] if focus_equipment else None
            focus_row = {**focus_row, "equipment_name": first_equipment}
        focus = self._focus_batch(focus_row, lots.get(focus_row["order_id"], []))
        table, variables = self._pivot(
            batch_rows, material_rows, ipc_rows, focus_batch_nos, keep_empty_columns
        )
        records = {
            row["batch_no"]: BatchFacts(
                batch_no=row["batch_no"],
                work_start=row["work_start"],
                work_end=row["work_end"],
                equipment=equipment.get(row["order_id"], []),
                material_lots=lots.get(row["order_id"], []),
                yield_out_reason=row["yield_out_reason"],
                stop_reason=row["stop_reason"],
                startup_waste_source=row["startup_waste_source"],
            )
            for row in batch_rows
        }
        return InvestigationContext(
            focus=focus,
            table=table,
            variables=variables,
            outcome=batch_variables.OUTCOME,
            scope=ComparisonScope(
                product_code=focus.product_code,
                process_name=focus.process_name,
                n_reference_batches=len(table.row_ids) - len(table.focus_row_ids),
                batch_nos=table.row_ids,
            ),
            records=records,
        )

    @staticmethod
    def _focus_batch(row: Row, lots: list[str]) -> FocusBatch:
        yield_pct: Decimal | None = row["yield_pct"]
        lower: Decimal = row["yield_lower_limit"]
        shortfall = None if yield_pct is None else max(lower - yield_pct, Decimal(0))
        return FocusBatch(
            **{k: row[k] for k in FocusBatch.model_fields if k in row},
            shortfall_pct=shortfall,
            material_lots=lots,
        )

    async def _batch_rows(
        self, focus_row: Row, max_batches: int, include_order_ids: Iterable[int]
    ) -> list[Row]:
        process_id = focus_row["process_id"]
        recent = await self._repository.list_recent_batch_rows(
            product_id=focus_row["product_id"], process_id=process_id, limit=max_batches
        )
        have = {row["order_id"] for row in recent}
        extra_ids = [i for i in {focus_row["order_id"], *include_order_ids} if i not in have]
        extra = await self._repository.get_batch_rows(order_ids=extra_ids, process_id=process_id)
        # 한 배치에 같은 공정이 둘 이상이면 앞의 것만. 표는 order_id(적재·생산 순) 오름차순.
        rows: dict[int, Row] = {}
        for row in [*recent, *extra]:
            rows.setdefault(row["order_id"], row)
        return [rows[k] for k in sorted(rows)]

    @staticmethod
    def _pivot(
        batch_rows: list[Row],
        material_rows: list[Row],
        ipc_rows: list[Row],
        focus_batch_nos: list[str],
        keep_empty_columns: bool,
    ) -> tuple[FeatureTable, dict[str, VariableInfo]]:
        row_ids = [row["batch_no"] for row in batch_rows]
        index = {row["order_id"]: i for i, row in enumerate(batch_rows)}
        n = len(row_ids)

        features: dict[str, list[float | None]] = {}
        variables: dict[str, VariableInfo] = {}
        for name, info in batch_variables.FIXED_VARIABLES.items():
            values = [_to_float(row.get(name)) for row in batch_rows]
            # 값이 하나도 없는 열은 뺀다 (결과 변수는 항상 둔다). 물어보기는 남겨서 '기록 없음'으로.
            if (
                keep_empty_columns
                or name == batch_variables.OUTCOME
                or any(v is not None for v in values)
            ):
                features[name] = values
                variables[name] = info

        for rows, make in (
            (material_rows, batch_variables.material_variable),
            (ipc_rows, batch_variables.ipc_variable),
        ):
            for row in rows:
                info = make(row["item_code"], row["item_name"], row["unit"])
                if info.name not in features:
                    features[info.name] = [None] * n
                    variables[info.name] = info
                features[info.name][index[row["order_id"]]] = _to_float(row["value"])

        table = FeatureTable(
            row_ids=row_ids,
            features=features,
            units={name: info.unit for name, info in variables.items() if info.unit},
            focus_row_ids=[b for b in focus_batch_nos if b in row_ids],
        )
        return table, variables
