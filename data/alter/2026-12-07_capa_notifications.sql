-- CAPA Agent 보고서 검토 요청 알림 (CAPA 보고서, 유효성 평가 보고서).
-- notification_type은 CHECK 없는 VARCHAR(20)이라 설명만 바꾼다.
\set ON_ERROR_STOP on
BEGIN;
COMMENT ON COLUMN notification.notification_type IS '알림 유형. 수율 감지: incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈). 보고서 검토 요청: RCA 보고서 (공정 엔지니어 → 품질 담당자) / CAPA 보고서 (CAPA Agent → 품질 담당자) / 유효성 평가 보고서 (CAPA Agent → 공정 엔지니어·품질 담당자). 화면 이름은 수율 이상 → 이상 추세, 보고서는 + 검토 요청';
COMMIT;
