"""변수별 Z-score · IQR 이상치 판정.

- focus 모드 (`focus_row_ids` 있음): focus 행을 **뺀** 나머지 행으로 기준 분포를 만들고(leave-out),
  focus 행이 그 분포에서 얼마나 벗어났는지 본다. 이탈 배치가 기준 평균·표준편차를 오염시키지 않는다.
- screen 모드 (`focus_row_ids` 없음): 전체 행을 기준 분포로 삼고 이상치로 표시된 행만 돌려준다.
"""

import numpy as np

from app.core.stats import table as table_utils
from app.schemas.stats import (
    FeatureTable,
    OutlierFinding,
    OutlierParams,
    OutlierReport,
    OutlierVariable,
    SkippedVariable,
)

MIN_REF_N = 5


def score_outliers(table: FeatureTable, params: OutlierParams) -> OutlierReport:
    table_utils.require(table, params.variables)
    focus = table_utils.focus_mask(table)
    mode = "focus" if focus.any() else "screen"
    ref_rows = ~focus if mode == "focus" else np.ones_like(focus)
    target_idx = np.flatnonzero(focus) if mode == "focus" else np.arange(focus.size)

    variables: list[OutlierVariable] = []
    skipped: list[SkippedVariable] = []
    warnings: list[str] = []

    for name in params.variables:
        x = table_utils.column(table, name)
        ref = x[ref_rows & ~np.isnan(x)]
        if ref.size < MIN_REF_N:
            skipped.append(
                SkippedVariable(variable=name, reason=f"기준 표본 {ref.size}개 < {MIN_REF_N}")
            )
            continue

        mean = float(ref.mean())
        std = float(ref.std(ddof=1))
        q1, median, q3 = (float(q) for q in np.percentile(ref, [25, 50, 75]))
        iqr = q3 - q1
        lower, upper = q1 - params.iqr_k * iqr, q3 + params.iqr_k * iqr
        if std == 0:
            warnings.append(f"{name}: 기준 분포 표준편차가 0이라 z를 계산하지 않음")
        elif iqr == 0:
            warnings.append(f"{name}: 기준 분포 IQR이 0이라 중앙값과 다른 값은 모두 IQR 이상치")

        findings: list[OutlierFinding] = []
        for i in target_idx:
            value = float(x[i])
            row_id = table.row_ids[i]
            if np.isnan(value):
                if mode == "focus":
                    warnings.append(f"{name}: focus 행 {row_id}의 값이 결측")
                continue
            z = (value - mean) / std if std > 0 else None
            z_outlier = z is not None and abs(z) >= params.z_threshold
            iqr_outlier = value < lower or value > upper
            if mode == "screen" and not (z_outlier or iqr_outlier):
                continue
            findings.append(
                OutlierFinding(
                    row_id=row_id,
                    value=value,
                    z=z,
                    z_outlier=z_outlier,
                    iqr_outlier=iqr_outlier,
                )
            )
        if mode == "screen":
            findings.sort(key=lambda f: -abs(f.z) if f.z is not None else 0.0)

        variables.append(
            OutlierVariable(
                variable=name,
                unit=table.units.get(name),
                n_ref=int(ref.size),
                ref_mean=mean,
                ref_std=std,
                q1=q1,
                median=median,
                q3=q3,
                iqr=iqr,
                lower_fence=lower,
                upper_fence=upper,
                findings=findings,
            )
        )

    return OutlierReport(
        mode=mode,
        z_threshold=params.z_threshold,
        iqr_k=params.iqr_k,
        variables=variables,
        skipped=skipped,
        warnings=warnings,
    )
