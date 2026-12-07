-- 초기 35개 테이블(fd1be20)에서 와이어프레임 마이그레이션 직전의 ERD로 올린다.
-- 이미 후속 변경이 있는 DB에서도 빠진 배치 열을 추가할 수 있다.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = public;

ALTER TABLE manufacturing_order
    ALTER COLUMN instructor_id DROP NOT NULL,
    ALTER COLUMN instructed_date DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS source_type VARCHAR(20);

ALTER TABLE mo_step ADD COLUMN IF NOT EXISTS yield_upper_limit NUMERIC(6,3);
ALTER TABLE ps_process_step ADD COLUMN IF NOT EXISTS yield_upper_limit NUMERIC(6,3);
ALTER TABLE batch_record ALTER COLUMN recorder_id DROP NOT NULL;

ALTER TABLE br_step
    ALTER COLUMN operator_id DROP NOT NULL,
    ALTER COLUMN verifier_id DROP NOT NULL,
    ALTER COLUMN work_desc DROP NOT NULL,
    ALTER COLUMN actual_output DROP NOT NULL,
    ALTER COLUMN yield_pct DROP NOT NULL,
    ALTER COLUMN work_start DROP NOT NULL,
    ALTER COLUMN work_end DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS reject_count INTEGER,
    ADD COLUMN IF NOT EXISTS yield_basis_qty NUMERIC,
    ADD COLUMN IF NOT EXISTS yield_basis_unit VARCHAR(20),
    ADD COLUMN IF NOT EXISTS yield_basis_type VARCHAR(30);

-- 서버가 같은 열 타입과 식으로 생성한 CHECK 정의를 비교한다.
CREATE TEMP TABLE expected_order_source (
    source_type VARCHAR(20) CHECK (source_type IN ('lek', 'synthetic'))
) ON COMMIT DROP;
DO $$
DECLARE
    mismatch record;
    expected_check text;
    stored_check text;
BEGIN
    SELECT spec.*, format_type(a.atttypid, a.atttypmod) AS actual_type INTO mismatch
    FROM (VALUES ('manufacturing_order'::regclass, 'source_type', 'character varying(20)'),
                 ('br_step'::regclass, 'yield_basis_qty', 'numeric'),
                 ('br_step'::regclass, 'yield_basis_unit', 'character varying(20)'),
                 ('br_step'::regclass, 'yield_basis_type', 'character varying(30)')) AS spec(tbl, col, expected_type)
    JOIN pg_attribute a ON a.attrelid=spec.tbl AND a.attname=spec.col
    WHERE format_type(a.atttypid, a.atttypmod) <> spec.expected_type OR a.attnotnull OR a.atthasdef
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '%.% 열 정의가 다릅니다 (현재 타입 %, 기대 타입 %, NULL 허용, 기본값 없음)',
            mismatch.tbl, mismatch.col, mismatch.actual_type, mismatch.expected_type;
    END IF;

    SELECT pg_get_constraintdef(oid) INTO STRICT expected_check FROM pg_constraint
    WHERE conrelid='pg_temp.expected_order_source'::regclass AND contype='c';
    SELECT pg_get_constraintdef(oid) INTO stored_check FROM pg_constraint
    WHERE conrelid='public.manufacturing_order'::regclass AND conname='manufacturing_order_source_type_check';
    IF NOT FOUND THEN
        EXECUTE format('ALTER TABLE public.manufacturing_order ADD CONSTRAINT manufacturing_order_source_type_check %s',
                       expected_check);
    ELSIF stored_check <> expected_check THEN
        -- pg_dump의 CHECK를 다시 파싱하면 배열 원소의 캐스트 표기가 달라질 수 있다.
        EXECUTE format('ALTER TABLE pg_temp.expected_order_source ADD CONSTRAINT restored_check %s', expected_check);
        IF stored_check <> (SELECT pg_get_constraintdef(oid) FROM pg_constraint
                            WHERE conrelid='pg_temp.expected_order_source'::regclass AND conname='restored_check') THEN
            RAISE EXCEPTION 'manufacturing_order_source_type_check 정의 불일치 (기대 %, 현재 %)', expected_check,stored_check;
        END IF;
    END IF;
END $$;

ALTER TABLE incident_report
    ALTER COLUMN compare_avg_yield DROP NOT NULL,
    ALTER COLUMN yield_upper_limit DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS yield_calc_basis VARCHAR(10) DEFAULT 'MASS' NOT NULL
        CONSTRAINT incident_report_yield_calc_basis_check CHECK (yield_calc_basis IN ('MASS', 'COUNT')),
    ADD COLUMN IF NOT EXISTS status VARCHAR(20) DEFAULT '발생보고서 작성 중' NOT NULL
        CONSTRAINT incident_report_status_check CHECK (status IN ('발생보고서 작성 중', '발생보고서 확인 중',
            'RCA 진행 중', 'RCA 보고서 작성 중', 'RCA 보고서 검토 중', 'CAPA 진행 중',
            'CAPA 보고서 작성 중', '완료보고서 작성 중', '완료')),
    ADD COLUMN IF NOT EXISTS approved_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    ADD COLUMN IF NOT EXISTS approver_id INTEGER REFERENCES people (person_id);

ALTER TABLE rca_report ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL;
ALTER TABLE capa_plan ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL;

CREATE TABLE IF NOT EXISTS process_param (
    param_id SERIAL NOT NULL,
    param_code VARCHAR(50) NOT NULL,
    param_name VARCHAR(100) NOT NULL,
    unit VARCHAR(20),
    process_id INTEGER NOT NULL,
    CONSTRAINT process_param_pkey PRIMARY KEY (param_id),
    CONSTRAINT process_param_process_id_fkey FOREIGN KEY (process_id) REFERENCES process (process_id),
    CONSTRAINT process_param_param_code_key UNIQUE (param_code)
);

CREATE TABLE IF NOT EXISTS ps_ipc_spec (
    step_no INTEGER NOT NULL,
    ps_id INTEGER NOT NULL,
    ipc_item_id INTEGER NOT NULL,
    lower_limit NUMERIC,
    upper_limit NUMERIC,
    CONSTRAINT ps_ipc_spec_pkey PRIMARY KEY (step_no, ps_id, ipc_item_id),
    CONSTRAINT ps_ipc_spec_step_no_fkey FOREIGN KEY (step_no, ps_id) REFERENCES ps_process_step (step_no, ps_id),
    CONSTRAINT ps_ipc_spec_ipc_item_id_fkey FOREIGN KEY (ipc_item_id) REFERENCES ipc_item (ipc_item_id)
);

CREATE TABLE IF NOT EXISTS br_process_condition (
    value_kind VARCHAR(10) NOT NULL,
    seq INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    param_id INTEGER NOT NULL,
    value NUMERIC,
    observed_at TIMESTAMP,
    CONSTRAINT br_process_condition_pkey PRIMARY KEY (value_kind, seq, step_no, order_id, param_id),
    CONSTRAINT br_process_condition_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id),
    CONSTRAINT br_process_condition_param_id_fkey FOREIGN KEY (param_id) REFERENCES process_param (param_id),
    CONSTRAINT br_process_condition_value_kind_check CHECK (value_kind IN ('설정', '실측'))
);

CREATE TABLE IF NOT EXISTS br_step_loss (
    loss_seq INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    loss_type VARCHAR(50) NOT NULL,
    loss_qty NUMERIC NOT NULL,
    loss_unit VARCHAR(20) NOT NULL,
    scope_type VARCHAR(20) NOT NULL,
    elapsed_from_min NUMERIC,
    elapsed_to_min NUMERIC,
    detection_point VARCHAR(50),
    source_ref TEXT NOT NULL,
    CONSTRAINT br_step_loss_pkey PRIMARY KEY (loss_seq, step_no, order_id),
    CONSTRAINT br_step_loss_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id),
    CONSTRAINT br_step_loss_scope_type_check CHECK (scope_type IN ('STEP_TOTAL', 'WINDOW', 'OUTSIDE_WINDOW'))
);

CREATE TABLE IF NOT EXISTS capa_eval_batch (
    action_type VARCHAR(10) NOT NULL,
    cause_no INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    CONSTRAINT capa_eval_batch_pkey PRIMARY KEY (action_type, cause_no, rca_id, step_no, order_id),
    CONSTRAINT capa_eval_batch_action_type_fkey FOREIGN KEY (action_type, cause_no, rca_id) REFERENCES capa_action (action_type, cause_no, rca_id),
    CONSTRAINT capa_eval_batch_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id)
);

CREATE TABLE IF NOT EXISTS notification (
    notification_id SERIAL NOT NULL,
    notification_type VARCHAR(20) NOT NULL,
    title VARCHAR(100) NOT NULL,
    summary VARCHAR(200) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    read_at TIMESTAMP,
    recipient_id INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    CONSTRAINT notification_pkey PRIMARY KEY (notification_id),
    CONSTRAINT notification_recipient_id_fkey FOREIGN KEY (recipient_id) REFERENCES people (person_id),
    CONSTRAINT notification_order_id_fkey FOREIGN KEY (order_id) REFERENCES manufacturing_order (order_id)
);

COMMIT;
