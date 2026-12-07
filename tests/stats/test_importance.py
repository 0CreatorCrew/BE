import numpy as np
import pytest

from app.core.exceptions import StatsInputError
from app.core.stats import importance
from app.schemas.stats import RfShapParams, RfTask
from tests.stats.conftest import make_table


@pytest.fixture
def driver_table(rng: np.random.Generator):
    n = 200
    x1, x2, x3 = rng.normal(size=(3, n))
    x1[0] = 4.0  # focus 배치: x1이 크게 벗어남
    y = 3 * x1 + rng.normal(scale=0.5, size=n)
    x2_missing = x2.copy()
    x2_missing[10:15] = np.nan
    return make_table({"x1": x1, "x2": x2_missing, "x3": x3, "y": y}, focus=["B000"])


def test_planted_driver_ranks_first(driver_table) -> None:
    report = importance.rf_shap(driver_table, RfShapParams(outcome="y", n_estimators=100))

    assert report.n_rows == 200 and report.n_variables == 3
    assert report.oob_metric == "r2" and report.oob_score > 0.7
    assert report.importances[0].variable == "x1"
    assert report.importances[0].direction == "increases"
    assert [i.rank for i in report.importances] == [1, 2, 3]
    assert any("x2: 결측 5행" in w for w in report.warnings)

    (focus,) = report.focus
    assert focus.row_id == "B000"
    assert focus.contributions[0].variable == "x1"
    assert focus.contributions[0].value == pytest.approx(4.0)
    assert focus.contributions[0].shap > 0


def test_result_is_reproducible(driver_table) -> None:
    params = RfShapParams(outcome="y", n_estimators=50)
    assert importance.rf_shap(driver_table, params) == importance.rf_shap(driver_table, params)


def test_classification_uses_positive_class(rng: np.random.Generator) -> None:
    n = 200
    x1, x2 = rng.normal(size=(2, n))
    label = (x1 > 0).astype(float)
    report = importance.rf_shap(
        make_table({"x1": x1, "x2": x2, "bad": label}, focus=["B000"]),
        RfShapParams(outcome="bad", task=RfTask.CLASSIFICATION, n_estimators=50),
    )
    assert report.oob_metric == "accuracy"
    assert report.importances[0].variable == "x1"
    assert report.importances[0].direction == "increases"  # x1이 클수록 bad=1 확률이 오른다
    assert 0.0 <= report.focus[0].predicted <= 1.0


def test_small_table_warns(rng: np.random.Generator) -> None:
    n = 12
    x = rng.normal(size=(8, n))
    features = {f"x{j}": x[j] for j in range(8)}
    features["y"] = x[0] + rng.normal(scale=0.1, size=n)
    report = importance.rf_shap(make_table(features), RfShapParams(outcome="y", n_estimators=20))
    assert any("< 30" in w for w in report.warnings)
    assert any("2배 미만" in w for w in report.warnings)


def test_constant_variable_is_skipped(rng: np.random.Generator) -> None:
    n = 40
    x = rng.normal(size=n)
    report = importance.rf_shap(
        make_table({"x": x, "const": [1.0] * n, "y": x}),
        RfShapParams(outcome="y", n_estimators=20),
    )
    assert [s.variable for s in report.skipped] == ["const"]
    assert [i.variable for i in report.importances] == ["x"]


@pytest.mark.parametrize(
    ("features", "params", "match"),
    [
        ({"x": list(range(5)), "y": list(range(5))}, RfShapParams(outcome="y"), "at least"),
        ({"x": list(range(20)), "y": [1.0] * 20}, RfShapParams(outcome="y"), "constant"),
        (
            {"x": list(range(20)), "y": [2.0] * 10 + [0.0] * 10},
            RfShapParams(outcome="y", task=RfTask.CLASSIFICATION),
            "0/1",
        ),
    ],
)
def test_unanalyzable_input_raises(features: dict, params: RfShapParams, match: str) -> None:
    with pytest.raises(StatsInputError, match=match):
        importance.rf_shap(make_table(features), params)
