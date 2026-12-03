"""통계 분석 모듈(`app.core.stats`)의 입력·옵션·결과 DTO.

- `FeatureTable`: 분석할 데이터 (배치 × 변수 표). 모든 분석이 같은 형식을 쓴다.
- `*Params`: 분석 옵션 (변수명, 임계값, alpha 등). 데이터와 분리되어 있다.
- `*Report`: 결과. 모든 결과에 표본 크기, 건너뛴 변수(`skipped`), 해석 주의(`warnings`)가 들어간다.
"""

import math
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, Field, model_validator

# ── 입력 ──────────────────────────────────────────────────────────────────────


class FeatureTable(BaseModel):
    """배치 × 변수 표. 열(변수)마다 `row_ids` 순서대로 값을 담는다.

    결측은 `None`(또는 NaN)으로 둔다. 무한대는 허용하지 않는다.
    """

    row_ids: list[str] = Field(min_length=1, description="행 식별자 (배치 번호 또는 order_id)")
    features: dict[str, list[float | None]] = Field(
        min_length=1, description="변수명 → 행 순서 값 (결측은 null)"
    )
    units: dict[str, str] = Field(default={}, description="변수명 → 단위 (표시용)")
    focus_row_ids: list[str] = Field(
        default=[],
        description="비교 대상 행 (RCA: 이탈 배치, CAPA: 조치 후 배치 등). 나머지 행이 기준이 된다",
    )

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        n = len(self.row_ids)
        if len(set(self.row_ids)) != n:
            raise ValueError("row_ids must be unique")
        for name, values in self.features.items():
            if len(values) != n:
                raise ValueError(f"feature '{name}' has {len(values)} values, expected {n}")
            if any(v is not None and math.isinf(v) for v in values):
                raise ValueError(f"feature '{name}' contains infinite values")
        unknown_units = set(self.units) - set(self.features)
        if unknown_units:
            raise ValueError(f"units for unknown features: {sorted(unknown_units)}")
        if len(set(self.focus_row_ids)) != len(self.focus_row_ids):
            raise ValueError("focus_row_ids must be unique")
        unknown_focus = set(self.focus_row_ids) - set(self.row_ids)
        if unknown_focus:
            raise ValueError(f"focus_row_ids not in row_ids: {sorted(unknown_focus)}")
        return self


# ── 옵션 ──────────────────────────────────────────────────────────────────────


def _unique(names: list[str]) -> list[str]:
    if len(set(names)) != len(names):
        raise ValueError("variables must be unique")
    return names


VariableNames = Annotated[list[str], Field(min_length=1), AfterValidator(_unique)]


class OutlierParams(BaseModel):
    variables: VariableNames = Field(description="검사할 변수")
    z_threshold: float = Field(default=3.0, gt=0, description="|z|가 이 값 이상이면 이상치")
    iqr_k: float = Field(default=1.5, gt=0, description="Q1 - k·IQR, Q3 + k·IQR 밖이면 이상치")


class SpearmanParams(BaseModel):
    variables: VariableNames = Field(description="검정할 변수")
    outcome: str = Field(description="결과 변수 (예: 수율, 불량 수)")
    alpha: float = Field(default=0.05, gt=0, lt=1, description="Holm 보정 후 유의수준")

    @model_validator(mode="after")
    def _outcome_not_in_variables(self) -> Self:
        if self.outcome in self.variables:
            raise ValueError("outcome must not be one of variables")
        return self


class GroupSplit(BaseModel):
    """변수 값으로 사례(case)·대조(control) 그룹을 나눈다.

    값이 결측인 행은 어느 그룹에도 넣지 않는다.
    """

    column: str = Field(description="그룹을 나눌 변수 (예: yield_pct)")
    threshold: float = Field(description="기준값")
    case_when: Literal["below", "above"] = Field(
        description="below: 값 < 기준값이면 사례 그룹, above: 값 > 기준값이면 사례 그룹"
    )


class MannWhitneyParams(BaseModel):
    variables: VariableNames = Field(description="검정할 변수")
    groups: GroupSplit | None = Field(
        default=None,
        description="그룹 나누는 방법. 생략하면 focus 행이 사례 그룹, 나머지 행이 대조 그룹",
    )
    alpha: float = Field(default=0.05, gt=0, lt=1, description="Holm 보정 후 유의수준")

    @model_validator(mode="after")
    def _group_column_not_in_variables(self) -> Self:
        if self.groups is not None and self.groups.column in self.variables:
            raise ValueError("groups.column must not be one of variables")
        return self


class RfTask(StrEnum):
    REGRESSION = "regression"
    CLASSIFICATION = "classification"


class RfShapParams(BaseModel):
    outcome: str = Field(description="예측 대상 변수. classification이면 값이 0/1이어야 한다")
    variables: VariableNames | None = Field(
        default=None, description="설명 변수. 생략하면 outcome을 뺀 전체"
    )
    task: RfTask = RfTask.REGRESSION
    top_k: int = Field(default=5, ge=1, description="focus 행마다 보여줄 기여 변수 수")
    n_estimators: int = Field(default=200, ge=10, le=2000)
    min_samples_leaf: int = Field(
        default=5,
        ge=1,
        description="잎 노드 최소 표본 수. 작을수록 트리가 깊어져 SHAP 계산이 크게 느려진다",
    )
    random_state: int = 0

    @model_validator(mode="after")
    def _outcome_not_in_variables(self) -> Self:
        if self.variables is not None and self.outcome in self.variables:
            raise ValueError("outcome must not be one of variables")
        return self


# ── 결과 ──────────────────────────────────────────────────────────────────────


class SkippedVariable(BaseModel):
    variable: str
    reason: str


class OutlierFinding(BaseModel):
    row_id: str
    value: float
    z: float | None = Field(description="(값 - 기준 평균) / 기준 표준편차. 표준편차가 0이면 null")
    z_outlier: bool
    iqr_outlier: bool


class OutlierVariable(BaseModel):
    variable: str
    unit: str | None = None
    n_ref: int = Field(description="기준 분포 표본 수 (결측 제외)")
    ref_mean: float
    ref_std: float = Field(description="표본 표준편차 (ddof=1)")
    q1: float
    median: float
    q3: float
    iqr: float
    lower_fence: float
    upper_fence: float
    findings: list[OutlierFinding] = Field(
        description="focus 모드: focus 행 전부. screen 모드: 이상치로 표시된 행만"
    )


class OutlierReport(BaseModel):
    mode: Literal["focus", "screen"] = Field(
        description="focus: focus 행을 나머지 행 분포와 비교. screen: 전체 행에서 이상치 탐색"
    )
    z_threshold: float
    iqr_k: float
    variables: list[OutlierVariable]
    skipped: list[SkippedVariable] = []
    warnings: list[str] = []


class SpearmanResult(BaseModel):
    variable: str
    n: int = Field(description="변수·결과가 둘 다 있는 행 수")
    rho: float
    p_value: float
    p_adjusted: float = Field(description="Holm 보정 p")
    significant: bool = Field(description="p_adjusted <= alpha")


class SpearmanReport(BaseModel):
    outcome: str
    alpha: float
    correction: Literal["holm"] = "holm"
    m: int = Field(description="보정에 포함된 검정 수 (skip 제외)")
    results: list[SpearmanResult] = Field(description="p_adjusted 오름차순")
    skipped: list[SkippedVariable] = []
    warnings: list[str] = []


class MannWhitneyResult(BaseModel):
    variable: str
    n_case: int
    n_control: int
    median_case: float
    median_control: float
    u_statistic: float = Field(description="사례 그룹 기준 U")
    rank_biserial: float = Field(
        description="효과크기 2U/(n1·n2) - 1. 양수면 사례 그룹 값이 큰 경향, 범위 -1~1"
    )
    p_value: float
    p_adjusted: float = Field(description="Holm 보정 p")
    significant: bool = Field(description="p_adjusted <= alpha")


class MannWhitneyReport(BaseModel):
    grouping: str = Field(description="그룹을 나눈 방법 (사람이 읽는 설명)")
    n_case_rows: int = Field(description="사례 그룹 행 수 (변수 결측 제외 전)")
    n_control_rows: int = Field(description="대조 그룹 행 수 (변수 결측 제외 전)")
    alpha: float
    correction: Literal["holm"] = "holm"
    m: int = Field(description="보정에 포함된 검정 수 (skip 제외)")
    results: list[MannWhitneyResult] = Field(description="p_adjusted 오름차순")
    skipped: list[SkippedVariable] = []
    warnings: list[str] = []


class FeatureImportance(BaseModel):
    rank: int
    variable: str
    mean_abs_shap: float = Field(description="평균 |SHAP| (outcome 단위)")
    value_shap_corr: float | None = Field(
        description="변수 값과 SHAP 값의 상관. 양수면 값이 클수록 예측을 올린다"
    )
    direction: Literal["increases", "decreases", "mixed"] | None = Field(
        description=(
            "값이 커질 때 예측이 오르는지(increases) 내리는지(decreases). |corr| < 0.3이면 mixed"
        )
    )


class Contribution(BaseModel):
    variable: str
    value: float | None = Field(description="원래 값. 결측이었으면 null (학습 중앙값으로 대체됨)")
    shap: float


class FocusExplanation(BaseModel):
    row_id: str
    predicted: float = Field(description="회귀: 예측값, 분류: 1일 확률")
    contributions: list[Contribution] = Field(description="|SHAP| 내림차순 top_k")


class RfShapReport(BaseModel):
    outcome: str
    task: RfTask
    n_rows: int = Field(description="학습에 쓴 행 수 (outcome 결측 제외)")
    n_variables: int
    oob_metric: Literal["r2", "accuracy"]
    oob_score: float = Field(description="out-of-bag 점수. 모델 설명력이 낮으면 중요도 해석 주의")
    base_value: float = Field(description="SHAP 기준값 (평균 예측)")
    importances: list[FeatureImportance] = Field(description="평균 |SHAP| 내림차순")
    focus: list[FocusExplanation] = []
    skipped: list[SkippedVariable] = []
    warnings: list[str] = []
