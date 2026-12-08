-- CAPA 보고서 승인자·승인 일시 컬럼, 시연 필수 알림 7종 유형 설명. 2026-12-08
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 RDS에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-08_capa_report_approval.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.
-- 서버를 배포하기 전(main 병합 전)에 적용한다. 새 서버는 이 컬럼이 없으면 CAPA·유효성 평가·완료보고서 API가 실패한다.
-- 컬럼이 NULL을 허용하므로 이전 서버는 적용한 뒤에도 그대로 동작한다.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = public;

ALTER TABLE capa_plan
    ADD COLUMN report_approver_id INTEGER,
    ADD COLUMN report_approved_at TIMESTAMP,
    ADD CONSTRAINT capa_plan_report_approver_id_fkey FOREIGN KEY (report_approver_id) REFERENCES people (person_id);

COMMENT ON COLUMN capa_plan.report_approver_id IS 'CAPA 보고서 승인자 ID. 유효성 평가가 끝난 뒤 보고서를 승인한 품질 담당자. 조치 전 계획 승인(approver_id)과 별개. NULL이면 승인 전';
COMMENT ON COLUMN capa_plan.report_approved_at IS 'CAPA 보고서 승인 일시. NULL이면 승인 전이며 완료보고서를 승인할 수 없다';

-- notification_type은 CHECK 없는 VARCHAR(20)이라 설명만 바꾼다.
COMMENT ON COLUMN notification.notification_type IS '알림 유형. 수율 감지: incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈, → 공정 엔지니어·품질 담당자). 진행, Agent 작업 끝 (→ 공정 엔지니어·품질 담당자): RCA 완료 / CAPA 완료 / 유효성 평가. 진행, 품질 담당자 승인 (→ 공정 엔지니어): RCA 승인 / CAPA 승인 / CAPA 보고서 승인 / 완료보고서 승인. 더 만들지 않음 (저장된 행만): RCA 보고서 / CAPA 보고서 / CAPA 수행 완료 / 완료 보고서. 화면 이름은 API에서 바꿈';

COMMIT;

-- 서버를 이전 버전으로 되돌릴 때: 이전 서버는 새 유형의 알림을 읽지 못해 그 알림을 받은 사람의 목록·SSE가 실패한다.
-- 새 유형의 알림을 지운다. 컬럼은 이전 서버에 영향이 없어 그대로 둔다.
-- BEGIN;
-- DELETE FROM public.notification
-- WHERE notification_type IN ('RCA 승인', 'CAPA 완료', 'CAPA 승인', 'CAPA 보고서 승인', '완료보고서 승인');
-- COMMIT;
