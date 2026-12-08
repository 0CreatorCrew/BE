-- CAPA 합격기준의 성격(수율 / 공정 변수 / 기록·절차) 칸 추가. 2026-12-08
-- 유효성 판정을 조치마다 합격기준 성격에 맞춘다: 수율 기준만 조치 후 배치 수율로 판정하고,
-- 그 밖에는 판단 보류(재발 시 미흡). 기존 행은 NULL = 수율로 보므로 판정이 바뀌지 않는다.
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 RDS에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-08_capa_criteria_basis.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.

BEGIN;
SET LOCAL search_path = public;

ALTER TABLE capa_action
    ADD COLUMN criteria_basis VARCHAR(10),
    ADD CONSTRAINT capa_action_criteria_basis_check CHECK (criteria_basis IN ('수율', '공정 변수', '기록·절차'));

ALTER TABLE capa_action_revision
    ADD COLUMN criteria_basis VARCHAR(10),
    ADD CONSTRAINT capa_action_revision_criteria_basis_check CHECK (criteria_basis IN ('수율', '공정 변수', '기록·절차'));

COMMENT ON COLUMN capa_action.criteria_basis IS '합격기준의 성격. 수율 / 공정 변수 / 기록·절차. 수율이면 유효성 판정 = 조치 후 배치 수율 판정, 그 밖에는 판단 보류(재발 시 미흡). NULL(이전 데이터)은 수율로 본다';
COMMENT ON COLUMN capa_action.effectiveness IS '유효성 판정. 유효 / 미흡 / 판단 보류. 합격기준 성격(criteria_basis)에 따라 서버가 정한다';
COMMENT ON COLUMN capa_action_revision.criteria_basis IS '합격기준의 성격. 수율 / 공정 변수 / 기록·절차. 평가 계획 단계의 검토 대기 행. 확정 시 capa_action.criteria_basis';
COMMENT ON COLUMN capa_action_revision.effectiveness IS '유효성 판정. 유효 / 미흡 / 판단 보류. 서버가 조치 후 배치 수율과 합격기준 성격으로 정한 값 (Agent가 정하지 않는다). 승인 시 capa_action.effectiveness';
COMMENT ON COLUMN capa_action_revision.eval_batches IS '평가에 쓴 조치 후 배치. [{"order_id", "step_no", "batch_no", "yield_pct", "yield_lower_limit", "meets_limit", "chipped_pct"}]. 승인 시 capa_eval_batch';

COMMIT;
