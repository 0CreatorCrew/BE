-- 보고서 관리(발생·RCA·CAPA·유효성 평가·완료) 워크플로를 위한 스키마 변경. 2026-12-06
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 DB에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-06_report_workflow.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.
-- 적용 후: 진행 중인 발생보고서마다 engineer_id(담당 공정 엔지니어)·qa_id(담당 품질 담당자)를 채워야
-- 보고서 편집·승인 API를 쓸 수 있다 (비어 있으면 403).

BEGIN;
SET LOCAL search_path = public;

-- 1. 배치 담당자 (보고서 편집·승인 권한, RCA 발송 알림 수신자)
ALTER TABLE incident_report
    ADD COLUMN engineer_id INTEGER,
    ADD COLUMN qa_id INTEGER,
    ADD CONSTRAINT incident_report_engineer_id_fkey
        FOREIGN KEY (engineer_id) REFERENCES people (person_id),
    ADD CONSTRAINT incident_report_qa_id_fkey
        FOREIGN KEY (qa_id) REFERENCES people (person_id);
COMMENT ON COLUMN incident_report.engineer_id IS '담당 공정 엔지니어 ID. 이 배치의 발생보고서 승인·RCA 보고서 편집과 발송을 맡는다. 발생보고서를 만드는 쪽(수율 감지)이 채운다. NULL이면 아무도 승인할 수 없음';
COMMENT ON COLUMN incident_report.qa_id IS '담당 품질 담당자 ID. 이 배치의 RCA 보고서 승인·CAPA·유효성 평가·완료보고서를 맡고 RCA 발송 알림을 받는다. 발생보고서를 만드는 쪽(수율 감지)이 채운다';

-- 2. CAPA 유효성 평가 (보고서 단위 종합 평가)
CREATE TABLE capa_effectiveness_review (
    capa_id INTEGER NOT NULL,
    evidence_summary TEXT,
    review_opinion TEXT,
    overall_judgment VARCHAR(10),
    reviewer_id INTEGER,
    approved_at TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT capa_effectiveness_review_pkey PRIMARY KEY (capa_id),
    CONSTRAINT capa_effectiveness_review_capa_id_fkey FOREIGN KEY (capa_id) REFERENCES capa_plan (capa_id),
    CONSTRAINT capa_effectiveness_review_reviewer_id_fkey FOREIGN KEY (reviewer_id) REFERENCES people (person_id),
    CONSTRAINT capa_effectiveness_review_overall_judgment_check CHECK (overall_judgment IN ('효과적', '미흡', '추가 관찰'))
);
COMMENT ON TABLE capa_effectiveness_review IS 'CAPA 유효성 평가. CAPA 1건당 1건 (보고서 단위). 조치별 평가 칸(capa_action.eval_result 등)과 별개로 QA 담당자의 종합 평가를 기록';
COMMENT ON COLUMN capa_effectiveness_review.capa_id IS 'CAPA ID. PK: CAPA 1건당 유효성 평가 1건';
COMMENT ON COLUMN capa_effectiveness_review.evidence_summary IS '평가 근거 요약';
COMMENT ON COLUMN capa_effectiveness_review.review_opinion IS '평가 의견. 유효성 평가 완료 전에 앱에서 필수 확인';
COMMENT ON COLUMN capa_effectiveness_review.overall_judgment IS '종합 판정. CHECK IN (효과적, 미흡, 추가 관찰). 유효성 평가 완료 전에 앱에서 필수 확인';
COMMENT ON COLUMN capa_effectiveness_review.reviewer_id IS '평가자 ID. 마지막으로 저장하거나 완료한 품질 담당자';
COMMENT ON COLUMN capa_effectiveness_review.approved_at IS '유효성 평가 완료 일시. NULL이면 임시 저장 상태';
COMMENT ON COLUMN capa_effectiveness_review.updated_at IS '최근 갱신 일시. 수정 시 앱에서 갱신';

-- 3. 알림 유형: 보고서 발송 알림 추가 (CHECK 없음, 코멘트만)
COMMENT ON COLUMN notification.notification_type IS '알림 유형. 수율 감지: incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈). 보고서: RCA 보고서 (공정 엔지니어가 품질 담당자에게 발송). 화면 이름은 수율 이상 → 이상 추세';

COMMIT;

-- 롤백 (유효성 평가 기록과 담당자 지정이 사라지므로 먼저 백업한다)
-- BEGIN;
-- DROP TABLE public.capa_effectiveness_review;
-- ALTER TABLE public.incident_report DROP COLUMN qa_id, DROP COLUMN engineer_id;
-- COMMIT;
