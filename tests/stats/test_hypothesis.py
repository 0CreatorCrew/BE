import numpy as np
import pytest
from scipy import stats

from app.core.exceptions import StatsInputError
from app.core.stats import hypothesis
from app.schemas.stats import GroupSplit, MannWhitneyParams, SpearmanParams
from tests.stats.conftest import make_table


def test_holm_matches_hand_calculation() -> None:
    assert hypothesis.holm([0.01, 0.04, 0.03, 0.005]) == pytest.approx([0.03, 0.06, 0.06, 0.02])


def test_holm_caps_at_one_and_handles_empty() -> None:
    assert hypothesis.holm([0.6, 0.7]) == pytest.approx([1.0, 1.0])
    assert hypothesis.holm([]) == []
    with pytest.raises(ValueError):
        hypothesis.holm([float("nan")])


def test_spearman_matches_scipy_and_applies_holm(rng: np.random.Generator) -> None:
    n = 60
    y = rng.normal(size=n)
    strong = y + rng.normal(scale=0.3, size=n)
    noise = rng.normal(size=n)
    with_missing = noise.copy()
    with_missing[:5] = np.nan
    table = make_table({"strong": strong, "noise": noise, "missing": with_missing, "y": y})

    report = hypothesis.spearman(
        table, SpearmanParams(variables=["noise", "strong", "missing"], outcome="y")
    )

    assert report.m == 3
    assert report.results[0].variable == "strong"  # p_adjusted 오름차순
    by_name = {r.variable: r for r in report.results}
    expected = stats.spearmanr(strong, y)
    assert by_name["strong"].rho == pytest.approx(expected.statistic)
    assert by_name["strong"].significant
    # 결측은 pairwise로 뺀다
    assert by_name["missing"].n == n - 5
    assert by_name["missing"].rho == pytest.approx(stats.spearmanr(noise[5:], y[5:]).statistic)
    raw = [by_name[v].p_value for v in ["noise", "strong", "missing"]]
    assert [by_name[v].p_adjusted for v in ["noise", "strong", "missing"]] == pytest.approx(
        hypothesis.holm(raw)
    )


def test_spearman_skips_small_and_constant_variables(rng: np.random.Generator) -> None:
    n = 20
    sparse = [None] * 12 + list(rng.normal(size=8))
    table = make_table({"sparse": sparse, "const": [1.0] * n, "y": rng.normal(size=n)})
    report = hypothesis.spearman(table, SpearmanParams(variables=["sparse", "const"], outcome="y"))
    assert report.m == 0 and report.results == []
    assert {s.variable for s in report.skipped} == {"sparse", "const"}


def test_mann_whitney_threshold_split(rng: np.random.Generator) -> None:
    n = 80
    yield_pct = rng.normal(98, 1, size=n)
    low = yield_pct < 97.5
    force = np.where(low, 12.0, 10.0) + rng.normal(scale=0.5, size=n)  # 저수율이면 압축력이 큼
    unrelated = rng.normal(size=n)
    table = make_table({"force": force, "unrelated": unrelated, "yield_pct": yield_pct})

    report = hypothesis.mann_whitney(
        table,
        MannWhitneyParams(
            variables=["unrelated", "force"],
            groups=GroupSplit(column="yield_pct", threshold=97.5, case_when="below"),
        ),
    )

    assert report.n_case_rows == int(low.sum())
    assert report.n_control_rows == int((~low).sum())
    top = report.results[0]
    assert top.variable == "force" and top.significant
    expected = stats.mannwhitneyu(force[low], force[~low], alternative="two-sided")
    assert top.u_statistic == pytest.approx(expected.statistic)
    assert top.rank_biserial == pytest.approx(
        2 * expected.statistic / (low.sum() * (~low).sum()) - 1
    )
    assert top.rank_biserial > 0.9  # 사례 그룹 값이 크다 → 양수
    assert top.median_case > top.median_control


def test_mann_whitney_defaults_to_focus_vs_rest(rng: np.random.Generator) -> None:
    x = np.concatenate([rng.normal(5, 0.1, size=6), rng.normal(0, 1, size=30)])
    table = make_table({"x": x}, focus=[f"B{i:03d}" for i in range(6)])
    report = hypothesis.mann_whitney(table, MannWhitneyParams(variables=["x"]))
    assert (report.n_case_rows, report.n_control_rows) == (6, 30)
    assert report.results[0].rank_biserial == pytest.approx(1.0)


def test_mann_whitney_requires_groups_or_focus() -> None:
    table = make_table({"x": [1.0, 2.0, 3.0]})
    with pytest.raises(StatsInputError):
        hypothesis.mann_whitney(table, MannWhitneyParams(variables=["x"]))


def test_mann_whitney_skips_small_groups_and_warns_missing_group_value() -> None:
    table = make_table({"x": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0], "g": [0.0, 0.0, 1.0, 1.0, 1.0, None]})
    report = hypothesis.mann_whitney(
        table,
        MannWhitneyParams(
            variables=["x"], groups=GroupSplit(column="g", threshold=0.5, case_when="below")
        ),
    )
    assert report.m == 0
    assert report.skipped[0].variable == "x"
    assert any("결측 1행" in w for w in report.warnings)
