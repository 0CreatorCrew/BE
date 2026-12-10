"""1단계 자료 모으기 (결정적). 툴 계산층을 직접 불러 가설 세우기의 재료를 만든다.

LLM 없이 같은 컨텍스트면 같은 결과가 나온다. 서비스도 결과 화면을 다시 그릴 때
`similar_cases`·`series` 계산에 이 모듈을 쓴다.
"""

import re
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.agents.tools import analysis
from app.core.exceptions import StatsInputError
from app.core.stats import importance
from app.schemas.investigation import InvestigationContext
from app.schemas.rca_agent import ModelFit, Screening, SimilarCase, VariableDeviation

MAX_SIMILAR_CASES = 5
SIMILAR_BY_LOT = 3
SIMILAR_BY_PATTERN = 2
SERIES_POINTS = 6
_NUMBER = r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
# 모르는 단위는 글자 한 덩어리만 ("48~52분", "2021-01-22", "212분 (평소 48분)"은 나누지 않음)
_NUMBER_AND_UNIT = re.compile(rf"({_NUMBER})\s*((?:[^\W0-9_]|[%/°·]){{0,10}})")


def format_value(value: float | None, unit: str | None) -> str | None:
    """화면 표시값. 212 → '212분', 24254 → '24,254정', 3.5123 → '3.512%'."""
    if value is None:
        return None
    text = f"{value:,.0f}" if float(value).is_integer() else f"{value:,.3f}".rstrip("0").rstrip(".")
    return f"{text}{unit or ''}"[:50]


def split_value(text: str | None, units: Iterable[str] = ()) -> tuple[float | None, str | None]:
    """`format_value`의 반대. 화면 표시값 → (숫자, 단위). 숫자 하나로 못 나누면 (None, None).

    `units`는 알고 있는 단위. 숫자나 띄어쓰기가 든 단위(`0/1`, `천 정/시간`)는 이것이 있어야 나눈다.

    >>> split_value("24,254정"), split_value("10/1", ["0/1"]), split_value("기록 없음")
    ((24254.0, '정'), (1.0, '0/1'), (None, None))
    """
    body = (text or "").strip()
    for unit in sorted(units, key=len, reverse=True):
        number = body.removesuffix(unit).rstrip()
        if body.endswith(unit) and re.fullmatch(_NUMBER, number):
            return float(number.replace(",", "")), unit
    match = _NUMBER_AND_UNIT.fullmatch(body)
    if match is None:
        return None, None
    return float(match[1].replace(",", "")), match[2] or None


async def compare_deviations(
    ctx: InvestigationContext,
) -> tuple[list[VariableDeviation], list[str]]:
    """조사 배치 값 vs 평소 값(비교 배치 중앙값), |z| 큰 순서. (벗어남 목록, 경고)."""
    factors = ctx.factor_names()
    if not factors:
        return [], []
    report = await analysis.compare_to_usual(ctx, variables=factors, top_k=len(factors))
    deviations = []
    for row in report["rows"]:
        info = ctx.variables[row["variable"]]
        deviations.append(
            VariableDeviation(
                variable=row["variable"],
                label=info.label,
                unit=info.unit,
                category_6m=info.category_6m,
                source_system=info.source_system,
                current=row["current"],
                usual=row["usual"],
                z=row["z"],
                outlier=bool(row["outlier"]),
            )
        )
    return deviations, list(report["warnings"])


@dataclass(frozen=True)
class FittedModel:
    """변수 중요도 모델 학습 결과. `fit`이 None이면 학습하지 못했다 (데이터 부족)."""

    fit: ModelFit | None
    importance_ranks: dict[str, int]
    warnings: list[str]


async def fit_model(ctx: InvestigationContext) -> FittedModel:
    """RandomForest + SHAP으로 수율에 영향을 준 항목의 순위를 매긴다."""
    factors = ctx.factor_names()
    if not factors:
        return FittedModel(None, {}, [])
    try:
        rf = await analysis.rank_factors(ctx, variables=factors, max_importances=len(factors))
    except StatsInputError as exc:
        return FittedModel(None, {}, [f"변수 중요도(RF+SHAP)를 계산하지 못함: {exc}"])
    weak = rf["oob_metric"] == "r2" and rf["oob_score"] < importance.WEAK_OOB_R2
    fit = ModelFit(
        n_rows=rf["n_rows"],
        n_variables=rf["n_variables"],
        oob_metric=rf["oob_metric"],
        oob_score=rf["oob_score"],
        for_reference=rf["n_rows"] < importance.FEW_ROWS or weak,
    )
    ranks = {imp["variable"]: imp["rank"] for imp in rf["importances"]}
    return FittedModel(fit, ranks, list(rf["warnings"]))


def assemble_screening(
    ctx: InvestigationContext,
    deviations: list[VariableDeviation],
    model: FittedModel,
    warnings: Iterable[str] = (),
) -> Screening:
    factors = ctx.factor_names()
    present = {
        ctx.variables[name].category_6m
        for name in factors
        if ctx.variables[name].category_6m is not None
        and any(v is not None for v in ctx.table.features[name])
    }
    return Screening(
        n_batches=len(ctx.table.row_ids),
        n_reference_batches=ctx.scope.n_reference_batches,
        deviations=deviations,
        importance_ranks=model.importance_ranks,
        model=model.fit,
        focus_record=ctx.records.get(ctx.focus.batch_no),
        similar_cases=similar_cases(ctx, deviations),
        categories_with_data=sorted(present),
        warnings=list(dict.fromkeys([*warnings, *model.warnings])),
    )


async def build_screening(ctx: InvestigationContext) -> Screening:
    """1단계 전체 (진행 이벤트 없이). 그래프의 `gather`는 단계마다 이벤트를 내며 같은 일을 한다."""
    deviations, warnings = await compare_deviations(ctx)
    return assemble_screening(ctx, deviations, await fit_model(ctx), warnings)


def similar_cases(
    ctx: InvestigationContext, deviations: list[VariableDeviation]
) -> list[SimilarCase]:
    """유사 사례 후보.

    같은 주성분 로트를 쓴 최근 배치, 가장 크게 벗어난 변수가 비슷하게 컸던 배치.
    """
    focus = ctx.focus.batch_no
    cases: dict[str, str] = {}

    lots_of = {batch: facts.material_lots for batch, facts in ctx.records.items()}
    for lot in ctx.focus.material_lots:
        same_lot = [b for b in ctx.table.row_ids if b != focus and lot in lots_of.get(b, [])]
        for batch in same_lot[-SIMILAR_BY_LOT:]:
            cases.setdefault(batch, f"같은 주성분 로트 {lot}")

    top = next((d for d in deviations if d.outlier and d.z is not None), None)
    if top is not None:
        values = ctx.table.features[top.variable]
        others = [
            (batch, v)
            for batch, v in zip(ctx.table.row_ids, values, strict=True)
            if batch != focus and v is not None
        ]
        reverse = top.z > 0
        for batch, _ in sorted(others, key=lambda x: x[1], reverse=reverse)[:SIMILAR_BY_PATTERN]:
            direction = "길었던" if reverse else "짧았던"
            cases.setdefault(batch, f"{top.label}이(가) {direction} 배치")

    return [SimilarCase(batch_no=b, reason=r) for b, r in list(cases.items())[:MAX_SIMILAR_CASES]]


def series(
    ctx: InvestigationContext,
    variable: str,
    *,
    batches: list[str] | None = None,
    points: int = SERIES_POINTS,
) -> list[dict[str, Any]]:
    """인자 차트 점. 기본은 조사 배치까지 최근 `points`개 배치. 이상치는 평소 범위(IQR 1.5배) 밖."""
    table = ctx.table
    if variable not in table.features:
        return []
    values = dict(zip(table.row_ids, table.features[variable], strict=True))
    focus = set(table.focus_row_ids)
    reference = [v for b, v in values.items() if b not in focus and v is not None]
    low = high = None
    if len(reference) >= 4:
        q1, _, q3 = statistics.quantiles(reference, n=4)
        low, high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)

    if batches is None:
        order = table.row_ids
        end = max((order.index(b) for b in focus), default=len(order) - 1)
        batches = order[max(0, end - points + 1) : end + 1]
    result = []
    for batch in batches:
        value = values.get(batch)
        outlier = value is not None and low is not None and not (low <= value <= high)
        result.append(
            {
                "batch_no": batch,
                "value": value,
                "is_focus": batch in focus,
                "is_outlier": outlier,
            }
        )
    return result
