-- 기존 CreatorCrew DB에 ERD 변경을 적용한다. PostgreSQL 18.
-- 35개 테이블의 초기 스키마와 ERD를 일부 적용한 기존 볼륨에서 실행할 수 있다.
-- 기존 제품에 product_code가 비어 있으면 실제 제품 코드를 채운 후 실행한다.
BEGIN;
SET LOCAL search_path = public;

ALTER TABLE product
    ADD COLUMN IF NOT EXISTS product_code VARCHAR(20);

DO $product_code$
BEGIN
    IF EXISTS (SELECT FROM product WHERE product_code IS NULL) THEN
        RAISE EXCEPTION '기존 제품의 product_code가 필요합니다'
            USING HINT = 'product.product_code VARCHAR(20) 컬럼을 준비하고 실제 제품 코드를 채운 뒤 다시 실행하세요.';
    END IF;
END
$product_code$;
ALTER TABLE product ALTER COLUMN product_code SET NOT NULL;

ALTER TABLE people
    ADD COLUMN IF NOT EXISTS login_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS pwd_hash TEXT;

ALTER TABLE material
    ADD COLUMN IF NOT EXISTS is_active_ingredient BOOLEAN DEFAULT false NOT NULL;

ALTER TABLE manufacturing_order
    ALTER COLUMN instructor_id DROP NOT NULL,
    ALTER COLUMN instructed_date DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS source_type VARCHAR(20);

ALTER TABLE mo_step
    ADD COLUMN IF NOT EXISTS yield_upper_limit NUMERIC(6,3);
ALTER TABLE mo_step
    ALTER COLUMN yield_lower_limit TYPE NUMERIC(6,3),
    ALTER COLUMN yield_upper_limit TYPE NUMERIC(6,3);

ALTER TABLE batch_record
    ALTER COLUMN recorder_id DROP NOT NULL;

ALTER TABLE ps_process_step
    ADD COLUMN IF NOT EXISTS yield_upper_limit NUMERIC(6,3);
ALTER TABLE ps_process_step
    ALTER COLUMN yield_lower_limit TYPE NUMERIC(6,3),
    ALTER COLUMN yield_upper_limit TYPE NUMERIC(6,3);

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

ALTER TABLE incident_report
    ALTER COLUMN reported_at DROP NOT NULL,
    ALTER COLUMN department DROP NOT NULL,
    ALTER COLUMN compare_avg_yield DROP NOT NULL,
    ALTER COLUMN yield_lower_limit TYPE NUMERIC(6,3),
    ALTER COLUMN yield_upper_limit TYPE NUMERIC(6,3),
    ALTER COLUMN yield_upper_limit DROP NOT NULL,
    ALTER COLUMN initial_action DROP NOT NULL,
    ALTER COLUMN initial_action_from DROP NOT NULL,
    ALTER COLUMN disposition DROP NOT NULL,
    ALTER COLUMN reporter_id DROP NOT NULL,
    ALTER COLUMN initial_action_person_id DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS yield_calc_basis VARCHAR(10) DEFAULT 'MASS' NOT NULL,
    ADD COLUMN IF NOT EXISTS status VARCHAR(20) DEFAULT '발생보고서 작성 중' NOT NULL,
    ADD COLUMN IF NOT EXISTS approved_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    ADD COLUMN IF NOT EXISTS approver_id INTEGER;

ALTER TABLE rca_report
    ALTER COLUMN department DROP NOT NULL,
    ALTER COLUMN investigation_scope DROP NOT NULL,
    ALTER COLUMN observed_problem DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL;

ALTER TABLE rca_data_source
    ADD COLUMN IF NOT EXISTS category_6m VARCHAR(10),
    ADD COLUMN IF NOT EXISTS current_value VARCHAR(50),
    ADD COLUMN IF NOT EXISTS usual_value VARCHAR(50),
    ADD COLUMN IF NOT EXISTS factor_order INTEGER,
    ADD COLUMN IF NOT EXISTS related_causes VARCHAR(50),
    ADD COLUMN IF NOT EXISTS variable_name VARCHAR(100);

ALTER TABLE rca_hypothesis
    ADD COLUMN IF NOT EXISTS category_6m VARCHAR(10),
    ADD COLUMN IF NOT EXISTS title VARCHAR(100),
    ADD COLUMN IF NOT EXISTS key_value VARCHAR(50),
    ADD COLUMN IF NOT EXISTS priority SMALLINT,
    ADD COLUMN IF NOT EXISTS score NUMERIC(4,3),
    ADD COLUMN IF NOT EXISTS rationale TEXT;

ALTER TABLE capa_plan
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL;

ALTER TABLE br_tableting_summary
    ADD COLUMN IF NOT EXISTS setup_duration_min NUMERIC,
    ADD COLUMN IF NOT EXISTS setup_stop_min NUMERIC,
    ADD COLUMN IF NOT EXISTS production_stop_min NUMERIC,
    ADD COLUMN IF NOT EXISTS trial_run_count INTEGER,
    ADD COLUMN IF NOT EXISTS stop_reason TEXT;

-- ERD에서 추가한 테이블

CREATE TABLE IF NOT EXISTS process_param (
    param_id SERIAL NOT NULL,
    param_code VARCHAR(50) NOT NULL,
    param_name VARCHAR(100) NOT NULL,
    unit VARCHAR(20),
    process_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ps_ipc_spec (
    step_no INTEGER NOT NULL,
    ps_id INTEGER NOT NULL,
    ipc_item_id INTEGER NOT NULL,
    lower_limit NUMERIC,
    upper_limit NUMERIC
);

CREATE TABLE IF NOT EXISTS br_process_condition (
    value_kind VARCHAR(10) NOT NULL,
    seq INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    param_id INTEGER NOT NULL,
    value NUMERIC,
    observed_at TIMESTAMP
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
    source_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rca_five_why (
    why_seq INTEGER NOT NULL,
    hypothesis_id INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    confirmation VARCHAR(4) NOT NULL
);
ALTER TABLE rca_five_why ADD COLUMN IF NOT EXISTS evidence JSONB DEFAULT '[]'::jsonb NOT NULL;

CREATE TABLE IF NOT EXISTS rca_report_field_edit (
    field_key VARCHAR(100) NOT NULL,
    rca_id INTEGER NOT NULL,
    edited_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    editor_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS rca_agent_run (
    run_id UUID NOT NULL,
    run_no INTEGER NOT NULL,
    status VARCHAR(10) NOT NULL,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    steps JSONB DEFAULT '[]'::jsonb NOT NULL,
    incident_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS capa_eval_batch (
    action_type VARCHAR(10) NOT NULL,
    cause_no INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS notification (
    notification_id SERIAL NOT NULL,
    notification_type VARCHAR(20) NOT NULL,
    title VARCHAR(100) NOT NULL,
    summary VARCHAR(200) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    read_at TIMESTAMP,
    recipient_id INTEGER NOT NULL,
    order_id INTEGER NOT NULL
);
ALTER TABLE notification ADD COLUMN IF NOT EXISTS dismissed_at TIMESTAMP;

CREATE TABLE IF NOT EXISTS chat_thread (
    thread_id UUID NOT NULL,
    user_id VARCHAR(100) NOT NULL,
    title VARCHAR(200) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL
);
ALTER TABLE chat_thread ADD COLUMN IF NOT EXISTS owner_person_id INTEGER
    REFERENCES people (person_id) ON DELETE SET NULL;

-- p8_3 시연 배치별 타정 수율 기준
CREATE TABLE IF NOT EXISTS demo_tableting_yield (
    product INTEGER NOT NULL,
    batch TEXT NOT NULL,
    batch_role TEXT NOT NULL,
    target_qty INTEGER NOT NULL,
    produced INTEGER NOT NULL,
    other_waste INTEGER NOT NULL,
    chipped INTEGER NOT NULL,
    yield_lower_pct NUMERIC(5,2),
    CONSTRAINT demo_tableting_yield_pkey PRIMARY KEY (product, batch),
    CONSTRAINT demo_tableting_yield_batch_role_check CHECK (batch_role IN ('비교', '조사', '후속')),
    CONSTRAINT demo_tableting_yield_target_qty_check CHECK (target_qty > 0),
    CONSTRAINT demo_tableting_yield_other_waste_check CHECK (other_waste >= 0),
    CONSTRAINT demo_tableting_yield_yield_lower_pct_check CHECK (yield_lower_pct BETWEEN 0 AND 100),
    CONSTRAINT demo_tableting_yield_check CHECK (produced + other_waste = target_qty),
    CONSTRAINT demo_tableting_yield_check1 CHECK (chipped BETWEEN 0 AND produced)
);

-- 이전 dump.sql을 적용한 p8_3의 RCA 열도 정본과 같은 타입으로 변환한다.
DO $rca_types$
BEGIN
    IF NOT EXISTS (
        SELECT FROM (VALUES
            ('rca_hypothesis', 'priority', 'smallint'),
            ('rca_hypothesis', 'score', 'numeric(4,3)'),
            ('rca_hypothesis', 'rationale', 'text'),
            ('rca_five_why', 'evidence', 'jsonb'),
            ('rca_data_source', 'variable_name', 'character varying(100)')
        ) AS expected(tbl, col, typ)
        JOIN pg_attribute a ON a.attrelid = expected.tbl::regclass AND a.attname = expected.col
        WHERE format_type(a.atttypid, a.atttypmod) <> expected.typ
    ) THEN
        RETURN;
    END IF;

    -- 명시적 캐스트에서 반올림·잘림으로 값이 바뀌면 전체 적용을 중단한다.
    IF EXISTS (SELECT FROM rca_hypothesis
               WHERE priority::numeric <> trunc(priority::numeric)
                  OR priority::numeric NOT BETWEEN 1 AND 32767
                  OR score::numeric <> round(score::numeric, 3)
                  OR score::numeric NOT BETWEEN 0 AND 1) THEN
        RAISE EXCEPTION 'rca_hypothesis.priority 또는 score를 손실 없이 변환할 수 없습니다';
    END IF;
    IF EXISTS (SELECT FROM rca_data_source WHERE char_length(variable_name) > 100) THEN
        RAISE EXCEPTION 'rca_data_source.variable_name이 100자를 초과합니다';
    END IF;
    IF EXISTS (SELECT FROM rca_five_why WHERE jsonb_typeof(evidence::jsonb) IS DISTINCT FROM 'array') THEN
        RAISE EXCEPTION 'rca_five_why.evidence에 JSON 배열이 필요합니다';
    END IF;

    ALTER TABLE rca_hypothesis
        DROP CONSTRAINT IF EXISTS rca_hypothesis_priority_check,
        DROP CONSTRAINT IF EXISTS rca_hypothesis_score_check;
    ALTER TABLE rca_hypothesis
        ALTER COLUMN priority TYPE SMALLINT USING priority::numeric::smallint,
        ALTER COLUMN score TYPE NUMERIC(4,3) USING score::numeric,
        ALTER COLUMN rationale TYPE TEXT;
    ALTER TABLE rca_data_source ALTER COLUMN variable_name TYPE VARCHAR(100);
    ALTER TABLE rca_five_why ALTER COLUMN evidence DROP DEFAULT;
    ALTER TABLE rca_five_why ALTER COLUMN evidence TYPE JSONB USING evidence::jsonb;
END
$rca_types$;
ALTER TABLE rca_five_why
    ALTER COLUMN evidence SET DEFAULT '[]'::jsonb,
    ALTER COLUMN evidence SET NOT NULL;

-- 과거 정본의 기본 키·외래 키 이름을 p8_3에 맞춘다. 외래 키는 열 쌍으로 대조한다.
DO $constraints$
DECLARE
    item record;
    cols text[];
    existing_name text;
    existing_definition text;
    legacy_name text;
    definition text;
BEGIN
    FOR item IN
        SELECT * FROM (VALUES
            ('br_process_condition', 'p', 'PK_BR_PROCESS_CONDITION', 'value_kind, seq, step_no, order_id, param_id', NULL::text, NULL::text),
            ('br_step_loss', 'p', 'PK_BR_STEP_LOSS', 'loss_seq, step_no, order_id', NULL, NULL),
            ('capa_eval_batch', 'p', 'PK_CAPA_EVAL_BATCH', 'action_type, cause_no, rca_id, step_no, order_id', NULL, NULL),
            ('chat_thread', 'p', 'PK_CHAT_THREAD', 'thread_id', NULL, NULL),
            ('notification', 'p', 'PK_NOTIFICATION', 'notification_id', NULL, NULL),
            ('process_param', 'p', 'PK_PROCESS_PARAM', 'param_id', NULL, NULL),
            ('ps_ipc_spec', 'p', 'PK_PS_IPC_SPEC', 'step_no, ps_id, ipc_item_id', NULL, NULL),
            ('rca_agent_run', 'p', 'PK_RCA_AGENT_RUN', 'run_id', NULL, NULL),
            ('rca_five_why', 'p', 'PK_RCA_FIVE_WHY', 'why_seq, hypothesis_id, rca_id', NULL, NULL),
            ('rca_report_field_edit', 'p', 'PK_RCA_REPORT_FIELD_EDIT', 'field_key, rca_id', NULL, NULL),
            ('people', 'u', 'people_login_id_key', 'login_id', NULL, NULL),
            ('process_param', 'u', 'process_param_param_code_key', 'param_code', NULL, NULL),
            ('product', 'u', 'product_product_code_key', 'product_code', NULL, NULL),
            ('rca_agent_run', 'u', 'rca_agent_run_incident_id_key', 'incident_id, run_no', NULL, NULL),
            ('br_process_condition', 'f', 'FK_br_step_TO_br_process_condition_1', 'step_no, order_id', 'br_step', 'step_no, order_id'),
            ('br_process_condition', 'f', 'FK_process_param_TO_br_process_condition_1', 'param_id', 'process_param', 'param_id'),
            ('br_step_loss', 'f', 'FK_br_step_TO_br_step_loss_1', 'step_no, order_id', 'br_step', 'step_no, order_id'),
            ('capa_eval_batch', 'f', 'FK_br_step_TO_capa_eval_batch_1', 'step_no, order_id', 'br_step', 'step_no, order_id'),
            ('capa_eval_batch', 'f', 'FK_capa_action_TO_capa_eval_batch_1', 'action_type, cause_no, rca_id', 'capa_action', 'action_type, cause_no, rca_id'),
            ('incident_report', 'f', 'incident_report_approver_id_fkey', 'approver_id', 'people', 'person_id'),
            ('notification', 'f', 'FK_manufacturing_order_TO_notification_1', 'order_id', 'manufacturing_order', 'order_id'),
            ('notification', 'f', 'FK_people_TO_notification_1', 'recipient_id', 'people', 'person_id'),
            ('process_param', 'f', 'FK_process_TO_process_param_1', 'process_id', 'process', 'process_id'),
            ('ps_ipc_spec', 'f', 'FK_ipc_item_TO_ps_ipc_spec_1', 'ipc_item_id', 'ipc_item', 'ipc_item_id'),
            ('ps_ipc_spec', 'f', 'FK_ps_process_step_TO_ps_ipc_spec_1', 'step_no, ps_id', 'ps_process_step', 'step_no, ps_id'),
            ('rca_agent_run', 'f', 'FK_incident_report_TO_rca_agent_run_1', 'incident_id', 'incident_report', 'incident_id'),
            ('rca_five_why', 'f', 'FK_rca_hypothesis_TO_rca_five_why_1', 'hypothesis_id, rca_id', 'rca_hypothesis', 'hypothesis_id, rca_id'),
            ('rca_report_field_edit', 'f', 'FK_people_TO_rca_report_field_edit_1', 'editor_id', 'people', 'person_id'),
            ('rca_report_field_edit', 'f', 'FK_rca_report_TO_rca_report_field_edit_1', 'rca_id', 'rca_report', 'rca_id')
        ) AS rules(tbl, kind, target_name, columns, parent_tbl, parent_columns)
        ORDER BY kind = 'f'
    LOOP
        cols := string_to_array(item.columns, ', ');
        SELECT c.conname, pg_get_constraintdef(c.oid)
            INTO existing_name, existing_definition
            FROM pg_constraint c
            WHERE c.conrelid = item.tbl::regclass AND c.contype = item.kind::"char"
              AND (item.parent_tbl IS NULL OR c.confrelid = item.parent_tbl::regclass)
              AND cardinality(c.conkey) = cardinality(cols)
              AND NOT EXISTS (
                  SELECT * FROM unnest(cols, string_to_array(item.parent_columns, ', '))
                  EXCEPT
                  SELECT src.attname::text, dst.attname::text
                  FROM unnest(c.conkey, c.confkey) AS k(src_num, dst_num)
                  JOIN pg_attribute src ON src.attrelid = c.conrelid AND src.attnum = k.src_num
                  LEFT JOIN pg_attribute dst ON dst.attrelid = c.confrelid AND dst.attnum = k.dst_num
              )
            ORDER BY (c.conname = item.target_name) DESC, c.conname
            LIMIT 1;
        CASE item.kind
            WHEN 'p' THEN
                legacy_name := item.tbl || '_pkey';
                definition := format('PRIMARY KEY (%s)', item.columns);
            WHEN 'u' THEN
                legacy_name := item.tbl || '_' || cols[1] || '_key';
                definition := format('UNIQUE (%s)', item.columns);
            WHEN 'f' THEN
                legacy_name := item.tbl || '_' || cols[1] || '_fkey';
                definition := format('FOREIGN KEY (%s) REFERENCES %I (%s)',
                                     item.columns, item.parent_tbl, item.parent_columns);
        END CASE;
        IF existing_name IS NULL THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I %s', item.tbl, item.target_name, definition);
        ELSIF existing_name IN (legacy_name, item.target_name) AND (
            (item.tbl = 'rca_five_why' AND existing_definition = 'PRIMARY KEY (hypothesis_id, rca_id, why_seq)')
            OR (item.tbl = 'rca_report_field_edit' AND existing_definition = 'PRIMARY KEY (rca_id, field_key)')
        ) THEN
            -- 두 복합 PK의 인덱스 열 순서도 바뀌었다. 외부 의존성이 있으면 전체가 롤백된다.
            EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I, ADD CONSTRAINT %I %s',
                           item.tbl, existing_name, item.target_name, definition);
        ELSIF existing_name = legacy_name AND existing_name <> item.target_name THEN
            EXECUTE format('ALTER TABLE %I RENAME CONSTRAINT %I TO %I',
                           item.tbl, existing_name, item.target_name);
        END IF;
    END LOOP;

    FOR item IN
        SELECT * FROM (VALUES
            ('br_process_condition', 'br_process_condition_value_kind_check',
             $def$CHECK (value_kind IN ('설정', '실측'))$def$),
            ('br_step_loss', 'br_step_loss_scope_type_check',
             $def$CHECK (scope_type IN ('STEP_TOTAL', 'WINDOW', 'OUTSIDE_WINDOW'))$def$),
            ('incident_report', 'incident_report_incident_type_check',
             $def$CHECK (incident_type IN ('수율 이상', '수율 일탈'))$def$),
            ('incident_report', 'incident_report_status_check',
             $def$CHECK (status IN ('발생보고서 작성 중', '발생보고서 확인 중',
                 'RCA 진행 중', 'RCA 보고서 작성 중', 'RCA 보고서 검토 중',
                 'CAPA 진행 중', 'CAPA 보고서 작성 중', '완료보고서 작성 중', '완료'))$def$),
            ('incident_report', 'incident_report_yield_calc_basis_check',
             $def$CHECK (yield_calc_basis IN ('MASS', 'COUNT'))$def$),
            ('manufacturing_order', 'manufacturing_order_source_type_check',
             $def$CHECK (source_type IN ('lek', 'synthetic'))$def$),
            ('rca_agent_run', 'rca_agent_run_status_check',
             $def$CHECK (status IN ('running', 'done', 'failed', 'cancelled'))$def$),
            ('rca_data_source', 'rca_data_source_category_6m_check',
             $def$CHECK (category_6m IN ('자재', '설비', '방법', '측정', '인력', '환경'))$def$),
            ('rca_data_source', 'rca_data_source_factor_order_check',
             'CHECK (factor_order BETWEEN 1 AND 6)'),
            ('rca_five_why', 'rca_five_why_confirmation_check',
             $def$CHECK (confirmation IN ('확인', '추정'))$def$),
            ('rca_five_why', 'rca_five_why_why_seq_check',
             'CHECK (why_seq BETWEEN 1 AND 5)'),
            ('rca_hypothesis', 'rca_hypothesis_category_6m_check',
             $def$CHECK (category_6m IN ('자재', '설비', '방법', '측정', '인력', '환경'))$def$),
            ('rca_hypothesis', 'rca_hypothesis_priority_check',
             'CHECK (priority >= 1)'),
            ('rca_hypothesis', 'rca_hypothesis_review_status_check',
             $def$CHECK (review_status IN ('채택', '보류', '기각', '미확인'))$def$),
            ('rca_hypothesis', 'rca_hypothesis_score_check',
             'CHECK (score BETWEEN 0 AND 1)')
        ) AS rules(table_name, constraint_name, definition)
    LOOP
        IF NOT EXISTS (
            SELECT FROM pg_constraint
            WHERE conrelid = item.table_name::regclass AND contype = 'c' AND conname = item.constraint_name
        ) THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I %s',
                           item.table_name, item.constraint_name, item.definition);
        END IF;
    END LOOP;
END
$constraints$;

COMMENT ON COLUMN product.product_code IS '제품 코드. UNIQUE. Lek code (예: 13). 화면 제품 선택(Code 13)에 사용';

COMMENT ON COLUMN material.is_active_ingredient IS '주성분 여부. 배치 카드의 원료 번호(주성분 로트)를 찾을 때 사용. Lek은 api_batch 원료만 true';

COMMENT ON COLUMN manufacturing_order.instructor_id IS '제조지시자 ID. Lek 적재분은 NULL (원본에 지시자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN manufacturing_order.batch_size_unit IS '제조 수량의 실단위 (e.g. 만 정)';
COMMENT ON COLUMN manufacturing_order.instructed_date IS '제조지시일자. Lek 적재분은 NULL (원본에 지시일자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN manufacturing_order.source_type IS '데이터 출처. Lek 원본 배치는 lek, 합성 시연 배치는 synthetic으로 기록한다. 출처를 확인할 수 없으면 NULL이다. CHECK IN (lek, synthetic)';

COMMENT ON TABLE process_param IS '공정 운전 인자 항목';
COMMENT ON COLUMN process_param.param_id IS '운전 인자 ID';
COMMENT ON COLUMN process_param.param_code IS '인자 코드. UNIQUE. 예: mixing_speed. 타정 인자는 br_tableting_log에 있으므로 등록하지 않음';
COMMENT ON COLUMN process_param.param_name IS '인자명';
COMMENT ON COLUMN process_param.unit IS '단위';
COMMENT ON COLUMN process_param.process_id IS '공정 ID';

COMMENT ON COLUMN mo_step.yield_upper_limit IS '공정별 수율 상한 기준(%)';

COMMENT ON COLUMN batch_record.recorder_id IS '제조기록자 ID. Lek 적재분은 NULL (원본에 기록자 없음). 실제 기록은 앱에서 필수 입력';

COMMENT ON COLUMN br_material_usage.record_id IS '제조기록서 ID';

COMMENT ON COLUMN ps_process_step.step_no IS '제품표준서 공정별 ID';
COMMENT ON COLUMN ps_process_step.yield_upper_limit IS '공정별 수율 상한 기준(%)';

COMMENT ON COLUMN br_step.operator_id IS '주요 작업자 ID. Lek 적재분은 NULL (원본에 작업자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.verifier_id IS '확인자 ID. Lek 적재분은 NULL (원본에 확인자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.work_desc IS '작업 내용. Lek 적재분은 NULL. 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.actual_output IS '작업 결과. Lek 적재분은 NULL (원본에 공정별 생산량 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.yield_pct IS '측정된 수율. 타정 공정은 Lek tbl_yield 적재. 그 외 공정의 Lek 적재분은 NULL. 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.work_start IS '작업시작 시간. Lek 적재분은 NULL (원본에 없음, 로그 시각으로 추정해 채우지 않음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.work_end IS '작업끝 시간. Lek 적재분은 NULL. 실제 기록은 앱에서 필수 입력. NULL이면 공정 진행 중일 수 있음';
COMMENT ON COLUMN br_step.reject_count IS '선별 불량 수량. 선별·포장 공정의 선별 불량 수량(정). 다른 공정은 NULL';
COMMENT ON COLUMN br_step.yield_basis_qty IS '수율 분모 수량';
COMMENT ON COLUMN br_step.yield_basis_unit IS '수율 계산 단위';
COMMENT ON COLUMN br_step.yield_basis_type IS '수율 분모 유형';

COMMENT ON COLUMN ps_step_equipment.step_no IS '제품표준서 공정별 ID';

COMMENT ON TABLE ps_ipc_spec IS '제품표준서별 공정 IPC 기준';
COMMENT ON COLUMN ps_ipc_spec.step_no IS '공정 순서';
COMMENT ON COLUMN ps_ipc_spec.ps_id IS '제품표준서 ID';
COMMENT ON COLUMN ps_ipc_spec.ipc_item_id IS 'IPC 항목 ID';
COMMENT ON COLUMN ps_ipc_spec.lower_limit IS '하한. ipc_item.unit 기준. 하한 없으면 NULL';
COMMENT ON COLUMN ps_ipc_spec.upper_limit IS '상한. ipc_item.unit 기준. 상한 없으면 NULL';

COMMENT ON TABLE br_process_condition IS '제조기록서별 공정 운전 인자';
COMMENT ON COLUMN br_process_condition.value_kind IS 'CHECK IN (''설정'',''실측'')';
COMMENT ON COLUMN br_process_condition.seq IS '순번. 같은 인자를 여러 번 기록할 때 1부터 증가';
COMMENT ON COLUMN br_process_condition.step_no IS '공정 순서';
COMMENT ON COLUMN br_process_condition.order_id IS '제조 ID';
COMMENT ON COLUMN br_process_condition.param_id IS '운전 인자 ID';
COMMENT ON COLUMN br_process_condition.value IS '값. process_param.unit 기준';
COMMENT ON COLUMN br_process_condition.observed_at IS '관측 일시';

COMMENT ON TABLE br_step_loss IS '공정별 손실 실적';
COMMENT ON COLUMN br_step_loss.loss_seq IS '손실 순번';
COMMENT ON COLUMN br_step_loss.step_no IS '공정 순서';
COMMENT ON COLUMN br_step_loss.order_id IS '제조 ID';
COMMENT ON COLUMN br_step_loss.loss_type IS '손실 유형. 손실 사유 코드';
COMMENT ON COLUMN br_step_loss.loss_qty IS '손실 수량';
COMMENT ON COLUMN br_step_loss.loss_unit IS '손실 단위. 손실 수량의 단위';
COMMENT ON COLUMN br_step_loss.scope_type IS '집계 범위. STEP_TOTAL은 공정 전체, WINDOW는 지정 구간, OUTSIDE_WINDOW는 지정 구간 밖이다. 동일 사유에는 한 집계 방식만 사용한다. CHECK IN (STEP_TOTAL, WINDOW, OUTSIDE_WINDOW)';
COMMENT ON COLUMN br_step_loss.elapsed_from_min IS '구간 시작(분). 공정 시작 기준 경과 분의 하한이며, 공정 전체 집계에서는 NULL이다.';
COMMENT ON COLUMN br_step_loss.elapsed_to_min IS '구간 종료(분). 공정 시작 기준 경과 분의 상한이며, 공정 전체 집계에서는 NULL이다.';
COMMENT ON COLUMN br_step_loss.detection_point IS '검출 위치. 불량이 확인된 위치 코드';
COMMENT ON COLUMN br_step_loss.source_ref IS '출처 참조. 선별 기록 등 손실 수량의 원천 참조';

COMMENT ON COLUMN incident_report.incident_type IS '발생 유형. CHECK IN (수율 이상, 수율 일탈). 화면 이름은 API에서 바꿈 (수율 이상 → 이상 추세)';
COMMENT ON COLUMN incident_report.reported_at IS '보고 일시. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.department IS '관할 부서. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_assessment IS '초기 원인 추정, 공정 및 제품 품질 영향. 발생 보고서 4절 제품 품질 영향 평가도 여기에 기록';
COMMENT ON COLUMN incident_report.initial_action IS '초기 조치 내용. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_action_from IS '초기 조치 시작 일시. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.disposition IS '제품 처분 상태. 출하 보류 및 격리 / 폐기 / 재가공 / 기타. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.reporter_id IS '보고자 ID. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_action_person_id IS '초기 조치 담당자 ID. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.yield_calc_basis IS '수율 계산 방식. MASS는 회수 질량과 투입 질량으로 계산한다. COUNT는 연결된 공정 기록의 양품 수량과 수율 분모로 해당 공정 전체의 수율을 계산한다. CHECK IN (MASS, COUNT)';
COMMENT ON COLUMN incident_report.status IS '진행 상태. 사건 전체 진행 상태 (발생·RCA·CAPA·완료가 1:1이라 여기서 하나로 관리). CHECK IN (발생보고서 작성 중, 발생보고서 확인 중, RCA 진행 중, RCA 보고서 작성 중, RCA 보고서 검토 중, CAPA 진행 중, CAPA 보고서 작성 중, 완료보고서 작성 중, 완료)';
COMMENT ON COLUMN incident_report.approved_at IS '승인 일시. 발생보고서 승인 일시. NULL이면 승인 전';
COMMENT ON COLUMN incident_report.updated_at IS '최근 갱신 일시. 수정 시 앱에서 갱신';
COMMENT ON COLUMN incident_report.approver_id IS '승인자 ID. 발생보고서 승인자 ID. NULL이면 승인 전';

COMMENT ON COLUMN rca_report.department IS '담당부서. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.investigation_scope IS '조사 기간 및 비교 범위. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.observed_problem IS '관찰된 문제. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.five_why IS '요약. 가설별 단계는 RCA 가설별 5 Why(rca_five_why)';
COMMENT ON COLUMN rca_report.updated_at IS '최근 갱신 일시. 수정 시 앱에서 갱신';

COMMENT ON COLUMN rca_data_source.category_6m IS '6M 범주. 근거 자료 화면의 탭. CHECK IN (자재, 설비, 방법, 측정, 인력, 환경)';
COMMENT ON COLUMN rca_data_source.current_value IS '이번 값. 단위 포함 표시값 (예: 212분, 기록 없음)';
COMMENT ON COLUMN rca_data_source.usual_value IS '평소 값. 비교 배치 기준 표시값 (예: 48분). 없으면 NULL';
COMMENT ON COLUMN rca_data_source.factor_order IS 'CHECK BETWEEN 1 AND 6. 1~6이면 RCA 결과의 영향을 준 인자, NULL이면 근거 자료 표에만 나옴. 배치별 값 그래프는 data_item으로 조회해 계산';
COMMENT ON COLUMN rca_data_source.related_causes IS '관련 원인 표시값. 예: R1,R2 / 보류 / ?. 분석할 때마다 다시 씀';
COMMENT ON COLUMN rca_data_source.variable_name IS '배치 비교 변수 열 이름 (예: setup_duration_min). 배치별 값 그래프 재계산용. 기록 항목이면 NULL';

COMMENT ON COLUMN rca_hypothesis.hypothesis_text IS '가설 내용. 6M 칸·원인 후보 카드의 설명 줄, 근거 자료 탭의 요약 한 줄';
COMMENT ON COLUMN rca_hypothesis.review_status IS '리뷰 상태. CHECK IN (채택, 보류, 기각, 미확인). 채택은 rca_root_cause가 참조, 미확인은 원인 후보 카드의 ?';
COMMENT ON COLUMN rca_hypothesis.category_6m IS '6M 범주. CHECK IN (자재, 설비, 방법, 측정, 인력, 환경). 원인 후보의 공정 칸: 자재면 원료, 그 외는 발생 공정명';
COMMENT ON COLUMN rca_hypothesis.title IS '짧은 이름. 예: 셋업 장기화, 주성분 로트 205, 원인 미확인';
COMMENT ON COLUMN rca_hypothesis.key_value IS '대표 값. 단위 포함 표시값 (예: 212분, 205 로트, 42,173정)';
COMMENT ON COLUMN rca_hypothesis.priority IS 'CHECK >= 1. 1이 가장 유력. RCA Agent가 근거 점수와 판정으로 매김';
COMMENT ON COLUMN rca_hypothesis.score IS 'CHECK BETWEEN 0 AND 1. 근거 강도·이탈 정도·수율과의 연관성·변수 중요도로 계산';
COMMENT ON COLUMN rca_hypothesis.rationale IS '판정 이유. 채택·보류·기각·미확인으로 본 이유와 우선순위 근거';

COMMENT ON COLUMN rca_root_cause.hypothesis_id IS '검토 가설 ID. 같은 RCA의 검토 가설 참조 (NULL 허용). FOREIGN KEY (rca_id, hypothesis_id) REFERENCES rca_hypothesis (rca_id, hypothesis_id). ERDCloud는 rca_id를 두 관계가 공유하는 복합 FK를 표현 못 함 → DDL에 직접 추가';

COMMENT ON TABLE rca_five_why IS 'RCA 가설별 5 Why';
COMMENT ON COLUMN rca_five_why.hypothesis_id IS '원인 번호(R1, R2)는 rca_root_cause.hypothesis_id로 찾음. FK (hypothesis_id, rca_id) → rca_hypothesis';
COMMENT ON COLUMN rca_five_why.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_five_why.why_seq IS 'CHECK BETWEEN 1 AND 5';
COMMENT ON COLUMN rca_five_why.question IS '질문. 예: 왜 셋업이 길어졌나';
COMMENT ON COLUMN rca_five_why.answer IS '답. 예: 203분 정지';
COMMENT ON COLUMN rca_five_why.confirmation IS '확인 여부. CHECK IN (확인, 추정). 기록으로 확인했으면 확인';
COMMENT ON COLUMN rca_five_why.evidence IS '[{kind, tool, summary, variables, batches, ref}]. 확인이면 데이터·문서 근거가 1개 이상';

COMMENT ON TABLE rca_report_field_edit IS 'RCA 보고서 칸별 수정 기록';
COMMENT ON COLUMN rca_report_field_edit.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_report_field_edit.field_key IS '칸 키. 예: observed_problem, root_cause:2:cause_desc. 행이 없으면 Agent 초안, 기록에서 온 칸(잠김)은 앱에서 정함';
COMMENT ON COLUMN rca_report_field_edit.editor_id IS '마지막으로 고친 사람 ID';
COMMENT ON COLUMN rca_report_field_edit.edited_at IS '마지막으로 고친 일시';

COMMENT ON TABLE rca_agent_run IS 'RCA Agent 실행 기록';
COMMENT ON COLUMN rca_agent_run.run_id IS '실행 ID. 로그의 run_id, LangSmith 루트 run id와 같은 값';
COMMENT ON COLUMN rca_agent_run.incident_id IS '발생보고서 ID. 승인 시점엔 rca_report가 아직 없을 수 있어 발생보고서를 참조';
COMMENT ON COLUMN rca_agent_run.run_no IS '실행 회차. RCA 분석 n회. UNIQUE (incident_id, run_no)';
COMMENT ON COLUMN rca_agent_run.status IS '실행 상태. CHECK IN (running, done, failed, cancelled). failed·cancelled면 화면에 RCA 분석하기';
COMMENT ON COLUMN rca_agent_run.started_at IS '시작 일시';
COMMENT ON COLUMN rca_agent_run.finished_at IS '종료 일시. 걸린 초 = finished_at - started_at. 진행 중이면 NULL';
COMMENT ON COLUMN rca_agent_run.steps IS '[{stage, text, at}]. 진행 중에도 덧붙임. 기록을 지워도 분석 결과는 남음';

COMMENT ON COLUMN capa_plan.updated_at IS '최근 갱신 일시. 수정 시 앱에서 갱신';

COMMENT ON TABLE capa_eval_batch IS 'CAPA 배치 연결';
COMMENT ON COLUMN capa_eval_batch.action_type IS '시정조치 / 예방조치. 원인 1개당 각 1건. 조치 ID(CA-R1-01 등)는 유형+원인번호로 생성';
COMMENT ON COLUMN capa_eval_batch.cause_no IS '원인 번호. R1=1, R2=2 … 최대 18';
COMMENT ON COLUMN capa_eval_batch.rca_id IS 'RCA ID';
COMMENT ON COLUMN capa_eval_batch.step_no IS '공정 순서. CAPA 조치의 유효성을 평가하는 후속 배치의 대상 공정 순번이다. step_no와 order_id로 br_step의 같은 공정 기록을 참조한다.';
COMMENT ON COLUMN capa_eval_batch.order_id IS '제조 ID. 후속 배치의 평가 대상 공정 기록이 속한 제조지시서 ID이다. 같은 공정 키로 수율과 공정별 손실 실적을 조회한다.';

COMMENT ON COLUMN br_tableting_log.tbl_cyl_height IS '정제 원통부 높이. mm';

COMMENT ON COLUMN br_tableting_summary.step_no IS '공정 순서. 타정 공정인지는 FK로 못 막음 → 앱에서 확인. 공정당 타정기 1대 전제 (Lek). 2대 이상이면 설비 단위 요약 필요';
COMMENT ON COLUMN br_tableting_summary.order_id IS '제조 ID. Lek batch를 manufacturing_order.batch_no로 찾아 변환해 저장';
COMMENT ON COLUMN br_tableting_summary.setup_duration_min IS '셋업 시간(분). Lek 원본에 없음 → Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.setup_stop_min IS '셋업 중 정지 시간(분). Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.production_stop_min IS '본생산 중 정지 시간(분). 주말·휴일 정지 제외. Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.trial_run_count IS '시운전 횟수(회). fom_change(충전장치 회전속도 변경 횟수)와 다른 값. Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.stop_reason IS '정지 사유. 기록이 없으면 NULL (화면: 기록 없음)';

COMMENT ON TABLE notification IS '알림';
COMMENT ON COLUMN notification.notification_id IS '알림 ID';
COMMENT ON COLUMN notification.notification_type IS '알림 유형. incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈)';
COMMENT ON COLUMN notification.title IS '제목';
COMMENT ON COLUMN notification.summary IS '한 줄 설명';
COMMENT ON COLUMN notification.created_at IS '생성 일시';
COMMENT ON COLUMN notification.read_at IS '읽은 일시. NULL이면 안 읽음 (빨간 점). 알림 센터 판을 열면 채움';
COMMENT ON COLUMN notification.recipient_id IS '수신자 ID. 알림 받는 사람';
COMMENT ON COLUMN notification.order_id IS '제조 ID. 알림 대상 배치. 배치 번호·제품은 제조지시서에서 조회';
COMMENT ON COLUMN notification.dismissed_at IS '목록에서 뺀 일시. NULL이면 알림 센터 목록에 남음 (숫자 배지). 수율 대시보드에서 보기를 누르면 채움';

COMMENT ON TABLE chat_thread IS '물어보기 대화 목록';
COMMENT ON COLUMN chat_thread.thread_id IS '대화 ID. 에이전트 checkpointer의 thread_id와 같은 값 (메시지는 checkpointer에 저장)';
COMMENT ON COLUMN chat_thread.user_id IS '내부 식별자만 (resolve_end_user 결과). 개인정보 금지. 인증 도입 전이라 people FK 없음';
COMMENT ON COLUMN chat_thread.title IS '제목. 첫 질문 등';
COMMENT ON COLUMN chat_thread.created_at IS '생성 일시';
COMMENT ON COLUMN chat_thread.updated_at IS '최근 대화 일시';

COMMIT;
