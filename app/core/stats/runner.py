"""async 진입점. 서비스·에이전트 툴처럼 이벤트 루프 위에서 통계 분석을 돌릴 때 쓴다.

- 계산은 CPU 작업이라 `anyio.to_thread.run_sync`로 스레드에서 돌린다.
- 워커당 동시 분석 수를 `_LIMITER`로 제한한다 (RF + SHAP이 동시에 몰려 threadpool을 다 쓰지 않도록).
- 실행마다 `stats analysis finished` 1줄. 값·변수명·결과는 로그에 남기지 않는다.
"""

import logging
import time
from collections.abc import Callable

import anyio
from pydantic import BaseModel

from app.core.stats import hypothesis, importance, outliers
from app.schemas.stats import (
    FeatureTable,
    MannWhitneyParams,
    MannWhitneyReport,
    OutlierParams,
    OutlierReport,
    RfShapParams,
    RfShapReport,
    SpearmanParams,
    SpearmanReport,
)

logger = logging.getLogger(__name__)

MAX_CONCURRENT_ANALYSES = 2
_LIMITER = anyio.CapacityLimiter(MAX_CONCURRENT_ANALYSES)


async def _run[P: BaseModel, R: BaseModel](
    method: str,
    fn: Callable[[FeatureTable, P], R],
    table: FeatureTable,
    params: P,
    n_variables: int,
) -> R:
    started = time.perf_counter()
    fields = {
        "method": method,
        "n_rows": len(table.row_ids),
        "n_variables": n_variables,
    }
    try:
        report = await anyio.to_thread.run_sync(fn, table, params, limiter=_LIMITER)
    except Exception as exc:
        logger.warning(
            "stats analysis failed",
            extra={
                **fields,
                "error_type": type(exc).__name__,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        raise
    logger.info(
        "stats analysis finished",
        extra={
            **fields,
            "skipped": len(getattr(report, "skipped", [])),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        },
    )
    return report


async def run_outliers(table: FeatureTable, params: OutlierParams) -> OutlierReport:
    return await _run(
        "outliers", outliers.score_outliers, table, params, n_variables=len(params.variables)
    )


async def run_spearman(table: FeatureTable, params: SpearmanParams) -> SpearmanReport:
    return await _run(
        "spearman", hypothesis.spearman, table, params, n_variables=len(params.variables)
    )


async def run_mann_whitney(table: FeatureTable, params: MannWhitneyParams) -> MannWhitneyReport:
    return await _run(
        "mann_whitney", hypothesis.mann_whitney, table, params, n_variables=len(params.variables)
    )


async def run_rf_shap(table: FeatureTable, params: RfShapParams) -> RfShapReport:
    n_variables = len(params.variables) if params.variables is not None else len(table.features) - 1
    return await _run("rf_shap", importance.rf_shap, table, params, n_variables=n_variables)
