"""FeatureTable → numpy 변환. stats 모듈 공용.

결측(`None`, NaN)은 NaN으로 바꾼다. 구조 검증(열 길이, 중복 행 등)은 `FeatureTable` 자체가 하고,
여기서는 분석 옵션이 가리키는 변수가 표에 있는지를 검사한다.
"""

from collections.abc import Iterable

import numpy as np

from app.core.exceptions import StatsInputError
from app.schemas.stats import FeatureTable


def require(table: FeatureTable, names: Iterable[str]) -> None:
    """표에 없는 변수를 가리키면 StatsInputError."""
    missing = [name for name in names if name not in table.features]
    if missing:
        raise StatsInputError(f"Unknown variables: {missing}")


def column(table: FeatureTable, name: str) -> np.ndarray:
    """변수 하나를 float64 배열로. 결측은 NaN."""
    require(table, [name])
    return np.array(
        [np.nan if value is None else value for value in table.features[name]], dtype=np.float64
    )


def focus_mask(table: FeatureTable) -> np.ndarray:
    """focus 행이면 True인 bool 배열 (row_ids 순서)."""
    focus = set(table.focus_row_ids)
    return np.array([row_id in focus for row_id in table.row_ids], dtype=bool)


def is_constant(values: np.ndarray) -> bool:
    """결측이 없는 배열에서 값이 모두 같은지 (빈 배열 포함)."""
    return values.size == 0 or bool(np.all(values == values[0]))
