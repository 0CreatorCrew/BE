"""RCA·CAPA 에이전트에 넘길 사건 단위 분석 컨텍스트를 만든다.

repository의 SQL 결과(배치 행, 원료 시험값, IPC 값)를 배치 × 변수 `FeatureTable`로 피벗하고
변수 카탈로그(`app.core.batch_variables`)로 이름·단위·6M을 붙인다.
에이전트 서비스는 이 결과를 그래프 입력 state에 넣고, 툴은 state에서 읽기만 한다.
"""

from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from app.core import batch_variables
from app.core.exceptions import IncidentNotFoundError
from app.repositories.batch_analysis_repository import BatchAnalysisRepository, Row
from app.schemas.investigation import (
    ComparisonScope,
    FocusBatch,
    InvestigationContext,
    VariableInfo,
)
from app.schemas.stats import FeatureTable

DEFAULT_MAX_BATCHES = 200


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
        focus = self._focus_batch(
            focus_row, await self._repository.list_active_ingredient_lots(focus_row["order_id"])
        )

        batch_rows = await self._batch_rows(focus, max_batches, include_order_ids)
        order_ids = [row["order_id"] for row in batch_rows]
        material_rows = await self._repository.list_material_test_values(order_ids)
        ipc_rows = await self._repository.list_ipc_values(
            order_ids=order_ids, process_id=focus.process_id
        )

        table, variables = self._pivot(batch_rows, material_rows, ipc_rows, focus.batch_no)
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
        self, focus: FocusBatch, max_batches: int, include_order_ids: Iterable[int]
    ) -> list[Row]:
        recent = await self._repository.list_recent_batch_rows(
            product_id=focus.product_id, process_id=focus.process_id, limit=max_batches
        )
        have = {row["order_id"] for row in recent}
        extra_ids = [i for i in {focus.order_id, *include_order_ids} if i not in have]
        extra = await self._repository.get_batch_rows(
            order_ids=extra_ids, process_id=focus.process_id
        )
        # 한 배치에 같은 공정이 둘 이상이면 앞의 것만. 표는 order_id(적재·생산 순) 오름차순.
        rows: dict[int, Row] = {}
        for row in [*recent, *extra]:
            rows.setdefault(row["order_id"], row)
        return [rows[k] for k in sorted(rows)]

    @staticmethod
    def _pivot(
        batch_rows: list[Row], material_rows: list[Row], ipc_rows: list[Row], focus_batch_no: str
    ) -> tuple[FeatureTable, dict[str, VariableInfo]]:
        row_ids = [row["batch_no"] for row in batch_rows]
        index = {row["order_id"]: i for i, row in enumerate(batch_rows)}
        n = len(row_ids)

        features: dict[str, list[float | None]] = {}
        variables: dict[str, VariableInfo] = {}
        for name, info in batch_variables.FIXED_VARIABLES.items():
            values = [_to_float(row.get(name)) for row in batch_rows]
            # 값이 하나도 없는 열은 뺀다 (결과 변수는 항상 둔다)
            if name == batch_variables.OUTCOME or any(v is not None for v in values):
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
            focus_row_ids=[focus_batch_no] if focus_batch_no in row_ids else [],
        )
        return table, variables
