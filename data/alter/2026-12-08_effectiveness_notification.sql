-- 진행 알림 유형에 유효성 평가 추가 (CAPA Agent 평가 초안 → 품질 담당자), 완료 보고서는 품질 담당자의 평가 승인 때.
-- notification_type은 CHECK 없는 VARCHAR(20)이라 설명만 바꾼다.
\set ON_ERROR_STOP on
BEGIN;
COMMENT ON COLUMN notification.notification_type IS '알림 유형. 수율 감지: incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈, → 공정 엔지니어·품질 담당자). 진행: RCA 완료 (→ 공정 엔지니어·품질 담당자) / RCA 보고서 (작성 완료 → 품질 담당자) / CAPA 보고서 (CAPA Agent 작성 완료 → 품질 담당자) / CAPA 수행 완료 (→ 품질 담당자) / 유효성 평가 (CAPA Agent 평가 초안 → 품질 담당자) / 완료 보고서 (유효성 평가 승인 → 품질 담당자). 화면 이름은 API에서 바꿈';
COMMIT;
