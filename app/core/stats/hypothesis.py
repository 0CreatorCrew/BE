"""비모수 검정 + Holm 다중비교 보정.

- `spearman`: 변수 ↔ 결과 변수의 순위상관 (연속 결과: 수율, 불량 수 등)
- `mann_whitney`: 사례 그룹 vs 대조 그룹의 분포 차이 (이상 배치 vs 정상 배치, 조치 후 vs 조치 전)

한 번 호출에서 실제로 검정한 변수들(건너뛴 변수 제외)을 하나의 family로 보고 Holm 보정한다.
결측은 변수마다 pairwise로 뺀다.
"""

from collections.abc import Sequence

import numpy as np
from scipy import stats

from app.core.exceptions import StatsInputError
from app.core.stats import table as table_utils
from app.schemas.stats import (
    FeatureTable,
    MannWhitneyParams,
    MannWhitneyReport,
    MannWhitneyResult,
    SkippedVariable,
    SpearmanParams,
    SpearmanReport,
    SpearmanResult,
)

MIN_SPEARMAN_N = 10
MIN_GROUP_N = 3


def holm(p_values: Sequence[float]) -> list[float]:
    """Holm-Bonferroni 보정 p (입력 순서 유지).

    오름차순 i번째(0부터) p에 (m - i)를 곱하고, 앞쪽 값보다 작아지지 않게 누적 최대를 취한 뒤
    1로 자른다.
    """
    p = np.asarray(p_values, dtype=np.float64)
    if p.size == 0:
        return []
    if np.any(np.isnan(p)) or np.any((p < 0) | (p > 1)):
        raise ValueError("p-values must be in [0, 1]")
    m = p.size
    order = np.argsort(p, kind="stable")
    scaled = (m - np.arange(m)) * p[order]
    adjusted_sorted = np.minimum(np.maximum.accumulate(scaled), 1.0)
    adjusted = np.empty(m)
    adjusted[order] = adjusted_sorted
    return adjusted.tolist()


def spearman(table: FeatureTable, params: SpearmanParams) -> SpearmanReport:
    table_utils.require(table, [*params.variables, params.outcome])
    y = table_utils.column(table, params.outcome)

    tested: list[tuple[str, int, float, float]] = []  # (variable, n, rho, p)
    skipped: list[SkippedVariable] = []
    for name in params.variables:
        x = table_utils.column(table, name)
        paired = ~np.isnan(x) & ~np.isnan(y)
        n = int(paired.sum())
        if n < MIN_SPEARMAN_N:
            skipped.append(
                SkippedVariable(variable=name, reason=f"짝지어진 표본 {n}개 < {MIN_SPEARMAN_N}")
            )
            continue
        xs, ys = x[paired], y[paired]
        if table_utils.is_constant(xs):
            skipped.append(SkippedVariable(variable=name, reason="변수 값이 모두 같음"))
            continue
        if table_utils.is_constant(ys):
            skipped.append(SkippedVariable(variable=name, reason="결과 변수 값이 모두 같음"))
            continue
        result = stats.spearmanr(xs, ys)
        tested.append((name, n, float(result.statistic), float(result.pvalue)))

    adjusted = holm([p for *_, p in tested])
    results = [
        SpearmanResult(
            variable=name,
            n=n,
            rho=rho,
            p_value=p,
            p_adjusted=p_adj,
            significant=p_adj <= params.alpha,
        )
        for (name, n, rho, p), p_adj in zip(tested, adjusted, strict=True)
    ]
    results.sort(key=lambda r: (r.p_adjusted, r.p_value))
    return SpearmanReport(
        outcome=params.outcome,
        alpha=params.alpha,
        m=len(results),
        results=results,
        skipped=skipped,
    )


def _split_groups(
    table: FeatureTable, params: MannWhitneyParams
) -> tuple[np.ndarray, np.ndarray, str, list[str]]:
    """(사례 mask, 대조 mask, 그룹 설명, 경고)."""
    if params.groups is None:
        focus = table_utils.focus_mask(table)
        if not focus.any():
            raise StatsInputError("groups is required when focus_row_ids is empty")
        return focus, ~focus, "focus 행 = 사례, 나머지 행 = 대조", []

    split = params.groups
    table_utils.require(table, [split.column])
    g = table_utils.column(table, split.column)
    valid = ~np.isnan(g)
    if split.case_when == "below":
        case = valid & (g < split.threshold)
        grouping = f"{split.column} < {split.threshold} = 사례, 그 외 = 대조"
    else:
        case = valid & (g > split.threshold)
        grouping = f"{split.column} > {split.threshold} = 사례, 그 외 = 대조"
    warnings = []
    n_missing = int((~valid).sum())
    if n_missing:
        warnings.append(f"{split.column} 결측 {n_missing}행은 어느 그룹에도 넣지 않음")
    return case, valid & ~case, grouping, warnings


def mann_whitney(table: FeatureTable, params: MannWhitneyParams) -> MannWhitneyReport:
    table_utils.require(table, params.variables)
    case, control, grouping, warnings = _split_groups(table, params)

    tested: list[dict] = []
    skipped: list[SkippedVariable] = []
    for name in params.variables:
        x = table_utils.column(table, name)
        xc = x[case & ~np.isnan(x)]
        xk = x[control & ~np.isnan(x)]
        if xc.size < MIN_GROUP_N or xk.size < MIN_GROUP_N:
            skipped.append(
                SkippedVariable(
                    variable=name,
                    reason=f"그룹 표본 부족 (사례 {xc.size}, 대조 {xk.size}, 최소 {MIN_GROUP_N})",
                )
            )
            continue
        if table_utils.is_constant(np.concatenate([xc, xk])):
            skipped.append(SkippedVariable(variable=name, reason="변수 값이 모두 같음"))
            continue
        result = stats.mannwhitneyu(xc, xk, alternative="two-sided")
        u = float(result.statistic)
        tested.append(
            {
                "variable": name,
                "n_case": int(xc.size),
                "n_control": int(xk.size),
                "median_case": float(np.median(xc)),
                "median_control": float(np.median(xk)),
                "u_statistic": u,
                "rank_biserial": 2 * u / (xc.size * xk.size) - 1,
                "p_value": float(result.pvalue),
            }
        )

    adjusted = holm([t["p_value"] for t in tested])
    results = [
        MannWhitneyResult(**t, p_adjusted=p_adj, significant=p_adj <= params.alpha)
        for t, p_adj in zip(tested, adjusted, strict=True)
    ]
    results.sort(key=lambda r: (r.p_adjusted, r.p_value))
    return MannWhitneyReport(
        grouping=grouping,
        n_case_rows=int(case.sum()),
        n_control_rows=int(control.sum()),
        alpha=params.alpha,
        m=len(results),
        results=results,
        skipped=skipped,
        warnings=warnings,
    )
