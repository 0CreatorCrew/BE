-- RCA Agent 결과 저장을 위한 스키마 변경. 2026-12-04
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 RDS에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-04_rca_agent.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.

BEGIN;

-- 1. 가설 우선순위·근거 점수·판정 이유
ALTER TABLE rca_hypothesis
    ADD COLUMN priority SMALLINT,
    ADD COLUMN score NUMERIC(4,3),
    ADD COLUMN rationale TEXT;
ALTER TABLE rca_hypothesis ADD CONSTRAINT rca_hypothesis_priority_check CHECK (priority >= 1);
ALTER TABLE rca_hypothesis ADD CONSTRAINT rca_hypothesis_score_check CHECK (score BETWEEN 0 AND 1);
COMMENT ON COLUMN rca_hypothesis.priority IS '우선순위. 1이 가장 유력. RCA Agent가 근거 점수와 판정으로 매김';
COMMENT ON COLUMN rca_hypothesis.score IS '근거 점수. 0~1. 근거 강도·이탈 정도·수율과의 연관성·변수 중요도로 계산';
COMMENT ON COLUMN rca_hypothesis.rationale IS '판정 이유. 채택·보류·기각·미확인으로 본 이유와 우선순위 근거';

-- 2. Why별 근거
ALTER TABLE rca_five_why ADD COLUMN evidence JSONB DEFAULT '[]'::jsonb NOT NULL;
COMMENT ON COLUMN rca_five_why.evidence IS '근거 목록. [{"kind": "stat", "tool": "compare_to_usual", "summary": "셋업 시간 212분, 평소 48분", "variables": [...], "batches": [...], "ref": {...}}]. 확인이면 데이터·문서 근거가 1개 이상';

-- 3. 조사 데이터의 분석 변수 이름 (배치별 값 그래프 재계산용)
ALTER TABLE rca_data_source ADD COLUMN variable_name VARCHAR(100);
COMMENT ON COLUMN rca_data_source.variable_name IS '분석 변수 이름. 배치 비교 변수 열 이름 (예: setup_duration_min). 배치별 값 그래프를 다시 계산할 때 사용. 기록 항목이면 NULL';

COMMIT;
