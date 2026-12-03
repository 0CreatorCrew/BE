"""공용 통계 분석 모듈. I/O 없는 순수 계산 (numpy / scipy / scikit-learn / shap).

모든 분석은 `(FeatureTable, *Params) -> *Report` 형태다 (DTO는 `app.schemas.stats`).

- `outliers.score_outliers`  — 변수별 Z-score · IQR
- `hypothesis.spearman`      — Spearman 순위상관 + Holm 보정
- `hypothesis.mann_whitney`  — Mann-Whitney U + Holm 보정
- `importance.rf_shap`       — RandomForest + SHAP 변수 중요도
- `runner.run_*`             — async 코드에서 쓰는 진입점 (스레드 오프로드 + 동시 실행 제한 + 로그)

동기 함수는 CPU를 쓰므로 async 코드(서비스, 에이전트 툴)에서는 `runner`를 통해 호출한다.
"""
