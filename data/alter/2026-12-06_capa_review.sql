-- CAPA Agent 실행 기록과 조치 검토 이력 테이블 추가. 2026-12-06
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 RDS에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-06_capa_review.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.

BEGIN;
SET LOCAL search_path = public;

-- CAPA Agent 실행 기록
CREATE TABLE capa_agent_run (
    run_id UUID NOT NULL,
    rca_id INTEGER NOT NULL,
    run_no INTEGER NOT NULL,
    status VARCHAR(10) NOT NULL,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    steps JSONB DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT capa_agent_run_pkey PRIMARY KEY (run_id),
    CONSTRAINT capa_agent_run_rca_id_fkey FOREIGN KEY (rca_id) REFERENCES rca_report (rca_id),
    CONSTRAINT capa_agent_run_rca_id_key UNIQUE (rca_id, run_no),
    CONSTRAINT capa_agent_run_status_check CHECK (status IN ('running', 'done', 'failed', 'cancelled'))
);
COMMENT ON TABLE capa_agent_run IS 'CAPA Agent 실행 기록';
COMMENT ON COLUMN capa_agent_run.run_id IS '실행 ID. 로그의 run_id, LangSmith 루트 run id와 같은 값';
COMMENT ON COLUMN capa_agent_run.rca_id IS 'RCA ID. CAPA는 RCA 1건당 1건이라 RCA 보고서를 참조';
COMMENT ON COLUMN capa_agent_run.run_no IS '실행 회차. CAPA 초안 작성 n회. UNIQUE (rca_id, run_no)';
COMMENT ON COLUMN capa_agent_run.status IS '실행 상태. CHECK IN (running, done, failed, cancelled)';
COMMENT ON COLUMN capa_agent_run.started_at IS '시작 일시';
COMMENT ON COLUMN capa_agent_run.finished_at IS '종료 일시. 진행 중이면 NULL';
COMMENT ON COLUMN capa_agent_run.steps IS '한 일 목록. [{"stage": 1, "text": "근거 찾기, ...", "at": "..."}]. 진행 중에도 덧붙임. 검토 이력(capa_action_revision.run_id)이 이 행을 참조하므로 행은 지우지 않고 steps만 비울 수 있다';

-- CAPA 조치 검토 이력
CREATE TABLE capa_action_revision (
    action_type VARCHAR(10) NOT NULL,
    cause_no INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    stage VARCHAR(10) NOT NULL,
    seq INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    status VARCHAR(10) NOT NULL,
    reason TEXT,
    risk_desc TEXT,
    action_desc TEXT,
    scope TEXT,
    containment_proposal TEXT,
    eval_metric TEXT,
    eval_scope TEXT,
    eval_period TEXT,
    acceptance_criteria TEXT,
    rationale TEXT,
    evidence JSONB DEFAULT '[]'::jsonb NOT NULL,
    run_id UUID,
    reviewer_id INTEGER,
    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT capa_action_revision_pkey PRIMARY KEY (action_type, cause_no, rca_id, stage, seq),
    CONSTRAINT capa_action_revision_cause_no_fkey FOREIGN KEY (cause_no, rca_id) REFERENCES rca_root_cause (cause_no, rca_id),
    CONSTRAINT capa_action_revision_run_id_fkey FOREIGN KEY (run_id) REFERENCES capa_agent_run (run_id),
    CONSTRAINT capa_action_revision_reviewer_id_fkey FOREIGN KEY (reviewer_id) REFERENCES people (person_id),
    CONSTRAINT capa_action_revision_action_type_check CHECK (action_type IN ('시정조치', '예방조치')),
    CONSTRAINT capa_action_revision_stage_check CHECK (stage IN ('초안', '평가 계획')),
    CONSTRAINT capa_action_revision_status_check CHECK (status IN ('검토 대기', '승인', '반려')),
    CONSTRAINT capa_action_revision_seq_check CHECK (seq >= 1),
    CONSTRAINT capa_action_revision_revision_check CHECK (revision >= 1),
    CONSTRAINT capa_action_revision_reason_check CHECK (status <> '반려' OR (reason IS NOT NULL AND btrim(reason) <> ''))
);
COMMENT ON TABLE capa_action_revision IS 'CAPA 조치 검토 이력';
COMMENT ON COLUMN capa_action_revision.action_type IS '조치 유형. 시정조치 / 예방조치';
COMMENT ON COLUMN capa_action_revision.cause_no IS '원인 번호. R1=1, R2=2 … 최대 18';
COMMENT ON COLUMN capa_action_revision.rca_id IS 'RCA ID';
COMMENT ON COLUMN capa_action_revision.stage IS '검토 단계. 초안(조치 내용) / 평가 계획(유효성 평가). 단계마다 승인을 따로 받는다';
COMMENT ON COLUMN capa_action_revision.seq IS '이벤트 순번. 같은 조치·단계에서 1부터. 검토 대기·승인·반려가 한 건씩 쌓인다 (PK 충돌 = 같은 순번을 다른 요청이 먼저 저장)';
COMMENT ON COLUMN capa_action_revision.revision IS '버전. 검토 대기 행이 생길 때마다 +1. 승인·반려 행은 대상 버전과 같은 값';
COMMENT ON COLUMN capa_action_revision.status IS '검토 상태. CHECK IN (검토 대기, 승인, 반려). 반려는 다시 검토 대기(새 버전)로만 이어진다';
COMMENT ON COLUMN capa_action_revision.reason IS '반려 사유. 반려일 때 필수, 그 밖에는 NULL';
COMMENT ON COLUMN capa_action_revision.risk_desc IS '연계 원인 / 위험. 초안 단계의 검토 대기 행에만 값이 있다. 확정 시 capa_action.risk_desc';
COMMENT ON COLUMN capa_action_revision.action_desc IS '조치 내용. 초안 단계의 검토 대기 행. 확정 시 capa_action.action_desc';
COMMENT ON COLUMN capa_action_revision.scope IS '적용 범위. 초안 단계의 검토 대기 행. 확정 시 capa_action.scope';
COMMENT ON COLUMN capa_action_revision.containment_proposal IS '즉시조치 제안. 초안 단계의 시정조치 검토 대기 행에만. 영향 범위 확인용으로 보여 주기만 하고 capa_action에는 저장하지 않는다';
COMMENT ON COLUMN capa_action_revision.eval_metric IS '평가 지표 / 방법. 평가 계획 단계의 검토 대기 행. 확정 시 capa_action.eval_metric';
COMMENT ON COLUMN capa_action_revision.eval_scope IS '관찰 범위 / 데이터. 평가 계획 단계의 검토 대기 행. 확정 시 capa_action.eval_scope';
COMMENT ON COLUMN capa_action_revision.eval_period IS '관찰기간 / 주기. 평가 계획 단계의 검토 대기 행. 확정 시 capa_action.eval_period';
COMMENT ON COLUMN capa_action_revision.acceptance_criteria IS '사전 합격기준 제안. 평가 계획 단계의 검토 대기 행. Agent가 제안으로 채우고 승인자가 확정한 값이 capa_action.acceptance_criteria가 된다';
COMMENT ON COLUMN capa_action_revision.rationale IS '제안 이유. RCA와 검색 근거가 이 내용을 뒷받침하는 이유';
COMMENT ON COLUMN capa_action_revision.evidence IS '근거 목록. [{"kind": "document", "label": "...", "ref": "chunk_id", "location": "PDF 111쪽"}]. 성공한 검색 호출에서 서버가 붙인 근거만';
COMMENT ON COLUMN capa_action_revision.run_id IS '이 행을 만든 CAPA Agent 실행 ID. 사람이 결정한 승인·반려 행은 NULL';
COMMENT ON COLUMN capa_action_revision.reviewer_id IS '승인·반려한 사람 ID. Agent가 만든 검토 대기 행은 NULL';
COMMENT ON COLUMN capa_action_revision.recorded_at IS '기록 일시';

COMMIT;

-- 롤백 시 검토 이력은 사라진다. 승인되어 capa_action에 확정된 조치는 그대로 남는다.
-- BEGIN;
-- DROP TABLE public.capa_action_revision;
-- DROP TABLE public.capa_agent_run;
-- COMMIT;
