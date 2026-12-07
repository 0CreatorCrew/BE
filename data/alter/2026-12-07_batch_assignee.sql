-- 배치 담당자(공정 엔지니어·품질 담당자)를 위한 스키마 변경. 2026-12-07
-- 이미 데이터가 있는 RDS에만 적용한다. 로컬 docker compose는 data/schema.sql로 만들어지므로 실행하지 않는다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-07_batch_assignee.sql

BEGIN;

ALTER TABLE manufacturing_order
    ADD COLUMN engineer_id INTEGER,
    ADD COLUMN qa_id INTEGER;
ALTER TABLE manufacturing_order
    ADD CONSTRAINT manufacturing_order_engineer_id_fkey FOREIGN KEY (engineer_id) REFERENCES people (person_id),
    ADD CONSTRAINT manufacturing_order_qa_id_fkey FOREIGN KEY (qa_id) REFERENCES people (person_id);
COMMENT ON COLUMN manufacturing_order.engineer_id IS '담당 공정 엔지니어 ID. 수율 일탈 알림을 받고 발생보고서·RCA 보고서를 맡는다. 사건을 만들 때 incident_report.engineer_id로 복사. 정해지지 않았으면 NULL';
COMMENT ON COLUMN manufacturing_order.qa_id IS '담당 품질 담당자 ID. RCA 보고서 검토 요청을 받고 CAPA·완료보고서를 맡는다. 사건을 만들 때 incident_report.qa_id로 복사. 정해지지 않았으면 NULL';

COMMIT;
