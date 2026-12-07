"""통계 툴 계산층. 컨텍스트를 직접 넘겨 호출한다 (state·LangChain 무관)."""

import pytest

from app.agents.tools import analysis
from app.core.exceptions import StatsInputError
from app.schemas.investigation import InvestigationContext
from app.schemas.stats import GroupSplit
from tests.agents.tools.conftest import FOCUS, N_ROWS, make_context

pytestmark = pytest.mark.anyio


async def test_list_variables(ctx: InvestigationContext) -> None:
    result = await analysis.list_variables(ctx)

    assert result["focus_batches"] == [FOCUS]
    assert result["outcome"] == "yield_pct"
    assert result["scope"] == "13 · 타정 · 비교 129배치"
    by_name = {v["variable"]: v for v in result["variables"]}
    assert by_name["setup_duration_min"]["label"] == "셋업 시간"
    assert by_name["setup_duration_min"]["category_6m"] == "방법"
    assert by_name["api_water"]["source_system"] == "LIMS"
    assert by_name["setup_stop_min"]["n_present"] == 1


async def test_list_variables_by_category(ctx: InvestigationContext) -> None:
    result = await analysis.list_variables(ctx, category_6m="설비")

    assert {v["variable"] for v in result["variables"]} == {"ejection_max", "setup_stop_min"}


async def test_compare_to_usual_orders_by_deviation(ctx: InvestigationContext) -> None:
    result = await analysis.compare_to_usual(ctx)

    top = result["rows"][0]
    assert top["variable"] == "setup_duration_min"
    assert top["batch"] == FOCUS
    assert top["current"] == 212.0
    assert 40 < top["usual"] < 56
    assert top["outlier"] is True
    assert top["n_ref"] == N_ROWS - 1
    # 기준 표본이 없는 변수는 이유와 함께 skip
    assert [s["variable"] for s in result["skipped"]] == ["setup_stop_min"]
    # 결과 변수(수율)는 원인 후보가 아니므로 기본 목록에 없다
    assert all(r["variable"] != "yield_pct" for r in result["rows"])


async def test_compare_to_usual_accepts_label_and_top_k(ctx: InvestigationContext) -> None:
    result = await analysis.compare_to_usual(ctx, variables=["셋업 시간", "ejection_max"], top_k=1)

    assert len(result["rows"]) == 1
    assert result["n_rows_total"] == 2


async def test_compare_to_usual_requires_focus() -> None:
    with pytest.raises(StatsInputError, match="focus"):
        await analysis.compare_to_usual(make_context(with_focus=False))


async def test_unknown_variable_suggests_names(ctx: InvestigationContext) -> None:
    with pytest.raises(StatsInputError, match="setup_duration_min") as exc_info:
        await analysis.detect_outliers(ctx, variables=["setup_duration"])

    assert "list_variables" in str(exc_info.value)


async def test_invalid_params_become_stats_input_error(ctx: InvestigationContext) -> None:
    with pytest.raises(StatsInputError, match="z_threshold"):
        await analysis.detect_outliers(ctx, z_threshold=0)


async def test_detect_outliers_focus_mode(ctx: InvestigationContext) -> None:
    result = await analysis.detect_outliers(ctx)

    assert result["mode"] == "focus"
    flagged = {o["variable"] for o in result["outliers"]}
    assert {"setup_duration_min", "ejection_max"} <= flagged
    assert "api_water" not in flagged


async def test_detect_outliers_screen_mode_without_focus() -> None:
    result = await analysis.detect_outliers(make_context(with_focus=False))

    assert result["mode"] == "screen"
    assert any(o["batch"] == FOCUS for o in result["outliers"])


async def test_correlate_with_outcome(ctx: InvestigationContext) -> None:
    result = await analysis.correlate_with_outcome(ctx)

    assert result["outcome"]["variable"] == "yield_pct"
    top = result["results"][0]
    assert top["variable"] == "setup_duration_min"
    assert top["rho"] < 0
    assert top["significant"] is True
    assert result["m"] == len(result["results"])
    assert result["note"] == analysis.CAUSATION_NOTE


async def test_compare_groups_by_split(ctx: InvestigationContext) -> None:
    result = await analysis.compare_groups(
        ctx,
        variables=["setup_duration_min", "api_water"],
        groups=GroupSplit(column="yield_pct", threshold=98.9, case_when="below"),
    )

    by_name = {r["variable"]: r for r in result["results"]}
    setup = by_name["setup_duration_min"]
    assert setup["median_case"] > setup["median_control"]
    assert setup["significant"] is True


async def test_compare_groups_needs_focus_or_groups() -> None:
    with pytest.raises(StatsInputError, match="groups"):
        await analysis.compare_groups(make_context(with_focus=False))


async def test_rank_factors(ctx: InvestigationContext) -> None:
    result = await analysis.rank_factors(
        ctx,
        variables=["setup_duration_min", "trial_run_count", "ejection_max", "api_water"],
        top_k=2,
    )

    assert result["importances"][0]["variable"] == "setup_duration_min"
    assert result["importances"][0]["label"] == "셋업 시간"
    [focus] = result["focus"]
    assert focus["batch"] == FOCUS
    assert len(focus["contributions"]) == 2
    assert result["n_rows"] == N_ROWS
