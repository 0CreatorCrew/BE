import numpy as np
import pytest

from app.core.stats import outliers
from app.schemas.stats import OutlierParams
from tests.stats.conftest import make_table


def test_focus_row_is_compared_against_other_rows(rng: np.random.Generator) -> None:
    x = rng.normal(10, 1, size=50)
    x[0] = 20.0
    report = outliers.score_outliers(
        make_table({"x": x}, focus=["B000"]), OutlierParams(variables=["x"])
    )

    assert report.mode == "focus"
    (var,) = report.variables
    ref = x[1:]  # leave-out: focus 행은 기준 분포에서 빠진다
    assert var.n_ref == 49
    assert var.ref_mean == pytest.approx(ref.mean())
    assert var.ref_std == pytest.approx(ref.std(ddof=1))
    q1, q3 = np.percentile(ref, [25, 75])
    assert var.upper_fence == pytest.approx(q3 + 1.5 * (q3 - q1))

    (finding,) = var.findings
    assert finding.row_id == "B000"
    assert finding.z == pytest.approx((20.0 - ref.mean()) / ref.std(ddof=1))
    assert finding.z_outlier and finding.iqr_outlier


def test_normal_focus_row_is_not_flagged(rng: np.random.Generator) -> None:
    x = rng.normal(10, 1, size=50)
    x[0] = 10.0
    report = outliers.score_outliers(
        make_table({"x": x}, focus=["B000"]), OutlierParams(variables=["x"])
    )
    (finding,) = report.variables[0].findings
    assert not finding.z_outlier and not finding.iqr_outlier


def test_screen_mode_returns_only_flagged_rows(rng: np.random.Generator) -> None:
    x = rng.normal(0, 1, size=200)
    x[[5, 7]] = [15.0, -12.0]
    report = outliers.score_outliers(make_table({"x": x}), OutlierParams(variables=["x"]))

    assert report.mode == "screen"
    findings = report.variables[0].findings
    assert findings[0].row_id == "B005"  # |z| 내림차순
    assert {"B005", "B007"} <= {f.row_id for f in findings}
    assert all(f.z_outlier or f.iqr_outlier for f in findings)


def test_constant_reference_has_no_z() -> None:
    report = outliers.score_outliers(
        make_table({"x": [5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 9.0]}, focus=["B006"]),
        OutlierParams(variables=["x"]),
    )
    finding = report.variables[0].findings[0]
    assert finding.z is None and not finding.z_outlier
    assert finding.iqr_outlier
    assert any("표준편차가 0" in w for w in report.warnings)


def test_small_reference_is_skipped_and_missing_focus_value_is_warned() -> None:
    table = make_table(
        {"few": [1.0, 2.0, None, None, None, None, 3.0], "x": [None, 1, 2, 3, 4, 5, 6]},
        focus=["B000"],
    )
    report = outliers.score_outliers(table, OutlierParams(variables=["few", "x"]))

    assert [s.variable for s in report.skipped] == ["few"]
    assert report.variables[0].variable == "x"
    assert report.variables[0].findings == []
    assert any("B000" in w for w in report.warnings)
