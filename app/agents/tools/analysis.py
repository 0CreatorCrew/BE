"""통계 툴의 계산층. `(InvestigationContext, 인자) -> LLM에 줄 dict` 형태의 순수 async 함수.

- 그래프 state·LangChain을 모른다.
  툴층(`stats_tools.py`)이 state에서 컨텍스트를 꺼내 이 함수를 부른다.
- 계산은 `app.core.stats.runner.run_*`(스레드 오프로드 + 동시 실행 제한)로만 한다.
- 결과는 LLM이 읽기 좋게 줄인다: 변수 이름·단위·6M을 붙이고, 반올림하고, top-k로 자른다.
  `skipped`·`warnings`·표본 수는 항상 넣는다 (AGENTS.md Statistics 규칙).
- 입력 오류(없는 변수, 잘못된 인자)는 `StatsInputError`.
  툴층이 `ToolException`으로 바꿔 LLM이 고치게 한다.
"""

import difflib
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ValidationError

from app.core.batch_variables import variable_of_alias
from app.core.exceptions import StatsInputError
from app.core.stats import runner
from app.schemas.investigation import Category6M, InvestigationContext
from app.schemas.stats import (
    GroupSplit,
    MannWhitneyParams,
    OutlierParams,
    RfShapParams,
    RfTask,
    SkippedVariable,
    SpearmanParams,
)

CAUSATION_NOTE = "상관·중요도는 인과가 아니다. 원인 판단은 5 Why·기록 확인과 함께 한다."


# ── 공통 ──────────────────────────────────────────────────────────────────────


def _num(value: float | None) -> float | None:
    """값 반올림. 소수 셋째 자리 (화면 수율 96.506과 같은 정밀도), 아주 작은 값은 유효숫자 3개."""
    if value is None:
        return None
    if value != 0 and abs(value) < 0.001:
        return float(f"{value:.3g}")
    return round(value, 3)


def _p(value: float) -> float:
    return float(f"{value:.3g}")


def _var(ctx: InvestigationContext, name: str) -> dict[str, Any]:
    info = ctx.variables[name]
    return {
        "variable": name,
        "label": info.label,
        "unit": info.unit,
        "category_6m": info.category_6m,
    }


def _skipped(ctx: InvestigationContext, skipped: Sequence[SkippedVariable]) -> list[dict]:
    return [{**_var(ctx, s.variable), "reason": s.reason} for s in skipped]


def resolve_variable_name(ctx: InvestigationContext, name: str) -> str:
    """변수 이름·화면 이름(label)·별칭을 열 이름으로. 없으면 비슷한 이름을 알려 준다.

    에이전트 노드(RCA 가설 정리, 물어보기 지표 해석)도 쓰는 공개 함수.
    없으면 `StatsInputError(code="unknown_variable")`.
    """
    if name in ctx.variables:
        return name
    by_label = {info.label: key for key, info in ctx.variables.items()}
    if name in by_label:
        return by_label[name]
    if (alias := variable_of_alias(name)) in ctx.variables:
        return alias
    candidates = difflib.get_close_matches(name, [*ctx.variables, *by_label], n=3, cutoff=0.4)
    hint = f" 비슷한 이름: {candidates}." if candidates else ""
    raise StatsInputError(
        f"알 수 없는 변수 '{name}'.{hint} list_variables로 사용할 수 있는 변수를 확인하세요.",
        code="unknown_variable",
    )


def _resolve(
    ctx: InvestigationContext, variables: Sequence[str] | None, *, exclude: Sequence[str] = ()
) -> list[str]:
    """None이면 원인 후보 변수 전체. 순서를 지키며 중복·제외 대상을 뺀다."""
    if variables is None:
        names = ctx.factor_names()
    else:
        names = [resolve_variable_name(ctx, v) for v in variables]
    resolved = [n for n in dict.fromkeys(names) if n not in exclude]
    if not resolved:
        raise StatsInputError("분석할 변수가 없습니다.")
    return resolved


def _params[P: BaseModel](cls: type[P], **kwargs: Any) -> P:
    try:
        return cls(**kwargs)
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'args'}: {e['msg']}" for e in exc.errors()
        )
        raise StatsInputError(f"잘못된 인자: {errors}") from exc


def _top[T](items: list[T], top_k: int) -> tuple[list[T], int]:
    if top_k < 1:
        raise StatsInputError("top_k는 1 이상이어야 합니다.")
    return items[:top_k], len(items)


def _abs_z(z: float | None) -> float:
    return -1.0 if z is None else abs(z)


# ── T1 변수 목록 ──────────────────────────────────────────────────────────────


async def list_variables(
    ctx: InvestigationContext, *, category_6m: Category6M | None = None
) -> dict[str, Any]:
    table = ctx.table
    rows = []
    for name, values in table.features.items():
        info = ctx.variables[name]
        if category_6m is not None and info.category_6m != category_6m:
            continue
        rows.append(
            {
                **_var(ctx, name),
                "role": info.role,
                "source_system": info.source_system,
                "n_present": sum(v is not None for v in values),
            }
        )
    return {
        "focus_batches": table.focus_row_ids,
        "outcome": ctx.outcome,
        "n_rows": len(table.row_ids),
        "scope": f"{ctx.scope.product_code} · {ctx.scope.process_name} · "
        f"비교 {ctx.scope.n_reference_batches}배치",
        "variables": rows,
    }


# ── T2 이번 값 vs 평소 값 ─────────────────────────────────────────────────────


async def compare_to_usual(
    ctx: InvestigationContext, *, variables: Sequence[str] | None = None, top_k: int = 10
) -> dict[str, Any]:
    """focus 배치 값(이번)과 나머지 배치 중앙값(평소). |z| 큰 순서."""
    if not ctx.table.focus_row_ids:
        raise StatsInputError("조사 대상(focus) 배치가 없어 '이번 값'을 정할 수 없습니다.")
    params = _params(OutlierParams, variables=_resolve(ctx, variables))
    report = await runner.run_outliers(ctx.table, params)

    rows = []
    for var in report.variables:
        for finding in var.findings:
            rows.append(
                {
                    **_var(ctx, var.variable),
                    "batch": finding.row_id,
                    "current": _num(finding.value),
                    "usual": _num(var.median),
                    "usual_q1_q3": [_num(var.q1), _num(var.q3)],
                    "z": _num(finding.z),
                    "outlier": finding.z_outlier or finding.iqr_outlier,
                    "n_ref": var.n_ref,
                }
            )
    rows.sort(key=lambda r: _abs_z(r["z"]), reverse=True)
    shown, total = _top(rows, top_k)
    return {
        "focus_batches": ctx.table.focus_row_ids,
        "rows": shown,
        "n_rows_total": total,
        "skipped": _skipped(ctx, report.skipped),
        "warnings": report.warnings,
    }


# ── T3 이상치 ────────────────────────────────────────────────────────────────


async def detect_outliers(
    ctx: InvestigationContext,
    *,
    variables: Sequence[str] | None = None,
    z_threshold: float = 3.0,
    iqr_k: float = 1.5,
    top_k: int = 10,
) -> dict[str, Any]:
    """focus 배치가 있으면 focus 배치의 이상치(기준 = 나머지 배치), 없으면 전체 배치에서 이상치."""
    params = _params(
        OutlierParams, variables=_resolve(ctx, variables), z_threshold=z_threshold, iqr_k=iqr_k
    )
    report = await runner.run_outliers(ctx.table, params)

    findings = []
    for var in report.variables:
        for f in var.findings:
            if not (f.z_outlier or f.iqr_outlier):
                continue
            findings.append(
                {
                    **_var(ctx, var.variable),
                    "batch": f.row_id,
                    "value": _num(f.value),
                    "usual": _num(var.median),
                    "fences": [_num(var.lower_fence), _num(var.upper_fence)],
                    "z": _num(f.z),
                    "z_outlier": f.z_outlier,
                    "iqr_outlier": f.iqr_outlier,
                }
            )
    findings.sort(key=lambda r: _abs_z(r["z"]), reverse=True)
    shown, total = _top(findings, top_k)
    return {
        "mode": report.mode,
        "z_threshold": report.z_threshold,
        "iqr_k": report.iqr_k,
        "n_variables_checked": len(report.variables),
        "outliers": shown,
        "n_outliers_total": total,
        "skipped": _skipped(ctx, report.skipped),
        "warnings": report.warnings,
    }


# ── T4 결과 변수와의 순위상관 ────────────────────────────────────────────────


async def correlate_with_outcome(
    ctx: InvestigationContext,
    *,
    variables: Sequence[str] | None = None,
    outcome: str | None = None,
    alpha: float = 0.05,
    top_k: int = 10,
) -> dict[str, Any]:
    outcome = ctx.outcome if outcome is None else resolve_variable_name(ctx, outcome)
    params = _params(
        SpearmanParams,
        variables=_resolve(ctx, variables, exclude=[outcome]),
        outcome=outcome,
        alpha=alpha,
    )
    report = await runner.run_spearman(ctx.table, params)
    results = [
        {
            **_var(ctx, r.variable),
            "n": r.n,
            "rho": _num(r.rho),
            "p_value": _p(r.p_value),
            "p_adjusted": _p(r.p_adjusted),
            "significant": r.significant,
        }
        for r in report.results
    ]
    shown, total = _top(results, top_k)
    return {
        "outcome": _var(ctx, outcome),
        "alpha": report.alpha,
        "correction": report.correction,
        "m": report.m,
        "results": shown,
        "n_results_total": total,
        "skipped": _skipped(ctx, report.skipped),
        "warnings": report.warnings,
        "note": CAUSATION_NOTE,
    }


# ── T5 그룹 비교 ─────────────────────────────────────────────────────────────


async def compare_groups(
    ctx: InvestigationContext,
    *,
    variables: Sequence[str] | None = None,
    groups: GroupSplit | None = None,
    alpha: float = 0.05,
    top_k: int = 10,
) -> dict[str, Any]:
    """groups를 생략하면 focus 배치 vs 나머지 (CAPA: 조치 후 배치를 focus로 두면 조치 전후 비교)."""
    exclude: list[str] = []
    if groups is not None:
        groups = groups.model_copy(update={"column": resolve_variable_name(ctx, groups.column)})
        exclude.append(groups.column)
    elif not ctx.table.focus_row_ids:
        raise StatsInputError("groups를 주거나 focus 배치가 있어야 그룹을 나눌 수 있습니다.")
    params = _params(
        MannWhitneyParams,
        variables=_resolve(ctx, variables, exclude=exclude),
        groups=groups,
        alpha=alpha,
    )
    report = await runner.run_mann_whitney(ctx.table, params)
    results = [
        {
            **_var(ctx, r.variable),
            "n_case": r.n_case,
            "n_control": r.n_control,
            "median_case": _num(r.median_case),
            "median_control": _num(r.median_control),
            "rank_biserial": _num(r.rank_biserial),
            "p_adjusted": _p(r.p_adjusted),
            "significant": r.significant,
        }
        for r in report.results
    ]
    shown, total = _top(results, top_k)
    return {
        "grouping": report.grouping,
        "n_case_rows": report.n_case_rows,
        "n_control_rows": report.n_control_rows,
        "alpha": report.alpha,
        "m": report.m,
        "results": shown,
        "n_results_total": total,
        "skipped": _skipped(ctx, report.skipped),
        "warnings": report.warnings,
    }


# ── T6 변수 중요도 ───────────────────────────────────────────────────────────


async def rank_factors(
    ctx: InvestigationContext,
    *,
    variables: Sequence[str] | None = None,
    outcome: str | None = None,
    task: RfTask = RfTask.REGRESSION,
    top_k: int = 5,
    max_importances: int = 10,
) -> dict[str, Any]:
    """RandomForest + SHAP. 전체 중요도 순위와 focus 배치별 기여 변수 top_k."""
    outcome = ctx.outcome if outcome is None else resolve_variable_name(ctx, outcome)
    params = _params(
        RfShapParams,
        outcome=outcome,
        variables=_resolve(ctx, variables, exclude=[outcome]),
        task=task,
        top_k=top_k,
    )
    report = await runner.run_rf_shap(ctx.table, params)
    importances = [
        {
            "rank": imp.rank,
            **_var(ctx, imp.variable),
            "mean_abs_shap": _num(imp.mean_abs_shap),
            "direction": imp.direction,
        }
        for imp in report.importances
    ]
    shown, total = _top(importances, max_importances)
    return {
        "outcome": _var(ctx, outcome),
        "task": report.task,
        "n_rows": report.n_rows,
        "n_variables": report.n_variables,
        "oob_metric": report.oob_metric,
        "oob_score": _num(report.oob_score),
        "importances": shown,
        "n_importances_total": total,
        "focus": [
            {
                "batch": fx.row_id,
                "predicted": _num(fx.predicted),
                "contributions": [
                    {**_var(ctx, c.variable), "value": _num(c.value), "shap": _num(c.shap)}
                    for c in fx.contributions
                ],
            }
            for fx in report.focus
        ],
        "skipped": _skipped(ctx, report.skipped),
        "warnings": report.warnings,
        "note": CAUSATION_NOTE,
    }
