-- 빠져 있던 컬럼 코멘트, CHECK 6개, 조회용 인덱스 2개, 완료보고서 초안 빈 문자열 → NULL. 2026-12-08
-- chat_thread FK는 이름(chat_thread_owner_person_id_fkey)이 같아 ALTER가 필요 없다.
-- 다시 실행해도 된다 (제약은 지우고 다시 만들고, 인덱스는 IF NOT EXISTS).
-- CHECK는 기존 행이 값 목록 밖이면 실패하고 전체 롤백된다 → 먼저 확인:
--   SELECT DISTINCT action_type, status, effectiveness FROM capa_action;
--   SELECT DISTINCT role FROM people;
--   SELECT DISTINCT final_disposition FROM completion_report;  -- '' 은 아래에서 NULL로 바꾼다
--   SELECT max(cause_no) FROM rca_root_cause;
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-08_schema_comments.sql
BEGIN;
SET LOCAL search_path = public;

-- 합격기준 성격(criteria_basis)은 쓰지 않는다. 예전 alter로 추가했던 DB에서 지운다 (CHECK도 같이 지워진다)
ALTER TABLE capa_action DROP COLUMN IF EXISTS criteria_basis;
ALTER TABLE capa_action_revision DROP COLUMN IF EXISTS criteria_basis;
COMMENT ON COLUMN capa_action_revision.effectiveness IS '유효성 판정. 유효 / 미흡 / 판단 보류. 서버가 조치 후 배치 수율로 정한 값 (Agent가 정하지 않는다). 승인 시 capa_action.effectiveness';
COMMENT ON COLUMN capa_action_revision.eval_batches IS '평가에 쓴 조치 후 배치. [{"order_id", "step_no", "batch_no", "yield_pct", "yield_lower_limit", "meets_limit"}]. 승인 시 capa_eval_batch';

COMMENT ON COLUMN people.login_id IS '로그인 ID. UNIQUE. 로그인하지 않는 사람이면 NULL';
COMMENT ON COLUMN people.pwd_hash IS '비밀번호 해시 (Argon2id). 평문은 저장하지 않는다. 로그인하지 않는 사람이면 NULL';
COMMENT ON COLUMN chat_thread.owner_person_id IS '소유자 ID. 대화를 만든 로그인 사용자 (people.person_id). 사람이 지워지면 NULL, 소유자가 없는 대화는 아무도 열 수 없다';

ALTER TABLE people
    DROP CONSTRAINT IF EXISTS people_role_check,
    ADD CONSTRAINT people_role_check CHECK (role IN ('공정 엔지니어', '품질 담당자'));
COMMENT ON COLUMN people.role IS '역할. CHECK IN (공정 엔지니어, 품질 담당자). 보고서 편집·승인 권한에 쓴다. 모르면 NULL';

ALTER TABLE capa_action
    DROP CONSTRAINT IF EXISTS capa_action_action_type_check,
    DROP CONSTRAINT IF EXISTS capa_action_status_check,
    DROP CONSTRAINT IF EXISTS capa_action_effectiveness_check,
    ADD CONSTRAINT capa_action_action_type_check CHECK (action_type IN ('시정조치', '예방조치')),
    ADD CONSTRAINT capa_action_status_check CHECK (status IN ('미착수', '진행 중', '완료', '보류')),
    ADD CONSTRAINT capa_action_effectiveness_check CHECK (effectiveness IN ('유효', '미흡', '판단 보류'));
COMMENT ON COLUMN capa_action.action_type IS '조치 유형. CHECK IN (시정조치, 예방조치). 원인 1개당 각 1건. 조치 ID(CA-R1-01 등)는 유형+원인번호로 생성';
COMMENT ON COLUMN capa_action.status IS '진행 상태. CHECK IN (미착수, 진행 중, 완료, 보류)';
COMMENT ON COLUMN capa_action.effectiveness IS '유효성 판정. CHECK IN (유효, 미흡, 판단 보류)';

ALTER TABLE rca_root_cause
    DROP CONSTRAINT IF EXISTS rca_root_cause_cause_no_check,
    ADD CONSTRAINT rca_root_cause_cause_no_check CHECK (cause_no BETWEEN 1 AND 18);
COMMENT ON COLUMN rca_root_cause.cause_no IS '원인 번호. R1=1, R2=2 … CHECK BETWEEN 1 AND 18';

ALTER TABLE completion_report
    ALTER COLUMN final_disposition DROP NOT NULL,
    ALTER COLUMN qa_review_comment DROP NOT NULL;
UPDATE completion_report SET final_disposition = NULL WHERE btrim(final_disposition) = '';
UPDATE completion_report SET qa_review_comment = NULL WHERE btrim(qa_review_comment) = '';
ALTER TABLE completion_report
    DROP CONSTRAINT IF EXISTS completion_report_final_disposition_check,
    ADD CONSTRAINT completion_report_final_disposition_check CHECK (final_disposition IN ('출하 승인', '폐기', '재가공'));
COMMENT ON COLUMN completion_report.final_disposition IS '최종 처분 상태. CHECK IN (출하 승인, 폐기, 재가공). 초안(작성 전)은 NULL, 작성 완료 전에 앱에서 필수 확인';
COMMENT ON COLUMN completion_report.qa_review_comment IS 'QA 검토 의견. 초안(작성 전)은 NULL, 작성 완료 전에 앱에서 필수 확인';

COMMENT ON COLUMN capa_action_revision.stage IS '검토 단계. 초안(조치 내용) / 평가 계획(사전 합격기준) / 유효성 평가(모든 조치 수행 완료 뒤, 조치 후 배치로 판정). 단계마다 승인을 따로 받는다';

CREATE INDEX IF NOT EXISTS incident_report_order_id_idx ON incident_report (order_id);
CREATE INDEX IF NOT EXISTS notification_recipient_id_idx ON notification (recipient_id, notification_id);

COMMIT;
