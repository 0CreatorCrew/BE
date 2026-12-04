import json
import logging

import numpy as np
import pytest

from app.core.exceptions import StatsInputError
from app.core.logging_config import JsonFormatter
from app.core.stats import hypothesis, outliers, runner
from app.schemas.stats import OutlierParams, RfShapParams, SpearmanParams
from tests.stats.conftest import make_table

pytestmark = pytest.mark.anyio

SECRET_VARIABLE = "secret_variable_name"
SECRET_VALUE = 123456.789


@pytest.fixture
def table(rng: np.random.Generator):
    n = 40
    x = rng.normal(size=n)
    x[0] = SECRET_VALUE
    return make_table({SECRET_VARIABLE: x, "y": rng.normal(size=n)}, focus=["B000"])


async def test_async_results_match_sync(table) -> None:
    params = OutlierParams(variables=[SECRET_VARIABLE])
    assert await runner.run_outliers(table, params) == outliers.score_outliers(table, params)

    sp = SpearmanParams(variables=[SECRET_VARIABLE], outcome="y")
    assert await runner.run_spearman(table, sp) == hypothesis.spearman(table, sp)


async def test_log_has_metadata_only(table, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="app.core.stats.runner"):
        await runner.run_rf_shap(table, RfShapParams(outcome="y", n_estimators=20))

    (record,) = [r for r in caplog.records if r.message == "stats analysis finished"]
    assert record.method == "rf_shap"
    assert record.n_rows == 40 and record.n_variables == 1
    line = JsonFormatter().format(record)
    assert SECRET_VARIABLE not in line
    assert str(SECRET_VALUE) not in line
    assert "duration_ms" in json.loads(line)


async def test_failure_is_logged_and_reraised(table, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="app.core.stats.runner"):
        with pytest.raises(StatsInputError):
            await runner.run_outliers(table, OutlierParams(variables=["missing_var"]))

    (record,) = [r for r in caplog.records if r.message == "stats analysis failed"]
    assert record.error_type == "StatsInputError"
    assert "missing_var" not in JsonFormatter().format(record)
