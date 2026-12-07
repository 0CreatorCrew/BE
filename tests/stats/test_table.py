import pytest
from pydantic import ValidationError

from app.core.exceptions import StatsInputError
from app.core.stats import outliers, table
from app.schemas.stats import FeatureTable, OutlierParams, SpearmanParams


def test_column_converts_missing_to_nan() -> None:
    t = FeatureTable(row_ids=["a", "b", "c"], features={"x": [1, None, float("nan")]})
    col = table.column(t, "x")
    assert col[0] == 1.0
    assert col[1] != col[1] and col[2] != col[2]  # NaN


def test_focus_mask_follows_row_order() -> None:
    t = FeatureTable(row_ids=["a", "b", "c"], features={"x": [1, 2, 3]}, focus_row_ids=["c"])
    assert table.focus_mask(t).tolist() == [False, False, True]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"row_ids": ["a", "b"], "features": {"x": [1.0]}},  # 열 길이 불일치
        {"row_ids": ["a", "a"], "features": {"x": [1.0, 2.0]}},  # 행 중복
        {"row_ids": ["a"], "features": {"x": [float("inf")]}},  # 무한대
        {"row_ids": ["a"], "features": {"x": [1.0]}, "focus_row_ids": ["z"]},  # 없는 focus
        {"row_ids": ["a"], "features": {"x": [1.0]}, "units": {"y": "kN"}},  # 없는 변수의 단위
        {"row_ids": ["a"], "features": {}},  # 변수 없음
    ],
)
def test_invalid_table_is_rejected(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        FeatureTable(**kwargs)


@pytest.mark.parametrize(
    "build",
    [
        lambda: OutlierParams(variables=["x", "x"]),
        lambda: OutlierParams(variables=[]),
        lambda: SpearmanParams(variables=["x", "y"], outcome="y"),
    ],
)
def test_invalid_params_are_rejected(build) -> None:
    with pytest.raises(ValidationError):
        build()


def test_unknown_variable_raises_stats_input_error() -> None:
    t = FeatureTable(row_ids=["a"], features={"x": [1.0]})
    with pytest.raises(StatsInputError, match="nope"):
        outliers.score_outliers(t, OutlierParams(variables=["x", "nope"]))
