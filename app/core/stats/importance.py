"""RandomForest + SHAP 변수 중요도.

- 전역: 학습 행 전체의 평균 |SHAP|으로 변수 순위를 매기고, 변수 값과 SHAP의 상관으로 방향을 붙인다.
- 국소: focus 행마다 예측에 크게 기여한 변수 top_k.

결측은 학습 행 기준 중앙값으로 대체한다 (대체한 개수는 warnings). 모델은 고정 seed, n_jobs=1
(스레드 안에서 돌기 때문에 CPU 과다 사용 방지). 설명력이 낮으면(OOB) 중요도 해석에 주의하라는
경고를 붙인다.

TreeSHAP 비용은 트리 크기(잎 수)에 비례한다. 1000행 × 31변수 기준 min_samples_leaf=1(sklearn 기본)은
300트리 SHAP에 약 15초, min_samples_leaf=5는 약 1초이고 OOB R²는 같았다 → 기본값 5.
"""

import warnings as py_warnings

import numpy as np
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor

from app.core.exceptions import StatsInputError
from app.core.stats import table as table_utils
from app.schemas.stats import (
    Contribution,
    FeatureImportance,
    FeatureTable,
    FocusExplanation,
    RfShapParams,
    RfShapReport,
    RfTask,
    SkippedVariable,
)

MIN_ROWS = 10  # 이보다 적으면 모델을 만들지 않는다
FEW_ROWS = 30  # 이보다 적으면 경고
WEAK_OOB_R2 = 0.1
DIRECTION_MIN_CORR = 0.3


def _resolve_variables(table: FeatureTable, params: RfShapParams) -> list[str]:
    if params.variables is not None:
        return params.variables
    variables = [name for name in table.features if name != params.outcome]
    if not variables:
        raise StatsInputError("No explanatory variables besides the outcome")
    return variables


def _target(y: np.ndarray, task: RfTask) -> np.ndarray:
    classes = np.unique(y)
    if task is RfTask.CLASSIFICATION:
        if not set(classes.tolist()) <= {0.0, 1.0}:
            raise StatsInputError("Classification outcome must be 0/1")
        if classes.size < 2:
            raise StatsInputError("Classification outcome has only one class")
        return y.astype(np.int64)
    if classes.size < 2:
        raise StatsInputError("Outcome is constant")
    return y


def _direction(corr: float | None) -> str | None:
    if corr is None:
        return None
    if corr >= DIRECTION_MIN_CORR:
        return "increases"
    if corr <= -DIRECTION_MIN_CORR:
        return "decreases"
    return "mixed"


def _corr(x: np.ndarray, s: np.ndarray) -> float | None:
    if x.size < 3 or table_utils.is_constant(x) or table_utils.is_constant(s):
        return None
    return float(np.corrcoef(x, s)[0, 1])


def rf_shap(table: FeatureTable, params: RfShapParams) -> RfShapReport:
    variables = _resolve_variables(table, params)
    table_utils.require(table, [*variables, params.outcome])
    warnings: list[str] = []
    skipped: list[SkippedVariable] = []

    y_all = table_utils.column(table, params.outcome)
    train = ~np.isnan(y_all)
    n_train = int(train.sum())
    if n_train < y_all.size:
        warnings.append(f"outcome 결측 {y_all.size - n_train}행은 학습에서 제외")
    if n_train < MIN_ROWS:
        raise StatsInputError(f"rf_shap needs at least {MIN_ROWS} rows with outcome, got {n_train}")
    y = _target(y_all[train], params.task)

    used: list[str] = []
    raw_columns: list[np.ndarray] = []
    filled_columns: list[np.ndarray] = []
    for name in variables:
        x = table_utils.column(table, name)
        observed = x[train & ~np.isnan(x)]
        if observed.size == 0:
            skipped.append(SkippedVariable(variable=name, reason="학습 행에 값이 없음"))
            continue
        if table_utils.is_constant(observed):
            skipped.append(SkippedVariable(variable=name, reason="변수 값이 모두 같음"))
            continue
        n_imputed = int(np.isnan(x[train]).sum())
        if n_imputed:
            warnings.append(f"{name}: 결측 {n_imputed}행을 중앙값으로 대체")
        used.append(name)
        raw_columns.append(x)
        filled_columns.append(np.where(np.isnan(x), np.median(observed), x))
    if not used:
        raise StatsInputError("No usable explanatory variables")

    if n_train < FEW_ROWS:
        warnings.append(f"학습 행 {n_train}개 < {FEW_ROWS}: 중요도가 불안정할 수 있음")
    if n_train < 2 * len(used):
        warnings.append(f"학습 행 {n_train}개가 변수 수 {len(used)}의 2배 미만: 과적합 주의")

    X = np.column_stack(filled_columns)
    raw = np.column_stack(raw_columns)
    X_train = X[train]

    model_cls = (
        RandomForestClassifier if params.task is RfTask.CLASSIFICATION else RandomForestRegressor
    )
    model = model_cls(
        n_estimators=params.n_estimators,
        min_samples_leaf=params.min_samples_leaf,
        oob_score=True,
        n_jobs=1,
        random_state=params.random_state,
    )
    with py_warnings.catch_warnings():
        # 표본이 적으면 일부 행이 OOB에 한 번도 안 들어가 경고가 난다 (점수는 계산됨).
        py_warnings.simplefilter("ignore", UserWarning)
        model.fit(X_train, y)
    oob = float(model.oob_score_)

    if params.task is RfTask.CLASSIFICATION:
        oob_metric = "accuracy"
        majority = float(np.bincount(y).max() / y.size)
        if oob <= majority:
            warnings.append(
                f"OOB accuracy {oob:.3f}가 다수 클래스 비율 {majority:.3f} 이하: 중요도 해석 주의"
            )
        positive = int(np.flatnonzero(model.classes_ == 1)[0])
    else:
        oob_metric = "r2"
        if oob < WEAK_OOB_R2:
            warnings.append(
                f"OOB R² {oob:.3f} < {WEAK_OOB_R2}: 모델 설명력이 낮아 중요도 해석 주의"
            )
        positive = 0

    import shap  # 무거운 import라 실제로 쓸 때만 로드한다

    explainer = shap.TreeExplainer(model)

    def explain(rows: np.ndarray) -> np.ndarray:
        values = explainer.shap_values(rows)
        if isinstance(values, list):  # 구버전 shap: 클래스별 리스트
            values = values[positive]
        values = np.asarray(values)
        return values[..., positive] if values.ndim == 3 else values

    base_value = float(np.atleast_1d(explainer.expected_value)[positive])

    shap_train = explain(X_train)
    mean_abs = np.abs(shap_train).mean(axis=0)
    raw_train = raw[train]
    importances = []
    for j in np.argsort(-mean_abs, kind="stable"):
        observed = ~np.isnan(raw_train[:, j])  # 대체값은 방향 계산에서 뺀다
        corr = _corr(raw_train[observed, j], shap_train[observed, j])
        importances.append(
            FeatureImportance(
                rank=len(importances) + 1,
                variable=used[j],
                mean_abs_shap=float(mean_abs[j]),
                value_shap_corr=corr,
                direction=_direction(corr),
            )
        )

    focus: list[FocusExplanation] = []
    focus_idx = np.flatnonzero(table_utils.focus_mask(table))
    if focus_idx.size:
        shap_focus = explain(X[focus_idx])
        if params.task is RfTask.CLASSIFICATION:
            predicted = model.predict_proba(X[focus_idx])[:, positive]
        else:
            predicted = model.predict(X[focus_idx])
        for k, i in enumerate(focus_idx):
            row_id = table.row_ids[i]
            if not train[i]:
                warnings.append(f"focus 행 {row_id}: outcome이 없어 학습에서 빠졌고 예측만 설명함")
            top = np.argsort(-np.abs(shap_focus[k]), kind="stable")[: params.top_k]
            focus.append(
                FocusExplanation(
                    row_id=row_id,
                    predicted=float(predicted[k]),
                    contributions=[
                        Contribution(
                            variable=used[j],
                            value=None if np.isnan(raw[i, j]) else float(raw[i, j]),
                            shap=float(shap_focus[k, j]),
                        )
                        for j in top
                    ],
                )
            )

    return RfShapReport(
        outcome=params.outcome,
        task=params.task,
        n_rows=n_train,
        n_variables=len(used),
        oob_metric=oob_metric,
        oob_score=oob,
        base_value=base_value,
        importances=importances,
        focus=focus,
        skipped=skipped,
        warnings=warnings,
    )
