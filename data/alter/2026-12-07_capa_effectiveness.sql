-- CAPA 유효성 평가 단계: 검토 이력에 단계 값과 평가 결과 칸 추가. 2026-12-07
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 RDS에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-07_capa_effectiveness.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.

BEGIN;
SET LOCAL search_path = public;

ALTER TABLE capa_action_revision
    ADD COLUMN eval_result TEXT,
    ADD COLUMN effectiveness VARCHAR(10),
    ADD COLUMN judgment_basis TEXT,
    ADD COLUMN eval_batches JSONB,
    DROP CONSTRAINT capa_action_revision_stage_check,
    ADD CONSTRAINT capa_action_revision_stage_check CHECK (stage IN ('초안', '평가 계획', '유효성 평가')),
    ADD CONSTRAINT capa_action_revision_effectiveness_check CHECK (effectiveness IN ('유효', '미흡', '판단 보류'));

COMMENT ON COLUMN capa_action_revision.stage IS '검토 단계. 초안(조치 내용) / 평가 계획(사전 합격기준) / 유효성 평가(확정 뒤 조치 완료 가정, 조치 후 배치로 판정). 단계마다 승인을 따로 받는다';
COMMENT ON COLUMN capa_action_revision.eval_result IS '평가 결과 / 증빙. 유효성 평가 단계의 검토 대기 행. 승인 시 capa_action.eval_result';
COMMENT ON COLUMN capa_action_revision.effectiveness IS '유효성 판정. 유효 / 미흡 / 판단 보류. 서버가 조치 후 배치 수율로 정한 값 (Agent가 정하지 않는다). 승인 시 capa_action.effectiveness';
COMMENT ON COLUMN capa_action_revision.judgment_basis IS '판정 근거. 유효성 평가 단계의 검토 대기 행. 승인 시 capa_action.judgment_basis';
COMMENT ON COLUMN capa_action_revision.eval_batches IS '평가에 쓴 조치 후 배치. [{"order_id", "step_no", "batch_no", "yield_pct", "yield_lower_limit", "meets_limit"}]. 승인 시 capa_eval_batch';

COMMIT;
