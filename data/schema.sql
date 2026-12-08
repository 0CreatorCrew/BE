-- CreatorCrew BE 스키마 (PostgreSQL 18 / RDS PostgreSQL)
-- 원본: ERDCloud ERD261123 https://www.erdcloud.com/d/cw6cACeMK35PEp39Z
-- ERD 컬럼 코멘트에만 적힌 UNIQUE / CHECK / 복합 FK도 반영했다.
-- 이 파일이 스키마 정본이다. 변경 시 app/models/와 tests/db/test_schema.py로 일치를 확인한다.
--
-- 로컬: docker compose up -d (빈 볼륨으로 처음 뜰 때 자동 적용)
-- RDS : psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/schema.sql

BEGIN;
SET LOCAL search_path = public;

-- 제품 정보
CREATE TABLE product (
    product_id SERIAL NOT NULL,
    product_name VARCHAR(200) NOT NULL,
    dosage_form VARCHAR(50) NOT NULL,
    description TEXT NOT NULL,
    product_code VARCHAR(20) NOT NULL,
    CONSTRAINT product_pkey PRIMARY KEY (product_id),
    CONSTRAINT product_product_code_key UNIQUE (product_code)
);
COMMENT ON TABLE product IS '제품 정보';
COMMENT ON COLUMN product.product_id IS '제품 ID';
COMMENT ON COLUMN product.product_name IS '제품명';
COMMENT ON COLUMN product.dosage_form IS '제형';
COMMENT ON COLUMN product.description IS '성상';
COMMENT ON COLUMN product.product_code IS '제품 코드. UNIQUE. Lek code (예: 13). 화면 제품 선택(Code 13)에 사용';

-- 원료 정보
CREATE TABLE material (
    material_id SERIAL NOT NULL,
    material_name VARCHAR(200) NOT NULL,
    is_active_ingredient BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT material_pkey PRIMARY KEY (material_id)
);
COMMENT ON TABLE material IS '원료 정보';
COMMENT ON COLUMN material.material_id IS '원료 ID';
COMMENT ON COLUMN material.material_name IS '원료명';
COMMENT ON COLUMN material.is_active_ingredient IS '주성분 여부. 배치 카드의 원료 번호(주성분 로트)를 찾을 때 사용. Lek은 api_batch 원료만 true';

-- 장비
CREATE TABLE equipment (
    equipment_id SERIAL NOT NULL,
    equipment_name VARCHAR(200) NOT NULL,
    CONSTRAINT equipment_pkey PRIMARY KEY (equipment_id)
);
COMMENT ON TABLE equipment IS '장비';
COMMENT ON COLUMN equipment.equipment_id IS '장비 ID';
COMMENT ON COLUMN equipment.equipment_name IS '장비명';

-- 제품 표준서
CREATE TABLE product_standard (
    ps_id SERIAL NOT NULL,
    product_id INTEGER NOT NULL,
    indications TEXT NOT NULL,
    dosage_admin TEXT NOT NULL,
    standard_batch_size NUMERIC NOT NULL,
    batch_size_unit VARCHAR(20) NOT NULL,
    written_date DATE NOT NULL,
    CONSTRAINT product_standard_pkey PRIMARY KEY (ps_id),
    CONSTRAINT product_standard_product_id_fkey FOREIGN KEY (product_id) REFERENCES product (product_id)
);
COMMENT ON TABLE product_standard IS '제품 표준서';
COMMENT ON COLUMN product_standard.ps_id IS '제품표준서 ID';
COMMENT ON COLUMN product_standard.product_id IS '제품 ID';
COMMENT ON COLUMN product_standard.indications IS '효능·효과';
COMMENT ON COLUMN product_standard.dosage_admin IS '용법·용량';
COMMENT ON COLUMN product_standard.standard_batch_size IS '배치 당 제조 수량';
COMMENT ON COLUMN product_standard.batch_size_unit IS '제조 수량의 실단위 (e.g. 만 정)';
COMMENT ON COLUMN product_standard.written_date IS '작성일자';

-- 제품표준서별 원료 투입 기준량
CREATE TABLE ps_formula (
    ps_id INTEGER NOT NULL,
    material_id INTEGER NOT NULL,
    qty_per_unit NUMERIC NOT NULL,
    qty_unit VARCHAR(20) NOT NULL,
    CONSTRAINT ps_formula_pkey PRIMARY KEY (ps_id, material_id),
    CONSTRAINT ps_formula_ps_id_fkey FOREIGN KEY (ps_id) REFERENCES product_standard (ps_id),
    CONSTRAINT ps_formula_material_id_fkey FOREIGN KEY (material_id) REFERENCES material (material_id)
);
COMMENT ON TABLE ps_formula IS '제품표준서별 원료 투입 기준량';
COMMENT ON COLUMN ps_formula.ps_id IS '제품표준서 ID';
COMMENT ON COLUMN ps_formula.material_id IS '원료 ID';
COMMENT ON COLUMN ps_formula.qty_per_unit IS '정당 원료 허가 분량';
COMMENT ON COLUMN ps_formula.qty_unit IS '원료 투입 분량 실단위 (e.g. mg)';

-- 사람
CREATE TABLE people (
    person_id INTEGER NOT NULL,
    role VARCHAR(20),
    person_name VARCHAR(20),
    login_id VARCHAR(100),
    pwd_hash TEXT,
    department VARCHAR(50),
    CONSTRAINT people_login_id_key UNIQUE (login_id),
    CONSTRAINT people_pkey PRIMARY KEY (person_id),
    CONSTRAINT people_role_check CHECK (role IN ('공정 엔지니어', '품질 담당자'))
);
COMMENT ON TABLE people IS '사람';
COMMENT ON COLUMN people.person_id IS '사람 ID';
COMMENT ON COLUMN people.role IS '역할. CHECK IN (공정 엔지니어, 품질 담당자). 보고서 편집·승인 권한에 쓴다. 모르면 NULL';
COMMENT ON COLUMN people.person_name IS '사람 이름';
COMMENT ON COLUMN people.login_id IS '로그인 ID. UNIQUE. 로그인하지 않는 사람이면 NULL';
COMMENT ON COLUMN people.pwd_hash IS '비밀번호 해시 (Argon2id). 평문은 저장하지 않는다. 로그인하지 않는 사람이면 NULL';
COMMENT ON COLUMN people.department IS '부서. 화면 사용자 칸에 표시. 모르면 NULL';

-- 캠페인
CREATE TABLE campaign (
    campaign_id SERIAL NOT NULL,
    campaign_no VARCHAR(50) NOT NULL,
    status VARCHAR(10) DEFAULT '운영 중' NOT NULL,
    CONSTRAINT campaign_pkey PRIMARY KEY (campaign_id),
    CONSTRAINT campaign_campaign_no_key UNIQUE (campaign_no),
    CONSTRAINT campaign_status_check CHECK (status IN ('운영 중', '종료'))
);
COMMENT ON TABLE campaign IS '캠페인';
COMMENT ON COLUMN campaign.campaign_id IS '캠페인 ID';
COMMENT ON COLUMN campaign.campaign_no IS '캠페인 번호. UNIQUE. Lek campaign 번호. 시작·종료일, 배치 수, 순번은 저장 안 함 (소속 배치의 작업 시간으로 계산)';
COMMENT ON COLUMN campaign.status IS '운영 상태. 배치 사이 공백에도 운영 중일 수 있어 작업 시간으로 계산하지 않고 저장한다. 수율 대시보드는 운영 중인 캠페인만 보여 준다. CHECK IN (운영 중, 종료)';

-- 제조지시서
CREATE TABLE manufacturing_order (
    order_id SERIAL NOT NULL,
    ps_id INTEGER NOT NULL,
    instructor_id INTEGER,
    batch_no VARCHAR(50) NOT NULL,
    batch_size NUMERIC NOT NULL,
    batch_size_unit VARCHAR(20) NOT NULL,
    instructed_date DATE,
    campaign_id INTEGER NOT NULL,
    source_type VARCHAR(20),
    engineer_id INTEGER,
    qa_id INTEGER,
    CONSTRAINT manufacturing_order_pkey PRIMARY KEY (order_id),
    CONSTRAINT manufacturing_order_ps_id_fkey FOREIGN KEY (ps_id) REFERENCES product_standard (ps_id),
    CONSTRAINT manufacturing_order_instructor_id_fkey FOREIGN KEY (instructor_id) REFERENCES people (person_id),
    CONSTRAINT manufacturing_order_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES campaign (campaign_id),
    CONSTRAINT manufacturing_order_engineer_id_fkey FOREIGN KEY (engineer_id) REFERENCES people (person_id),
    CONSTRAINT manufacturing_order_qa_id_fkey FOREIGN KEY (qa_id) REFERENCES people (person_id),
    CONSTRAINT manufacturing_order_batch_no_key UNIQUE (batch_no),
    CONSTRAINT manufacturing_order_source_type_check CHECK (source_type IN ('lek', 'synthetic'))
);
COMMENT ON TABLE manufacturing_order IS '제조지시서';
COMMENT ON COLUMN manufacturing_order.order_id IS '제조지시서 ID';
COMMENT ON COLUMN manufacturing_order.ps_id IS '제품표준서 ID';
COMMENT ON COLUMN manufacturing_order.instructor_id IS '제조지시자 ID. Lek 적재분은 NULL (원본에 지시자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN manufacturing_order.batch_no IS '제조 번호. UNIQUE: 제조번호는 중복될 수 없음';
COMMENT ON COLUMN manufacturing_order.batch_size IS '배치 당 제조 수량';
COMMENT ON COLUMN manufacturing_order.batch_size_unit IS '제조 수량의 실단위 (e.g. 만 정)';
COMMENT ON COLUMN manufacturing_order.instructed_date IS '제조지시일자. Lek 적재분은 NULL (원본에 지시일자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN manufacturing_order.campaign_id IS '캠페인 ID. 모든 배치는 캠페인에 속함. 단독 배치는 배치 1개짜리 캠페인 (Lek과 동일). 캠페인은 제품표준서와 무관한 배치 묶음. 같은 캠페인 배치는 연속 생산, 순번은 작업시작 시간으로 계산';
COMMENT ON COLUMN manufacturing_order.source_type IS '데이터 출처. Lek 원본 배치는 lek, 합성 시연 배치는 synthetic으로 기록한다. 출처를 확인할 수 없으면 NULL이다. CHECK IN (lek, synthetic)';
COMMENT ON COLUMN manufacturing_order.engineer_id IS '담당 공정 엔지니어 ID. 수율 일탈 알림을 받고 발생보고서·RCA 보고서를 맡는다. 사건을 만들 때 incident_report.engineer_id로 복사. 정해지지 않았으면 NULL';
COMMENT ON COLUMN manufacturing_order.qa_id IS '담당 품질 담당자 ID. RCA 보고서 검토 요청을 받고 CAPA·완료보고서를 맡는다. 사건을 만들 때 incident_report.qa_id로 복사. 정해지지 않았으면 NULL';

-- 제조 지시서별 원료 기준량
CREATE TABLE mo_material (
    order_id INTEGER NOT NULL,
    material_id INTEGER NOT NULL,
    qty_per_batch NUMERIC NOT NULL,
    qty_unit VARCHAR(20) NOT NULL,
    CONSTRAINT mo_material_pkey PRIMARY KEY (order_id, material_id),
    CONSTRAINT mo_material_order_id_fkey FOREIGN KEY (order_id) REFERENCES manufacturing_order (order_id),
    CONSTRAINT mo_material_material_id_fkey FOREIGN KEY (material_id) REFERENCES material (material_id)
);
COMMENT ON TABLE mo_material IS '제조 지시서별 원료 기준량';
COMMENT ON COLUMN mo_material.order_id IS '제조지시서 ID';
COMMENT ON COLUMN mo_material.material_id IS '원료 ID';
COMMENT ON COLUMN mo_material.qty_per_batch IS '배치당 원료 허가 분량';
COMMENT ON COLUMN mo_material.qty_unit IS '원료 투입 분량 실단위(e.g. mg)';

-- 공정
CREATE TABLE process (
    process_id INTEGER NOT NULL,
    process_name VARCHAR(100) NOT NULL,
    CONSTRAINT process_pkey PRIMARY KEY (process_id)
);
COMMENT ON TABLE process IS '공정';
COMMENT ON COLUMN process.process_id IS '공정 ID';
COMMENT ON COLUMN process.process_name IS '공정명';

-- 공정 운전 인자 항목
CREATE TABLE process_param (
    param_id SERIAL NOT NULL,
    param_code VARCHAR(50) NOT NULL,
    param_name VARCHAR(100) NOT NULL,
    unit VARCHAR(20),
    process_id INTEGER NOT NULL,
    CONSTRAINT process_param_pkey PRIMARY KEY (param_id),
    CONSTRAINT process_param_process_id_fkey FOREIGN KEY (process_id) REFERENCES process (process_id),
    CONSTRAINT process_param_param_code_key UNIQUE (param_code)
);
COMMENT ON TABLE process_param IS '공정 운전 인자 항목';
COMMENT ON COLUMN process_param.param_id IS '운전 인자 ID';
COMMENT ON COLUMN process_param.param_code IS '인자 코드. UNIQUE. 예: mixing_speed. 타정 인자는 br_tableting_log에 있으므로 등록하지 않음';
COMMENT ON COLUMN process_param.param_name IS '인자명';
COMMENT ON COLUMN process_param.unit IS '단위';
COMMENT ON COLUMN process_param.process_id IS '공정 ID';

-- 제조지시서별 공정 기준
CREATE TABLE mo_step (
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    yield_lower_limit NUMERIC(6,3) NOT NULL,
    process_id INTEGER NOT NULL,
    yield_upper_limit NUMERIC(6,3),
    CONSTRAINT mo_step_pkey PRIMARY KEY (step_no, order_id),
    CONSTRAINT mo_step_order_id_fkey FOREIGN KEY (order_id) REFERENCES manufacturing_order (order_id),
    CONSTRAINT mo_step_process_id_fkey FOREIGN KEY (process_id) REFERENCES process (process_id)
);
COMMENT ON TABLE mo_step IS '제조지시서별 공정 기준';
COMMENT ON COLUMN mo_step.step_no IS '공정 순서';
COMMENT ON COLUMN mo_step.order_id IS '제조 ID';
COMMENT ON COLUMN mo_step.yield_lower_limit IS '공정별 수율 하한 기준(%)';
COMMENT ON COLUMN mo_step.process_id IS '공정 ID';
COMMENT ON COLUMN mo_step.yield_upper_limit IS '공정별 수율 상한 기준(%)';

-- 제조기록서
CREATE TABLE batch_record (
    record_id SERIAL NOT NULL,
    recorder_id INTEGER,
    mfg_date DATE,
    order_id INTEGER NOT NULL,
    batch_yield NUMERIC(5,2),
    CONSTRAINT batch_record_pkey PRIMARY KEY (record_id),
    CONSTRAINT batch_record_recorder_id_fkey FOREIGN KEY (recorder_id) REFERENCES people (person_id),
    CONSTRAINT batch_record_order_id_fkey FOREIGN KEY (order_id) REFERENCES manufacturing_order (order_id),
    CONSTRAINT batch_record_order_id_key UNIQUE (order_id)
);
COMMENT ON TABLE batch_record IS '제조기록서';
COMMENT ON COLUMN batch_record.record_id IS '제조기록서 ID';
COMMENT ON COLUMN batch_record.recorder_id IS '제조기록자 ID. Lek 적재분은 NULL (원본에 기록자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN batch_record.mfg_date IS '제조완료일자';
COMMENT ON COLUMN batch_record.order_id IS '제조지시서 ID. UNIQUE: 제조지시서 1건당 제조기록서 1건';
COMMENT ON COLUMN batch_record.batch_yield IS '배치 수율. 목표 수량 기준 전체 배치 수율 % (Lek batch_yield). 논문에 분자·분모 정의 없음. 배치 완료 후 기록';

-- 원료 로트
CREATE TABLE material_lot (
    material_lot_no VARCHAR(50) NOT NULL,
    material_id INTEGER NOT NULL,
    CONSTRAINT material_lot_pkey PRIMARY KEY (material_lot_no, material_id),
    CONSTRAINT material_lot_material_id_fkey FOREIGN KEY (material_id) REFERENCES material (material_id)
);
COMMENT ON TABLE material_lot IS '원료 로트';
COMMENT ON COLUMN material_lot.material_lot_no IS '원료 로트 번호. 시험번호(입고 로트). Lek api_batch, smcc_batch, lactose_batch, starch_batch';
COMMENT ON COLUMN material_lot.material_id IS '원료 ID';

-- 제조기록서 원료 투입량
CREATE TABLE br_material_usage (
    record_id INTEGER NOT NULL,
    material_lot_no VARCHAR(50) NOT NULL,
    material_id INTEGER NOT NULL,
    production_qty NUMERIC,
    qty_unit VARCHAR(20),
    deviation_reason TEXT,
    calculation_basis TEXT,
    CONSTRAINT br_material_usage_pkey PRIMARY KEY (record_id, material_lot_no, material_id),
    CONSTRAINT br_material_usage_record_id_fkey FOREIGN KEY (record_id) REFERENCES batch_record (record_id),
    CONSTRAINT br_material_usage_material_lot_no_fkey FOREIGN KEY (material_lot_no, material_id) REFERENCES material_lot (material_lot_no, material_id)
);
COMMENT ON TABLE br_material_usage IS '제조기록서 원료 투입량';
COMMENT ON COLUMN br_material_usage.record_id IS '제조기록서 ID';
COMMENT ON COLUMN br_material_usage.material_lot_no IS '원료 로트 번호. 투입한 원료의 시험번호(입고 로트). 원료 로트 참조 → 로트별 시험 결과로 연결';
COMMENT ON COLUMN br_material_usage.material_id IS '원료 ID';
COMMENT ON COLUMN br_material_usage.production_qty IS '제조단위당 실사용량. Lek 적재분은 NULL (원본에 투입량 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_material_usage.qty_unit IS '제조단위의 실단위. production_qty가 NULL이면 함께 NULL';
COMMENT ON COLUMN br_material_usage.deviation_reason IS '기준량과 다른경우의 사유';
COMMENT ON COLUMN br_material_usage.calculation_basis IS '산출 근거';

-- 제품표준서별 공정 기준
CREATE TABLE ps_process_step (
    step_no INTEGER NOT NULL,
    ps_id INTEGER NOT NULL,
    theoretical_output NUMERIC NOT NULL,
    output_unit VARCHAR(20) NOT NULL,
    yield_lower_limit NUMERIC(6,3) NOT NULL,
    process_id INTEGER NOT NULL,
    yield_upper_limit NUMERIC(6,3),
    CONSTRAINT ps_process_step_pkey PRIMARY KEY (step_no, ps_id),
    CONSTRAINT ps_process_step_ps_id_fkey FOREIGN KEY (ps_id) REFERENCES product_standard (ps_id),
    CONSTRAINT ps_process_step_process_id_fkey FOREIGN KEY (process_id) REFERENCES process (process_id)
);
COMMENT ON TABLE ps_process_step IS '제품표준서별 공정 기준';
COMMENT ON COLUMN ps_process_step.step_no IS '제품표준서 공정별 ID';
COMMENT ON COLUMN ps_process_step.ps_id IS '제품표준서 ID';
COMMENT ON COLUMN ps_process_step.theoretical_output IS '공정별 이론 생산량';
COMMENT ON COLUMN ps_process_step.output_unit IS '이론 생산량 단위';
COMMENT ON COLUMN ps_process_step.yield_lower_limit IS '공정별 수율 하한 기준(%)';
COMMENT ON COLUMN ps_process_step.process_id IS '공정 ID';
COMMENT ON COLUMN ps_process_step.yield_upper_limit IS '공정별 수율 상한 기준(%)';

-- 제조기록서별 공정 기록
CREATE TABLE br_step (
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    operator_id INTEGER,
    verifier_id INTEGER,
    work_desc TEXT,
    actual_output NUMERIC,
    yield_pct NUMERIC(6,3),
    yield_out_reason TEXT,
    work_start TIMESTAMP,
    work_end TIMESTAMP,
    startup_waste_count INTEGER,
    startup_waste_source TEXT,
    reject_count INTEGER,
    yield_basis_qty NUMERIC,
    yield_basis_unit VARCHAR(20),
    yield_basis_type VARCHAR(30),
    CONSTRAINT br_step_pkey PRIMARY KEY (step_no, order_id),
    CONSTRAINT br_step_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES mo_step (step_no, order_id),
    CONSTRAINT br_step_operator_id_fkey FOREIGN KEY (operator_id) REFERENCES people (person_id),
    CONSTRAINT br_step_verifier_id_fkey FOREIGN KEY (verifier_id) REFERENCES people (person_id)
);
COMMENT ON TABLE br_step IS '제조기록서별 공정 기록';
COMMENT ON COLUMN br_step.step_no IS '공정 순서';
COMMENT ON COLUMN br_step.order_id IS '제조 ID';
COMMENT ON COLUMN br_step.operator_id IS '주요 작업자 ID. Lek 적재분은 NULL (원본에 작업자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.verifier_id IS '확인자 ID. Lek 적재분은 NULL (원본에 확인자 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.work_desc IS '작업 내용. Lek 적재분은 NULL. 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.actual_output IS '작업 결과. Lek 적재분은 NULL (원본에 공정별 생산량 없음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.yield_pct IS '측정된 수율. 타정 공정은 Lek tbl_yield 적재. 그 외 공정의 Lek 적재분은 NULL. 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.yield_out_reason IS '수율관리기준 이탈시 사유';
COMMENT ON COLUMN br_step.work_start IS '작업시작 시간. Lek 적재분은 NULL (원본에 없음, 로그 시각으로 추정해 채우지 않음). 실제 기록은 앱에서 필수 입력';
COMMENT ON COLUMN br_step.work_end IS '작업끝 시간. Lek 적재분은 NULL. 실제 기록은 앱에서 필수 입력. NULL이면 공정 진행 중일 수 있음';
COMMENT ON COLUMN br_step.startup_waste_count IS '셋업 폐기 수량(정). 셋업 중 배제된 정제 수, 정. 타정 공정은 Process.csv startup_waste 적재 (br_tableting_summary에 중복 저장하지 않음)';
COMMENT ON COLUMN br_step.startup_waste_source IS '셋업 폐기 출처. startup_waste_count 값의 출처. 예: Process.csv(타정기 계수), 기록서 수기 기재';
COMMENT ON COLUMN br_step.reject_count IS '선별 불량 수량. 선별·포장 공정의 선별 불량 수량(정). 다른 공정은 NULL';
COMMENT ON COLUMN br_step.yield_basis_qty IS '수율 분모 수량';
COMMENT ON COLUMN br_step.yield_basis_unit IS '수율 계산 단위';
COMMENT ON COLUMN br_step.yield_basis_type IS '수율 분모 유형';

-- 제품표준서별 공정 사용 장비
CREATE TABLE ps_step_equipment (
    step_no INTEGER NOT NULL,
    ps_id INTEGER NOT NULL,
    equipment_id INTEGER NOT NULL,
    CONSTRAINT ps_step_equipment_pkey PRIMARY KEY (step_no, ps_id, equipment_id),
    CONSTRAINT ps_step_equipment_step_no_fkey FOREIGN KEY (step_no, ps_id) REFERENCES ps_process_step (step_no, ps_id),
    CONSTRAINT ps_step_equipment_equipment_id_fkey FOREIGN KEY (equipment_id) REFERENCES equipment (equipment_id)
);
COMMENT ON TABLE ps_step_equipment IS '제품표준서별 공정 사용 장비';
COMMENT ON COLUMN ps_step_equipment.step_no IS '제품표준서 공정별 ID';
COMMENT ON COLUMN ps_step_equipment.ps_id IS '제품표준서 ID';
COMMENT ON COLUMN ps_step_equipment.equipment_id IS '장비 ID';

-- 제조기록서별 공정 사용 장비
CREATE TABLE br_step_equipment (
    equipment_id INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    CONSTRAINT br_step_equipment_pkey PRIMARY KEY (equipment_id, step_no, order_id),
    CONSTRAINT br_step_equipment_equipment_id_fkey FOREIGN KEY (equipment_id) REFERENCES equipment (equipment_id),
    CONSTRAINT br_step_equipment_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id)
);
COMMENT ON TABLE br_step_equipment IS '제조기록서별 공정 사용 장비';
COMMENT ON COLUMN br_step_equipment.equipment_id IS '장비 ID';
COMMENT ON COLUMN br_step_equipment.step_no IS '공정 순서';
COMMENT ON COLUMN br_step_equipment.order_id IS '제조 ID';

-- IPC 항목
CREATE TABLE ipc_item (
    ipc_item_id SERIAL NOT NULL,
    item_name VARCHAR(100) NOT NULL,
    unit VARCHAR(20),
    process_id INTEGER NOT NULL,
    item_code VARCHAR(50) NOT NULL,
    CONSTRAINT ipc_item_pkey PRIMARY KEY (ipc_item_id),
    CONSTRAINT ipc_item_process_id_fkey FOREIGN KEY (process_id) REFERENCES process (process_id),
    CONSTRAINT ipc_item_item_code_key UNIQUE (item_code)
);
COMMENT ON TABLE ipc_item IS 'IPC 항목';
COMMENT ON COLUMN ipc_item.ipc_item_id IS 'IPC 항목 ID';
COMMENT ON COLUMN ipc_item.item_name IS '항목명. 예: 경도, 붕해, 질량편차, 건조감량';
COMMENT ON COLUMN ipc_item.unit IS '단위';
COMMENT ON COLUMN ipc_item.process_id IS '공정 ID';
COMMENT ON COLUMN ipc_item.item_code IS '항목 코드. UNIQUE. Lek 항목은 Lek 컬럼명 (예: tbl_min_hardness). 통계값마다 항목 1개';

-- 제품표준서별 공정 IPC 기준
CREATE TABLE ps_ipc_spec (
    step_no INTEGER NOT NULL,
    ps_id INTEGER NOT NULL,
    ipc_item_id INTEGER NOT NULL,
    lower_limit NUMERIC,
    upper_limit NUMERIC,
    CONSTRAINT ps_ipc_spec_pkey PRIMARY KEY (step_no, ps_id, ipc_item_id),
    CONSTRAINT ps_ipc_spec_step_no_fkey FOREIGN KEY (step_no, ps_id) REFERENCES ps_process_step (step_no, ps_id),
    CONSTRAINT ps_ipc_spec_ipc_item_id_fkey FOREIGN KEY (ipc_item_id) REFERENCES ipc_item (ipc_item_id)
);
COMMENT ON TABLE ps_ipc_spec IS '제품표준서별 공정 IPC 기준';
COMMENT ON COLUMN ps_ipc_spec.step_no IS '공정 순서';
COMMENT ON COLUMN ps_ipc_spec.ps_id IS '제품표준서 ID';
COMMENT ON COLUMN ps_ipc_spec.ipc_item_id IS 'IPC 항목 ID';
COMMENT ON COLUMN ps_ipc_spec.lower_limit IS '하한. ipc_item.unit 기준. 하한 없으면 NULL';
COMMENT ON COLUMN ps_ipc_spec.upper_limit IS '상한. ipc_item.unit 기준. 상한 없으면 NULL';

-- 제조기록서별 IPC 결과
CREATE TABLE br_ipc_result (
    test_seq INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    ipc_item_id INTEGER NOT NULL,
    spec VARCHAR(200),
    measured_value NUMERIC,
    result_text TEXT,
    judgement VARCHAR(10),
    tested_at TIMESTAMP,
    tester_id INTEGER,
    CONSTRAINT br_ipc_result_pkey PRIMARY KEY (test_seq, step_no, order_id, ipc_item_id),
    CONSTRAINT br_ipc_result_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id),
    CONSTRAINT br_ipc_result_ipc_item_id_fkey FOREIGN KEY (ipc_item_id) REFERENCES ipc_item (ipc_item_id),
    CONSTRAINT br_ipc_result_tester_id_fkey FOREIGN KEY (tester_id) REFERENCES people (person_id)
);
COMMENT ON TABLE br_ipc_result IS '제조기록서별 IPC 결과';
COMMENT ON COLUMN br_ipc_result.test_seq IS '측정 차수. Lek 적재분은 1';
COMMENT ON COLUMN br_ipc_result.step_no IS '공정 순서';
COMMENT ON COLUMN br_ipc_result.order_id IS '제조 ID';
COMMENT ON COLUMN br_ipc_result.ipc_item_id IS 'IPC 항목 ID';
COMMENT ON COLUMN br_ipc_result.spec IS '판정 기준. 시험 당시 적용한 기준 (예: 평균 질량 ±5%). Lek 적재분은 NULL (원본에 규격 없음)';
COMMENT ON COLUMN br_ipc_result.measured_value IS '측정값';
COMMENT ON COLUMN br_ipc_result.result_text IS '측정 결과(서술). 입도분포처럼 수치 하나로 못 적는 결과';
COMMENT ON COLUMN br_ipc_result.judgement IS '판정. 적합 / 부적합. Lek 적재분은 NULL (원본에 판정 없음, 일괄 ''적합'' 입력 금지)';
COMMENT ON COLUMN br_ipc_result.tested_at IS '측정 일시. 원본에 없으면 NULL';
COMMENT ON COLUMN br_ipc_result.tester_id IS '시험자 ID. 원본에 없으면 NULL';

-- 제조기록서별 공정 운전 인자
CREATE TABLE br_process_condition (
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
COMMENT ON TABLE br_process_condition IS '제조기록서별 공정 운전 인자';
COMMENT ON COLUMN br_process_condition.value_kind IS '값 구분. CHECK IN (설정, 실측)';
COMMENT ON COLUMN br_process_condition.seq IS '순번. 같은 인자를 여러 번 기록할 때 1부터 증가';
COMMENT ON COLUMN br_process_condition.step_no IS '공정 순서';
COMMENT ON COLUMN br_process_condition.order_id IS '제조 ID';
COMMENT ON COLUMN br_process_condition.param_id IS '운전 인자 ID';
COMMENT ON COLUMN br_process_condition.value IS '값. process_param.unit 기준';
COMMENT ON COLUMN br_process_condition.observed_at IS '관측 일시';

-- 공정별 손실 실적
CREATE TABLE br_step_loss (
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

-- 발생보고서
CREATE TABLE incident_report (
    incident_id SERIAL NOT NULL,
    incident_no VARCHAR(50) NOT NULL,
    incident_type VARCHAR(10) NOT NULL,
    occurred_from TIMESTAMP NOT NULL,
    occurred_to TIMESTAMP,
    discovered_at TIMESTAMP NOT NULL,
    reported_at TIMESTAMP,
    department VARCHAR(50),
    compare_batch_count INTEGER NOT NULL,
    compare_avg_yield NUMERIC(5,2),
    input_mass_kg NUMERIC(10,2),
    recovered_mass_kg NUMERIC(10,2),
    process_boundary TEXT NOT NULL,
    yield_lower_limit NUMERIC(6,3) NOT NULL,
    yield_upper_limit NUMERIC(6,3),
    field_check_result TEXT,
    occurrence_detail TEXT NOT NULL,
    initial_assessment TEXT,
    initial_action TEXT,
    initial_action_from TIMESTAMP,
    initial_action_to TIMESTAMP,
    initial_action_done BOOLEAN DEFAULT false NOT NULL,
    disposition VARCHAR(20),
    disposition_note TEXT,
    reporter_id INTEGER,
    initial_action_person_id INTEGER,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    equipment_id INTEGER,
    yield_calc_basis VARCHAR(10) DEFAULT 'MASS' NOT NULL,
    status VARCHAR(20) DEFAULT '발생보고서 작성 중' NOT NULL,
    approved_at TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    approver_id INTEGER,
    engineer_id INTEGER,
    qa_id INTEGER,
    CONSTRAINT incident_report_pkey PRIMARY KEY (incident_id),
    CONSTRAINT incident_report_reporter_id_fkey FOREIGN KEY (reporter_id) REFERENCES people (person_id),
    CONSTRAINT incident_report_initial_action_person_id_fkey FOREIGN KEY (initial_action_person_id) REFERENCES people (person_id),
    CONSTRAINT incident_report_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id),
    CONSTRAINT incident_report_equipment_id_fkey FOREIGN KEY (equipment_id) REFERENCES equipment (equipment_id),
    CONSTRAINT incident_report_approver_id_fkey FOREIGN KEY (approver_id) REFERENCES people (person_id),
    CONSTRAINT incident_report_engineer_id_fkey FOREIGN KEY (engineer_id) REFERENCES people (person_id),
    CONSTRAINT incident_report_qa_id_fkey FOREIGN KEY (qa_id) REFERENCES people (person_id),
    CONSTRAINT incident_report_incident_no_key UNIQUE (incident_no),
    CONSTRAINT incident_report_incident_type_check CHECK (incident_type IN ('수율 이상', '수율 일탈')),
    CONSTRAINT incident_report_yield_calc_basis_check CHECK (yield_calc_basis IN ('MASS', 'COUNT')),
    CONSTRAINT incident_report_status_check CHECK (status IN ('발생보고서 작성 중', '발생보고서 확인 중', 'RCA 진행 중', 'RCA 보고서 작성 중', 'RCA 보고서 검토 중', 'CAPA 진행 중', 'CAPA 보고서 작성 중', '완료보고서 작성 중', '완료'))
);
CREATE INDEX incident_report_order_id_idx ON incident_report (order_id);
COMMENT ON TABLE incident_report IS '발생보고서';
COMMENT ON COLUMN incident_report.incident_id IS '발생보고서 ID';
COMMENT ON COLUMN incident_report.incident_no IS '문서번호. UNIQUE. 예: INC-2026-1118';
COMMENT ON COLUMN incident_report.incident_type IS '발생 유형. CHECK IN (수율 이상, 수율 일탈). 화면 이름은 API에서 바꿈 (수율 이상 → 이상 추세)';
COMMENT ON COLUMN incident_report.occurred_from IS '발생 시작 일시. 발생 추정 구간 시작';
COMMENT ON COLUMN incident_report.occurred_to IS '발생 종료 일시. 발생 추정 구간 끝. 단일 시점이면 NULL';
COMMENT ON COLUMN incident_report.discovered_at IS '최초 발견 일시';
COMMENT ON COLUMN incident_report.reported_at IS '보고 일시. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.department IS '관할 부서. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.compare_batch_count IS '비교 배치 수. 보고 시점 스냅샷';
COMMENT ON COLUMN incident_report.compare_avg_yield IS '비교 배치 평균 수율(%). 보고 시점 스냅샷. 수율 차이 = 대상 수율 - 이 값 (저장 안 함)';
COMMENT ON COLUMN incident_report.input_mass_kg IS '투입 질량(kg). 대상 수율 = 회수 질량 / 투입 질량 × 100 (저장 안 함). NULL이면 판정 대기';
COMMENT ON COLUMN incident_report.recovered_mass_kg IS '회수 질량(kg)';
COMMENT ON COLUMN incident_report.process_boundary IS '공정 경계. 투입 시점 ~ 최종 회수 시점, 수율 산식';
COMMENT ON COLUMN incident_report.yield_lower_limit IS '허용범위 하한(%). 보고 시점에 적용한 기준 스냅샷. 판정(범위 내/하한 미달/상한 초과)은 계산';
COMMENT ON COLUMN incident_report.yield_upper_limit IS '허용범위 상한(%)';
COMMENT ON COLUMN incident_report.field_check_result IS '현장 점검 결과';
COMMENT ON COLUMN incident_report.occurrence_detail IS '발생 내용 상세';
COMMENT ON COLUMN incident_report.initial_assessment IS '초기 원인 추정, 공정 및 제품 품질 영향. 발생 보고서 4절 제품 품질 영향 평가도 여기에 기록';
COMMENT ON COLUMN incident_report.initial_action IS '초기 조치 내용. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_action_from IS '초기 조치 시작 일시. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_action_to IS '초기 조치 종료 일시';
COMMENT ON COLUMN incident_report.initial_action_done IS '초기 조치 완료 여부';
COMMENT ON COLUMN incident_report.disposition IS '제품 처분 상태. 출하 보류 및 격리 / 폐기 / 재가공 / 기타. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.disposition_note IS '처분 비고. 기타 상세, 최종 처분 결정 계획';
COMMENT ON COLUMN incident_report.reporter_id IS '보고자 ID. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_action_person_id IS '초기 조치 담당자 ID. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.step_no IS '공정 순서. 발생 공정. (제조 ID, 공정 순서)로 제조기록서별 공정 기록 참조. 공정명은 제조지시서별 공정 기준 → 공정에서 조회';
COMMENT ON COLUMN incident_report.order_id IS '제조 ID. 발생 배치. 배치 번호·제품은 제조지시서에서 조회';
COMMENT ON COLUMN incident_report.equipment_id IS '장비 ID. 발생 설비. 설비와 무관한 일탈(원료 등)이면 NULL. 그 공정에서 실제 쓴 설비인지는 앱에서 확인';
COMMENT ON COLUMN incident_report.yield_calc_basis IS '수율 계산 방식. MASS는 회수 질량과 투입 질량으로 계산한다. COUNT는 연결된 공정 기록의 양품 수량과 수율 분모로 해당 공정 전체의 수율을 계산한다. CHECK IN (MASS, COUNT)';
COMMENT ON COLUMN incident_report.status IS '진행 상태. 사건 전체 진행 상태 (발생·RCA·CAPA·완료가 1:1이라 여기서 하나로 관리). CHECK IN (발생보고서 작성 중, 발생보고서 확인 중, RCA 진행 중, RCA 보고서 작성 중, RCA 보고서 검토 중, CAPA 진행 중, CAPA 보고서 작성 중, 완료보고서 작성 중, 완료)';
COMMENT ON COLUMN incident_report.approved_at IS '승인 일시. 발생보고서 승인 일시. NULL이면 승인 전';
COMMENT ON COLUMN incident_report.updated_at IS '최근 갱신 일시. 수정 시 앱에서 갱신';
COMMENT ON COLUMN incident_report.approver_id IS '승인자 ID. 발생보고서 승인자 ID. NULL이면 승인 전';
COMMENT ON COLUMN incident_report.engineer_id IS '담당 공정 엔지니어 ID. 이 배치의 발생보고서 승인·RCA 보고서 편집과 발송을 맡는다. 발생보고서를 만드는 쪽(수율 감지)이 채운다. NULL이면 아무도 승인할 수 없음';
COMMENT ON COLUMN incident_report.qa_id IS '담당 품질 담당자 ID. 이 배치의 RCA 보고서 승인·CAPA·유효성 평가·완료보고서를 맡고 RCA 발송 알림을 받는다. 발생보고서를 만드는 쪽(수율 감지)이 채운다';

-- 발생보고서별 손실 내역
CREATE TABLE incident_loss (
    loss_seq INTEGER NOT NULL,
    incident_id INTEGER NOT NULL,
    loss_type VARCHAR(50) NOT NULL,
    loss_mass_kg NUMERIC(10,2) NOT NULL,
    CONSTRAINT incident_loss_pkey PRIMARY KEY (loss_seq, incident_id),
    CONSTRAINT incident_loss_incident_id_fkey FOREIGN KEY (incident_id) REFERENCES incident_report (incident_id)
);
COMMENT ON TABLE incident_loss IS '발생보고서별 손실 내역';
COMMENT ON COLUMN incident_loss.loss_seq IS '손실 순번';
COMMENT ON COLUMN incident_loss.incident_id IS '발생보고서 ID';
COMMENT ON COLUMN incident_loss.loss_type IS '손실 유형. 예: 치핑 배제 / 기타 불량 / 집진·잔류·샘플링';
COMMENT ON COLUMN incident_loss.loss_mass_kg IS '손실 질량(kg). 물질수지: 투입 = 회수 + Σ손실';

-- 완료보고서
CREATE TABLE completion_report (
    completion_id SERIAL NOT NULL,
    completion_no VARCHAR(50) NOT NULL,
    written_at TIMESTAMP NOT NULL,
    final_disposition VARCHAR(20),
    qa_review_comment TEXT,
    qa_approved_at TIMESTAMP,
    incident_id INTEGER NOT NULL,
    writer_id INTEGER NOT NULL,
    qa_approver_id INTEGER,
    CONSTRAINT completion_report_pkey PRIMARY KEY (completion_id),
    CONSTRAINT completion_report_incident_id_fkey FOREIGN KEY (incident_id) REFERENCES incident_report (incident_id),
    CONSTRAINT completion_report_writer_id_fkey FOREIGN KEY (writer_id) REFERENCES people (person_id),
    CONSTRAINT completion_report_qa_approver_id_fkey FOREIGN KEY (qa_approver_id) REFERENCES people (person_id),
    CONSTRAINT completion_report_completion_no_key UNIQUE (completion_no),
    CONSTRAINT completion_report_incident_id_key UNIQUE (incident_id),
    CONSTRAINT completion_report_final_disposition_check CHECK (final_disposition IN ('출하 승인', '폐기', '재가공'))
);
COMMENT ON TABLE completion_report IS '완료보고서';
COMMENT ON COLUMN completion_report.completion_id IS '완료보고서 ID';
COMMENT ON COLUMN completion_report.completion_no IS '문서번호. UNIQUE';
COMMENT ON COLUMN completion_report.written_at IS '작성 일시';
COMMENT ON COLUMN completion_report.final_disposition IS '최종 처분 상태. CHECK IN (출하 승인, 폐기, 재가공). 초안(작성 전)은 NULL, 작성 완료 전에 앱에서 필수 확인';
COMMENT ON COLUMN completion_report.qa_review_comment IS 'QA 검토 의견. 초안(작성 전)은 NULL, 작성 완료 전에 앱에서 필수 확인';
COMMENT ON COLUMN completion_report.qa_approved_at IS 'QA 종결 승인 일시. NULL이면 종결 전';
COMMENT ON COLUMN completion_report.incident_id IS '발생보고서 ID. UNIQUE: 발생보고서 1건당 완료보고서 1건';
COMMENT ON COLUMN completion_report.writer_id IS '작성자 ID';
COMMENT ON COLUMN completion_report.qa_approver_id IS 'QA 승인자 ID. NULL이면 종결 전';

-- RCA 보고서
CREATE TABLE rca_report (
    rca_id SERIAL NOT NULL,
    rca_no VARCHAR(50) NOT NULL,
    department VARCHAR(50),
    started_at TIMESTAMP NOT NULL,
    ended_at TIMESTAMP,
    investigation_scope TEXT,
    observed_problem TEXT,
    fishbone_image_url TEXT,
    other_hypotheses TEXT,
    evidence_ref TEXT,
    five_why TEXT,
    limitations TEXT,
    incident_id INTEGER NOT NULL,
    investigator_id INTEGER NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT rca_report_pkey PRIMARY KEY (rca_id),
    CONSTRAINT rca_report_incident_id_fkey FOREIGN KEY (incident_id) REFERENCES incident_report (incident_id),
    CONSTRAINT rca_report_investigator_id_fkey FOREIGN KEY (investigator_id) REFERENCES people (person_id),
    CONSTRAINT rca_report_rca_no_key UNIQUE (rca_no),
    CONSTRAINT rca_report_incident_id_key UNIQUE (incident_id)
);
COMMENT ON TABLE rca_report IS 'RCA 보고서';
COMMENT ON COLUMN rca_report.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_report.rca_no IS 'RCA 번호. UNIQUE';
COMMENT ON COLUMN rca_report.department IS '담당부서. Agent 초안은 발생보고서의 관할 부서(incident_report.department). 발생보고서에 없으면 NULL. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.started_at IS '조사 시작 일시';
COMMENT ON COLUMN rca_report.ended_at IS '조사 종료 일시';
COMMENT ON COLUMN rca_report.investigation_scope IS '조사 기간 및 비교 범위. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.observed_problem IS '관찰된 문제. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.fishbone_image_url IS '6M 특성요인도 이미지. 파일 경로 또는 URL';
COMMENT ON COLUMN rca_report.other_hypotheses IS '기타 가설 검토 결과';
COMMENT ON COLUMN rca_report.evidence_ref IS '상세 조사 기록 및 검증 근거. 문서 번호 또는 링크';
COMMENT ON COLUMN rca_report.five_why IS '5Why 분석 경로 요약. 가설별 단계는 rca_five_why';
COMMENT ON COLUMN rca_report.limitations IS '조사 한계 및 추가 확인. 원인 미확정이면 추가 조사 항목도 여기에';
COMMENT ON COLUMN rca_report.incident_id IS '발생보고서 ID. UNIQUE: 발생보고서 1건당 RCA 1건. 제품·배치·공정·설비·수율·물질수지는 발생보고서에서 조회';
COMMENT ON COLUMN rca_report.investigator_id IS '조사 담당자 ID';
COMMENT ON COLUMN rca_report.updated_at IS '최근 갱신 일시. 수정 시 앱에서 갱신';

-- RCA 조사 데이터
CREATE TABLE rca_data_source (
    data_source_id SERIAL NOT NULL,
    rca_id INTEGER NOT NULL,
    source_system VARCHAR(20) NOT NULL,
    data_item VARCHAR(50) NOT NULL,
    data_detail TEXT,
    category_6m VARCHAR(10),
    current_value VARCHAR(50),
    usual_value VARCHAR(50),
    factor_order INTEGER,
    related_causes VARCHAR(50),
    variable_name VARCHAR(100),
    CONSTRAINT rca_data_source_pkey PRIMARY KEY (data_source_id),
    CONSTRAINT rca_data_source_rca_id_fkey FOREIGN KEY (rca_id) REFERENCES rca_report (rca_id),
    CONSTRAINT rca_data_source_rca_id_key UNIQUE (rca_id, source_system, data_item),
    CONSTRAINT rca_data_source_source_system_check CHECK (source_system IN ('MES', 'LIMS', 'QMS', '설비 이력', '기타')),
    CONSTRAINT rca_data_source_category_6m_check CHECK (category_6m IN ('자재', '설비', '방법', '측정', '인력', '환경')),
    CONSTRAINT rca_data_source_factor_order_check CHECK (factor_order BETWEEN 1 AND 6)
);
COMMENT ON TABLE rca_data_source IS 'RCA 조사 데이터';
COMMENT ON COLUMN rca_data_source.data_source_id IS '조사 데이터 ID';
COMMENT ON COLUMN rca_data_source.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_data_source.source_system IS '조사 시스템. CHECK IN (MES, LIMS, QMS, 설비 이력, 기타)';
COMMENT ON COLUMN rca_data_source.data_item IS '조사 항목. 예: 압축력 / UNIQUE(rca_id, source_system, data_item) / 항목명 목록으로 표기 통일';
COMMENT ON COLUMN rca_data_source.data_detail IS '상세 내용. 조회 기간, 근거 문서 번호 (예: MES-002)';
COMMENT ON COLUMN rca_data_source.category_6m IS '6M 범주. 근거 자료 화면의 탭. CHECK IN (자재, 설비, 방법, 측정, 인력, 환경)';
COMMENT ON COLUMN rca_data_source.current_value IS '이번 값. 단위 포함 표시값 (예: 212분, 기록 없음)';
COMMENT ON COLUMN rca_data_source.usual_value IS '평소 값. 비교 배치 기준 표시값 (예: 48분). 없으면 NULL';
COMMENT ON COLUMN rca_data_source.factor_order IS '영향을 준 인자 순서. 1~6이면 RCA 결과의 영향을 준 인자, NULL이면 근거 자료 표에만 나옴. 배치별 값 그래프는 data_item으로 조회해 계산';
COMMENT ON COLUMN rca_data_source.related_causes IS '관련 원인 표시값. 예: R1,R2 / 보류 / ?. 분석할 때마다 다시 씀';
COMMENT ON COLUMN rca_data_source.variable_name IS '분석 변수 이름. 배치 비교 변수 열 이름 (예: setup_duration_min). 배치별 값 그래프를 다시 계산할 때 사용. 기록 항목이면 NULL';

-- RCA 가설
CREATE TABLE rca_hypothesis (
    hypothesis_id SERIAL NOT NULL,
    rca_id INTEGER NOT NULL,
    hypothesis_code VARCHAR(50) NOT NULL,
    hypothesis_text TEXT NOT NULL,
    review_status VARCHAR(20) NOT NULL,
    category_6m VARCHAR(10),
    title VARCHAR(100),
    key_value VARCHAR(50),
    priority SMALLINT,
    score NUMERIC(4,3),
    rationale TEXT,
    CONSTRAINT rca_hypothesis_pkey PRIMARY KEY (hypothesis_id, rca_id),
    CONSTRAINT rca_hypothesis_rca_id_fkey FOREIGN KEY (rca_id) REFERENCES rca_report (rca_id),
    CONSTRAINT rca_hypothesis_rca_id_key UNIQUE (rca_id, hypothesis_code),
    CONSTRAINT rca_hypothesis_review_status_check CHECK (review_status IN ('채택', '보류', '기각', '미확인')),
    CONSTRAINT rca_hypothesis_category_6m_check CHECK (category_6m IN ('자재', '설비', '방법', '측정', '인력', '환경')),
    CONSTRAINT rca_hypothesis_priority_check CHECK (priority >= 1),
    CONSTRAINT rca_hypothesis_score_check CHECK (score BETWEEN 0 AND 1)
);
COMMENT ON TABLE rca_hypothesis IS 'RCA 가설';
COMMENT ON COLUMN rca_hypothesis.hypothesis_id IS '가설 ID';
COMMENT ON COLUMN rca_hypothesis.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_hypothesis.hypothesis_code IS '가설 코드. 한 RCA 내 가설 코드 중복 금지. UNIQUE (rca_id, hypothesis_code).';
COMMENT ON COLUMN rca_hypothesis.hypothesis_text IS '가설 내용. 6M 칸·원인 후보 카드의 설명 줄, 근거 자료 탭의 요약 한 줄';
COMMENT ON COLUMN rca_hypothesis.review_status IS '리뷰 상태. CHECK IN (채택, 보류, 기각, 미확인). 채택은 rca_root_cause가 참조, 미확인은 원인 후보 카드의 ?';
COMMENT ON COLUMN rca_hypothesis.category_6m IS '6M 범주. CHECK IN (자재, 설비, 방법, 측정, 인력, 환경). 원인 후보의 공정 칸: 자재면 원료, 그 외는 발생 공정명';
COMMENT ON COLUMN rca_hypothesis.title IS '짧은 이름. 예: 셋업 장기화, 주성분 로트 205, 원인 미확인';
COMMENT ON COLUMN rca_hypothesis.key_value IS '대표 값. 단위 포함 표시값 (예: 212분, 205 로트, 42,173정)';
COMMENT ON COLUMN rca_hypothesis.priority IS '우선순위. 1이 가장 유력. RCA Agent가 근거 점수와 판정으로 매김';
COMMENT ON COLUMN rca_hypothesis.score IS '근거 점수. 0~1. 근거 강도·이탈 정도·수율과의 연관성·변수 중요도로 계산';
COMMENT ON COLUMN rca_hypothesis.rationale IS '판정 이유. 채택·보류·기각·미확인으로 본 이유와 우선순위 근거';

-- RCA 근본원인
CREATE TABLE rca_root_cause (
    cause_no INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    category_6m VARCHAR(10) NOT NULL,
    cause_desc TEXT NOT NULL,
    adoption_evidence TEXT NOT NULL,
    hypothesis_id INTEGER,
    CONSTRAINT rca_root_cause_pkey PRIMARY KEY (cause_no, rca_id),
    CONSTRAINT rca_root_cause_rca_id_fkey FOREIGN KEY (rca_id) REFERENCES rca_report (rca_id),
    CONSTRAINT rca_root_cause_hypothesis_id_fkey FOREIGN KEY (hypothesis_id, rca_id) REFERENCES rca_hypothesis (hypothesis_id, rca_id),
    CONSTRAINT rca_root_cause_cause_no_check CHECK (cause_no BETWEEN 1 AND 18)
);
COMMENT ON TABLE rca_root_cause IS 'RCA 근본원인';
COMMENT ON COLUMN rca_root_cause.cause_no IS '원인 번호. R1=1, R2=2 … CHECK BETWEEN 1 AND 18';
COMMENT ON COLUMN rca_root_cause.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_root_cause.category_6m IS '6M 범주. 자재 / 설비 / 방법 / 측정 / 인력 / 환경';
COMMENT ON COLUMN rca_root_cause.cause_desc IS '근본원인. 인과관계가 드러나는 문장';
COMMENT ON COLUMN rca_root_cause.adoption_evidence IS '채택 이유 및 검증 근거';
COMMENT ON COLUMN rca_root_cause.hypothesis_id IS '검토 가설 ID. 같은 RCA의 검토 가설 참조 (NULL 허용). FOREIGN KEY (rca_id, hypothesis_id) REFERENCES rca_hypothesis (rca_id, hypothesis_id). ERDCloud는 rca_id를 두 관계가 공유하는 복합 FK를 표현 못 함 → DDL에 직접 추가';

-- RCA 가설별 5 Why
CREATE TABLE rca_five_why (
    hypothesis_id INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    why_seq INTEGER NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    confirmation VARCHAR(4) NOT NULL,
    evidence JSONB DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT rca_five_why_pkey PRIMARY KEY (hypothesis_id, rca_id, why_seq),
    CONSTRAINT rca_five_why_hypothesis_id_fkey FOREIGN KEY (hypothesis_id, rca_id) REFERENCES rca_hypothesis (hypothesis_id, rca_id),
    CONSTRAINT rca_five_why_why_seq_check CHECK (why_seq BETWEEN 1 AND 5),
    CONSTRAINT rca_five_why_confirmation_check CHECK (confirmation IN ('확인', '추정'))
);
COMMENT ON TABLE rca_five_why IS 'RCA 가설별 5 Why';
COMMENT ON COLUMN rca_five_why.hypothesis_id IS '가설 ID. 원인 번호(R1, R2)는 rca_root_cause.hypothesis_id로 찾음';
COMMENT ON COLUMN rca_five_why.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_five_why.why_seq IS 'Why 순서. 1~5';
COMMENT ON COLUMN rca_five_why.question IS '질문. 예: 왜 셋업이 길어졌나';
COMMENT ON COLUMN rca_five_why.answer IS '답. 예: 203분 정지';
COMMENT ON COLUMN rca_five_why.confirmation IS '확인 여부. CHECK IN (확인, 추정). 기록으로 확인했으면 확인';
COMMENT ON COLUMN rca_five_why.evidence IS '근거 목록. [{"kind": "stat", "tool": "compare_to_usual", "summary": "셋업 시간 212분, 평소 48분", "variables": [...], "batches": [...], "ref": {...}}]. 확인이면 데이터·문서 근거가 1개 이상';

-- RCA 보고서 칸별 수정 기록
CREATE TABLE rca_report_field_edit (
    rca_id INTEGER NOT NULL,
    field_key VARCHAR(100) NOT NULL,
    editor_id INTEGER NOT NULL,
    edited_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT rca_report_field_edit_pkey PRIMARY KEY (rca_id, field_key),
    CONSTRAINT rca_report_field_edit_rca_id_fkey FOREIGN KEY (rca_id) REFERENCES rca_report (rca_id),
    CONSTRAINT rca_report_field_edit_editor_id_fkey FOREIGN KEY (editor_id) REFERENCES people (person_id)
);
COMMENT ON TABLE rca_report_field_edit IS 'RCA 보고서 칸별 수정 기록';
COMMENT ON COLUMN rca_report_field_edit.rca_id IS 'RCA ID';
COMMENT ON COLUMN rca_report_field_edit.field_key IS '칸 키. 예: observed_problem, root_cause:2:cause_desc. 행이 없으면 Agent 초안, 기록에서 온 칸(잠김)은 앱에서 정함';
COMMENT ON COLUMN rca_report_field_edit.editor_id IS '마지막으로 고친 사람 ID';
COMMENT ON COLUMN rca_report_field_edit.edited_at IS '마지막으로 고친 일시';

-- RCA Agent 실행 기록
CREATE TABLE rca_agent_run (
    run_id UUID NOT NULL,
    incident_id INTEGER NOT NULL,
    run_no INTEGER NOT NULL,
    status VARCHAR(10) NOT NULL,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    steps JSONB DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT rca_agent_run_pkey PRIMARY KEY (run_id),
    CONSTRAINT rca_agent_run_incident_id_fkey FOREIGN KEY (incident_id) REFERENCES incident_report (incident_id),
    CONSTRAINT rca_agent_run_incident_id_key UNIQUE (incident_id, run_no),
    CONSTRAINT rca_agent_run_status_check CHECK (status IN ('running', 'done', 'failed', 'cancelled'))
);
COMMENT ON TABLE rca_agent_run IS 'RCA Agent 실행 기록';
COMMENT ON COLUMN rca_agent_run.run_id IS '실행 ID. 로그의 run_id, LangSmith 루트 run id와 같은 값';
COMMENT ON COLUMN rca_agent_run.incident_id IS '발생보고서 ID. 승인 시점엔 rca_report가 아직 없을 수 있어 발생보고서를 참조';
COMMENT ON COLUMN rca_agent_run.run_no IS '실행 회차. RCA 분석 n회. UNIQUE (incident_id, run_no)';
COMMENT ON COLUMN rca_agent_run.status IS '실행 상태. CHECK IN (running, done, failed, cancelled). failed·cancelled면 화면에 RCA 분석하기';
COMMENT ON COLUMN rca_agent_run.started_at IS '시작 일시';
COMMENT ON COLUMN rca_agent_run.finished_at IS '종료 일시. 걸린 초 = finished_at - started_at. 진행 중이면 NULL';
COMMENT ON COLUMN rca_agent_run.steps IS '한 일 목록. [{"stage": 1, "text": "자료 모으기, ...", "at": "..."}]. 진행 중에도 덧붙임. 기록을 지워도 분석 결과는 남음';

-- CAPA 계획
CREATE TABLE capa_plan (
    capa_id SERIAL NOT NULL,
    capa_no VARCHAR(50) NOT NULL,
    plan_version VARCHAR(10) NOT NULL,
    written_date DATE NOT NULL,
    approved_date DATE,
    rca_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    approver_id INTEGER,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT capa_plan_pkey PRIMARY KEY (capa_id),
    CONSTRAINT capa_plan_rca_id_fkey FOREIGN KEY (rca_id) REFERENCES rca_report (rca_id),
    CONSTRAINT capa_plan_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES people (person_id),
    CONSTRAINT capa_plan_approver_id_fkey FOREIGN KEY (approver_id) REFERENCES people (person_id),
    CONSTRAINT capa_plan_capa_no_key UNIQUE (capa_no),
    CONSTRAINT capa_plan_rca_id_key UNIQUE (rca_id)
);
COMMENT ON TABLE capa_plan IS 'CAPA 계획';
COMMENT ON COLUMN capa_plan.capa_id IS 'CAPA ID';
COMMENT ON COLUMN capa_plan.capa_no IS 'CAPA 번호. UNIQUE';
COMMENT ON COLUMN capa_plan.plan_version IS '계획 버전. 예: v1.0';
COMMENT ON COLUMN capa_plan.written_date IS '작성일';
COMMENT ON COLUMN capa_plan.approved_date IS '계획 승인일. NULL이면 승인 전';
COMMENT ON COLUMN capa_plan.rca_id IS 'RCA ID. UNIQUE: RCA 1건당 CAPA 1건. 발생보고서 번호는 RCA를 거쳐 조회. CAPA 조치와는 rca_id로 조인';
COMMENT ON COLUMN capa_plan.owner_id IS 'CAPA 책임자 ID';
COMMENT ON COLUMN capa_plan.approver_id IS '계획 승인자 ID. NULL이면 승인 전';
COMMENT ON COLUMN capa_plan.updated_at IS '최근 갱신 일시. 수정 시 앱에서 갱신';

-- CAPA 조치
CREATE TABLE capa_action (
    action_type VARCHAR(10) NOT NULL,
    cause_no INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    risk_desc TEXT NOT NULL,
    action_desc TEXT NOT NULL,
    scope TEXT NOT NULL,
    department VARCHAR(50) NOT NULL,
    due_date DATE NOT NULL,
    eval_metric TEXT NOT NULL,
    eval_scope TEXT NOT NULL,
    eval_period TEXT NOT NULL,
    acceptance_criteria TEXT NOT NULL,
    criteria_basis VARCHAR(10),
    status VARCHAR(10) DEFAULT '미착수' NOT NULL,
    status_updated_date DATE,
    actual_done_date DATE,
    execution_evidence TEXT,
    remark TEXT,
    evaluated_at TIMESTAMP,
    eval_result TEXT,
    effectiveness VARCHAR(10),
    judgment_basis TEXT,
    assignee_id INTEGER NOT NULL,
    CONSTRAINT capa_action_pkey PRIMARY KEY (action_type, cause_no, rca_id),
    CONSTRAINT capa_action_cause_no_fkey FOREIGN KEY (cause_no, rca_id) REFERENCES rca_root_cause (cause_no, rca_id),
    CONSTRAINT capa_action_assignee_id_fkey FOREIGN KEY (assignee_id) REFERENCES people (person_id),
    CONSTRAINT capa_action_criteria_basis_check CHECK (criteria_basis IN ('수율', '공정 변수', '기록·절차')),
    CONSTRAINT capa_action_action_type_check CHECK (action_type IN ('시정조치', '예방조치')),
    CONSTRAINT capa_action_status_check CHECK (status IN ('미착수', '진행 중', '완료', '보류')),
    CONSTRAINT capa_action_effectiveness_check CHECK (effectiveness IN ('유효', '미흡', '판단 보류'))
);
COMMENT ON TABLE capa_action IS 'CAPA 조치';
COMMENT ON COLUMN capa_action.action_type IS '조치 유형. CHECK IN (시정조치, 예방조치). 원인 1개당 각 1건. 조치 ID(CA-R1-01 등)는 유형+원인번호로 생성';
COMMENT ON COLUMN capa_action.cause_no IS '원인 번호. R1=1, R2=2 … 최대 18';
COMMENT ON COLUMN capa_action.rca_id IS 'RCA ID';
COMMENT ON COLUMN capa_action.risk_desc IS '연계 원인 / 위험. 시정조치는 원인 요약, 예방조치는 잠재 위험';
COMMENT ON COLUMN capa_action.action_desc IS '조치 내용';
COMMENT ON COLUMN capa_action.scope IS '적용 범위. 유사 대상 포함 여부와 제외 근거';
COMMENT ON COLUMN capa_action.department IS '책임부서';
COMMENT ON COLUMN capa_action.due_date IS '완료기한';
COMMENT ON COLUMN capa_action.eval_metric IS '평가 지표 / 방법. 유효성 평가 계획: 조치 실행 전에 확정';
COMMENT ON COLUMN capa_action.eval_scope IS '관찰 범위 / 데이터';
COMMENT ON COLUMN capa_action.eval_period IS '관찰기간 / 주기';
COMMENT ON COLUMN capa_action.acceptance_criteria IS '사전 합격기준';
COMMENT ON COLUMN capa_action.criteria_basis IS '합격기준의 성격. 수율 / 공정 변수 / 기록·절차. 수율이면 유효성 판정 = 조치 후 배치 수율 판정, 그 밖에는 판단 보류(재발 시 미흡). NULL(이전 데이터)은 수율로 본다';
COMMENT ON COLUMN capa_action.status IS '진행 상태. CHECK IN (미착수, 진행 중, 완료, 보류)';
COMMENT ON COLUMN capa_action.status_updated_date IS '상태 갱신일';
COMMENT ON COLUMN capa_action.actual_done_date IS '실제 완료일';
COMMENT ON COLUMN capa_action.execution_evidence IS '실행 증빙 참조';
COMMENT ON COLUMN capa_action.remark IS '비고. 미완료 사항, 유효성 평가 진행 가능 여부';
COMMENT ON COLUMN capa_action.evaluated_at IS '평가 일시';
COMMENT ON COLUMN capa_action.eval_result IS '평가 결과 / 증빙';
COMMENT ON COLUMN capa_action.effectiveness IS '유효성 판정. CHECK IN (유효, 미흡, 판단 보류). 합격기준 성격(criteria_basis)에 따라 서버가 정한다';
COMMENT ON COLUMN capa_action.judgment_basis IS '판정 근거';
COMMENT ON COLUMN capa_action.assignee_id IS '담당자 ID';

-- CAPA 배치 연결
CREATE TABLE capa_eval_batch (
    action_type VARCHAR(10) NOT NULL,
    cause_no INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    CONSTRAINT capa_eval_batch_pkey PRIMARY KEY (action_type, cause_no, rca_id, step_no, order_id),
    CONSTRAINT capa_eval_batch_action_type_fkey FOREIGN KEY (action_type, cause_no, rca_id) REFERENCES capa_action (action_type, cause_no, rca_id),
    CONSTRAINT capa_eval_batch_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id)
);
COMMENT ON TABLE capa_eval_batch IS 'CAPA 배치 연결';
COMMENT ON COLUMN capa_eval_batch.action_type IS '조치 유형. 시정조치 / 예방조치';
COMMENT ON COLUMN capa_eval_batch.cause_no IS '원인 번호. R1=1, R2=2 … 최대 18';
COMMENT ON COLUMN capa_eval_batch.rca_id IS 'RCA ID';
COMMENT ON COLUMN capa_eval_batch.step_no IS '공정 순서. CAPA 조치의 유효성을 평가하는 후속 배치의 대상 공정 순번이다. step_no와 order_id로 br_step의 같은 공정 기록을 참조한다.';
COMMENT ON COLUMN capa_eval_batch.order_id IS '제조 ID. 후속 배치의 평가 대상 공정 기록이 속한 제조지시서 ID이다. 같은 공정 키로 수율과 공정별 손실 실적을 조회한다.';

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
    criteria_basis VARCHAR(10),
    eval_result TEXT,
    effectiveness VARCHAR(10),
    judgment_basis TEXT,
    eval_batches JSONB,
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
    CONSTRAINT capa_action_revision_stage_check CHECK (stage IN ('초안', '평가 계획', '유효성 평가')),
    CONSTRAINT capa_action_revision_effectiveness_check CHECK (effectiveness IN ('유효', '미흡', '판단 보류')),
    CONSTRAINT capa_action_revision_criteria_basis_check CHECK (criteria_basis IN ('수율', '공정 변수', '기록·절차')),
    CONSTRAINT capa_action_revision_status_check CHECK (status IN ('검토 대기', '승인', '반려')),
    CONSTRAINT capa_action_revision_seq_check CHECK (seq >= 1),
    CONSTRAINT capa_action_revision_revision_check CHECK (revision >= 1),
    CONSTRAINT capa_action_revision_reason_check CHECK (status <> '반려' OR (reason IS NOT NULL AND btrim(reason) <> ''))
);
COMMENT ON TABLE capa_action_revision IS 'CAPA 조치 검토 이력';
COMMENT ON COLUMN capa_action_revision.action_type IS '조치 유형. 시정조치 / 예방조치';
COMMENT ON COLUMN capa_action_revision.cause_no IS '원인 번호. R1=1, R2=2 … 최대 18';
COMMENT ON COLUMN capa_action_revision.rca_id IS 'RCA ID';
COMMENT ON COLUMN capa_action_revision.stage IS '검토 단계. 초안(조치 내용) / 평가 계획(사전 합격기준) / 유효성 평가(모든 조치 수행 완료 뒤, 조치 후 배치로 판정). 단계마다 승인을 따로 받는다';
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
COMMENT ON COLUMN capa_action_revision.criteria_basis IS '합격기준의 성격. 수율 / 공정 변수 / 기록·절차. 평가 계획 단계의 검토 대기 행. 확정 시 capa_action.criteria_basis';
COMMENT ON COLUMN capa_action_revision.eval_result IS '평가 결과 / 증빙. 유효성 평가 단계의 검토 대기 행. 승인 시 capa_action.eval_result';
COMMENT ON COLUMN capa_action_revision.effectiveness IS '유효성 판정. 유효 / 미흡 / 판단 보류. 서버가 조치 후 배치 수율과 합격기준 성격으로 정한 값 (Agent가 정하지 않는다). 승인 시 capa_action.effectiveness';
COMMENT ON COLUMN capa_action_revision.judgment_basis IS '판정 근거. 유효성 평가 단계의 검토 대기 행. 승인 시 capa_action.judgment_basis';
COMMENT ON COLUMN capa_action_revision.eval_batches IS '평가에 쓴 조치 후 배치. [{"order_id", "step_no", "batch_no", "yield_pct", "yield_lower_limit", "meets_limit", "chipped_pct"}]. 승인 시 capa_eval_batch';
COMMENT ON COLUMN capa_action_revision.rationale IS '제안 이유. RCA와 검색 근거가 이 내용을 뒷받침하는 이유';
COMMENT ON COLUMN capa_action_revision.evidence IS '근거 목록. [{"kind": "document", "label": "...", "ref": "chunk_id", "location": "PDF 111쪽"}]. 성공한 검색 호출에서 서버가 붙인 근거만';
COMMENT ON COLUMN capa_action_revision.run_id IS '이 행을 만든 CAPA Agent 실행 ID. 사람이 결정한 승인·반려 행은 NULL';
COMMENT ON COLUMN capa_action_revision.reviewer_id IS '승인·반려한 사람 ID. Agent가 만든 검토 대기 행은 NULL';
COMMENT ON COLUMN capa_action_revision.recorded_at IS '기록 일시';

-- CAPA 유효성 평가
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

-- 제조기록서별 타정기 운전 기록
CREATE TABLE br_tableting_log (
    sample_seq INTEGER NOT NULL,
    equipment_id INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    tbl_speed NUMERIC(12,4),
    fom NUMERIC(12,4),
    main_comp NUMERIC(12,4),
    pre_comp NUMERIC(12,4),
    tbl_fill NUMERIC(12,4),
    main_cyl_height NUMERIC(12,4),
    pre_cyl_height NUMERIC(12,4),
    tbl_cyl_height NUMERIC(12,4),
    stiffness NUMERIC(12,4),
    ejection NUMERIC(12,4),
    produced INTEGER,
    waste INTEGER,
    srel NUMERIC(12,4),
    observed_at_precision VARCHAR(6),
    observed_at TIMESTAMP NOT NULL,
    CONSTRAINT br_tableting_log_pkey PRIMARY KEY (order_id, step_no, equipment_id, sample_seq),
    CONSTRAINT br_tableting_log_equipment_id_fkey FOREIGN KEY (equipment_id, step_no, order_id) REFERENCES br_step_equipment (equipment_id, step_no, order_id),
    CONSTRAINT br_tableting_log_observed_at_precision_check CHECK (observed_at_precision IN ('minute', 'second'))
);
COMMENT ON TABLE br_tableting_log IS '제조기록서별 타정기 운전 기록';
COMMENT ON COLUMN br_tableting_log.sample_seq IS '관측 순번. 배치·공정·설비별 원본 CSV 순서에 따라 1부터 부여. PostgreSQL PK 순서는 (order_id, step_no, equipment_id, sample_seq).';
COMMENT ON COLUMN br_tableting_log.equipment_id IS '장비 ID. 타정기. (제조 ID, 공정 순서, 장비 ID)로 제조기록서별 공정 사용 장비 참조 → 그 공정에 실제 쓴 설비만 허용';
COMMENT ON COLUMN br_tableting_log.step_no IS '공정 순서. 타정 공정인지는 FK로 못 막음 → 앱에서 확인';
COMMENT ON COLUMN br_tableting_log.order_id IS '제조 ID. Lek batch를 manufacturing_order.batch_no로 찾아 변환해 저장';
COMMENT ON COLUMN br_tableting_log.tbl_speed IS '타정 속도. 정/h (Lek tbl_speed)';
COMMENT ON COLUMN br_tableting_log.fom IS '충전 장치 회전 속도. rpm (Lek fom)';
COMMENT ON COLUMN br_tableting_log.main_comp IS '본압축력. kN (Lek main_comp)';
COMMENT ON COLUMN br_tableting_log.pre_comp IS '예압축력. kN (Lek pre_comp)';
COMMENT ON COLUMN br_tableting_log.tbl_fill IS '충전 깊이. mm (Lek tbl_fill)';
COMMENT ON COLUMN br_tableting_log.main_cyl_height IS '본압축 위치 원통부 높이. mm (Lek cyl_main)';
COMMENT ON COLUMN br_tableting_log.pre_cyl_height IS '예압축 위치 원통부 높이. mm (Lek cyl_pre)';
COMMENT ON COLUMN br_tableting_log.tbl_cyl_height IS '정제 원통부 높이. mm';
COMMENT ON COLUMN br_tableting_log.stiffness IS '하부 펀치 강성. N (Lek stiffness)';
COMMENT ON COLUMN br_tableting_log.ejection IS '정제 배출력. N (Lek ejection)';
COMMENT ON COLUMN br_tableting_log.produced IS '양품 수. 정. 누적값. 구간 수량 = 직전 행과의 차이';
COMMENT ON COLUMN br_tableting_log.waste IS '배제 수. 정. 누적값. 불량 유형 구분 없음 → 발생보고서별 손실 내역(질량)과 대조용';
COMMENT ON COLUMN br_tableting_log.srel IS '주압축력 상대 표준편차(%)';
COMMENT ON COLUMN br_tableting_log.observed_at_precision IS '원본 관측 시각 정밀도. 허용값은 minute 또는 second. 원본 시각의 기록 정밀도.';
COMMENT ON COLUMN br_tableting_log.observed_at IS '관측 시각. Lek timestamp. 10초 간격. 주말 정지(0 값) 구간도 그대로 저장, 분석 시 tbl_speed > 0으로 거름';

-- 완제품 시험 항목
CREATE TABLE fp_test_item (
    fp_item_id SERIAL NOT NULL,
    item_code VARCHAR(50) NOT NULL,
    item_name VARCHAR(50) NOT NULL,
    unit VARCHAR(20),
    CONSTRAINT fp_test_item_pkey PRIMARY KEY (fp_item_id),
    CONSTRAINT fp_test_item_item_code_key UNIQUE (item_code)
);
COMMENT ON TABLE fp_test_item IS '완제품 시험 항목';
COMMENT ON COLUMN fp_test_item.fp_item_id IS '완제품 시험 항목 ID';
COMMENT ON COLUMN fp_test_item.item_code IS '항목 코드. UNIQUE. Lek 컬럼명: dissolution_av, dissolution_min, residual_solvent, impurities_total, impurity_o, impurity_l';
COMMENT ON COLUMN fp_test_item.item_name IS '항목명. 예: 30분 용출률 평균, 총불순물';
COMMENT ON COLUMN fp_test_item.unit IS '단위. Lek 6개 항목은 모두 %';

-- 제조기록서별 완제품 시험 결과
CREATE TABLE br_fp_result (
    test_seq INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    fp_item_id INTEGER NOT NULL,
    spec VARCHAR(200),
    measured_value NUMERIC(12,4) NOT NULL,
    judgement VARCHAR(10),
    tested_at TIMESTAMP,
    tester_id INTEGER,
    CONSTRAINT br_fp_result_pkey PRIMARY KEY (test_seq, order_id, fp_item_id),
    CONSTRAINT br_fp_result_order_id_fkey FOREIGN KEY (order_id) REFERENCES manufacturing_order (order_id),
    CONSTRAINT br_fp_result_fp_item_id_fkey FOREIGN KEY (fp_item_id) REFERENCES fp_test_item (fp_item_id),
    CONSTRAINT br_fp_result_tester_id_fkey FOREIGN KEY (tester_id) REFERENCES people (person_id)
);
COMMENT ON TABLE br_fp_result IS '제조기록서별 완제품 시험 결과';
COMMENT ON COLUMN br_fp_result.test_seq IS '시험 회차. 1 = 최초 시험, 2 이상 = 재시험. OOS 원래 결과도 지우지 않음';
COMMENT ON COLUMN br_fp_result.order_id IS '제조지시서 ID. 배치. Lek batch를 manufacturing_order.batch_no로 찾아 변환. 발생보고서는 incident_report.order_id로 조회';
COMMENT ON COLUMN br_fp_result.fp_item_id IS '완제품 시험 항목 ID';
COMMENT ON COLUMN br_fp_result.spec IS '규격. 시험 당시 적용한 규격 (예: ≥ 80%). Lek 적재분은 NULL (원본에 규격 없음)';
COMMENT ON COLUMN br_fp_result.measured_value IS '측정값';
COMMENT ON COLUMN br_fp_result.judgement IS '판정. 적합 / 부적합. Lek 적재분은 NULL (원본에 판정 없음, 일괄 ''적합'' 입력 금지)';
COMMENT ON COLUMN br_fp_result.tested_at IS '시험 일시. 원본에 없으면 NULL';
COMMENT ON COLUMN br_fp_result.tester_id IS '시험자 ID. 원본에 없으면 NULL';

-- 원료 시험 항목
CREATE TABLE material_test_item (
    mt_item_id SERIAL NOT NULL,
    item_code VARCHAR(50) NOT NULL,
    item_name VARCHAR(50) NOT NULL,
    unit VARCHAR(20),
    CONSTRAINT material_test_item_pkey PRIMARY KEY (mt_item_id),
    CONSTRAINT material_test_item_item_code_key UNIQUE (item_code)
);
COMMENT ON TABLE material_test_item IS '원료 시험 항목';
COMMENT ON COLUMN material_test_item.mt_item_id IS '원료 시험 항목 ID';
COMMENT ON COLUMN material_test_item.item_code IS '항목 코드. UNIQUE. 원료 공통 코드 = Lek 컬럼명에서 원료 접두어를 뗀 값 (예: api_water, lactose_water → water)';
COMMENT ON COLUMN material_test_item.item_name IS '항목명. 예: 수분, 입자경 D50, 체 잔류 0.045 mm';
COMMENT ON COLUMN material_test_item.unit IS '단위. %, µm, g/ml';

-- 원료 로트별 시험 결과
CREATE TABLE material_lot_test_result (
    test_seq INTEGER NOT NULL,
    mt_item_id INTEGER NOT NULL,
    material_lot_no VARCHAR(50) NOT NULL,
    material_id INTEGER NOT NULL,
    spec VARCHAR(200),
    measured_value NUMERIC(12,4) NOT NULL,
    judgement VARCHAR(10),
    tested_at TIMESTAMP,
    tester_id INTEGER,
    CONSTRAINT material_lot_test_result_pkey PRIMARY KEY (test_seq, mt_item_id, material_lot_no, material_id),
    CONSTRAINT material_lot_test_result_mt_item_id_fkey FOREIGN KEY (mt_item_id) REFERENCES material_test_item (mt_item_id),
    CONSTRAINT material_lot_test_result_material_lot_no_fkey FOREIGN KEY (material_lot_no, material_id) REFERENCES material_lot (material_lot_no, material_id),
    CONSTRAINT material_lot_test_result_tester_id_fkey FOREIGN KEY (tester_id) REFERENCES people (person_id)
);
COMMENT ON TABLE material_lot_test_result IS '원료 로트별 시험 결과';
COMMENT ON COLUMN material_lot_test_result.test_seq IS '시험 회차. 1 = 최초 시험, 2 이상 = 재시험. OOS 원래 결과도 지우지 않음';
COMMENT ON COLUMN material_lot_test_result.mt_item_id IS '원료 시험 항목 ID';
COMMENT ON COLUMN material_lot_test_result.material_lot_no IS '원료 로트 번호. 같은 로트가 Lek 여러 배치 행에 나오면 한 번만 적재';
COMMENT ON COLUMN material_lot_test_result.material_id IS '원료 ID';
COMMENT ON COLUMN material_lot_test_result.spec IS '규격. 시험 당시 적용한 규격 (예: ≤ 0.5%). Lek 적재분은 NULL (원본에 규격 없음)';
COMMENT ON COLUMN material_lot_test_result.measured_value IS '측정값';
COMMENT ON COLUMN material_lot_test_result.judgement IS '판정. 적합 / 부적합. Lek 적재분은 NULL (원본에 판정 없음, 일괄 ''적합'' 입력 금지)';
COMMENT ON COLUMN material_lot_test_result.tested_at IS '시험 일시. 원본에 없으면 NULL';
COMMENT ON COLUMN material_lot_test_result.tester_id IS '시험자 ID. 원본에 없으면 NULL';

-- 제조기록서별 타정 기록 요약
CREATE TABLE br_tableting_summary (
    step_no INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    tbl_speed_mean NUMERIC,
    tbl_speed_change_normalized NUMERIC,
    tbl_speed_0_duration_normalized NUMERIC,
    total_waste_normalized NUMERIC,
    weekend_run BOOLEAN,
    fom_mean NUMERIC,
    fom_change INTEGER,
    srel_startup_mean NUMERIC,
    srel_production_mean NUMERIC,
    srel_production_max NUMERIC,
    main_comp_force_mean NUMERIC,
    main_comp_force_sd NUMERIC,
    main_comp_force_median NUMERIC,
    pre_comp_force_mean NUMERIC,
    tbl_fill_mean NUMERIC,
    tbl_fill_sd NUMERIC,
    cyl_height_mean NUMERIC,
    stiffness_mean NUMERIC,
    stiffness_max NUMERIC,
    stiffness_min NUMERIC,
    ejection_mean NUMERIC,
    ejection_max NUMERIC,
    ejection_min NUMERIC,
    startup_tbl_fill_range NUMERIC,
    startup_main_comp_force_mean NUMERIC,
    startup_tbl_fill_mean NUMERIC,
    setup_duration_min NUMERIC,
    setup_stop_min NUMERIC,
    production_stop_min NUMERIC,
    trial_run_count INTEGER,
    stop_reason TEXT,
    CONSTRAINT br_tableting_summary_pkey PRIMARY KEY (step_no, order_id),
    CONSTRAINT br_tableting_summary_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES br_step (step_no, order_id)
);
COMMENT ON TABLE br_tableting_summary IS '제조기록서별 타정 기록 요약';
COMMENT ON COLUMN br_tableting_summary.step_no IS '공정 순서. 타정 공정인지는 FK로 못 막음 → 앱에서 확인. 공정당 타정기 1대 전제 (Lek). 2대 이상이면 설비 단위 요약 필요';
COMMENT ON COLUMN br_tableting_summary.order_id IS '제조 ID. Lek batch를 manufacturing_order.batch_no로 찾아 변환해 저장';
COMMENT ON COLUMN br_tableting_summary.tbl_speed_mean IS '평균 타정 속도. Process.csv tbl_speed_mean. 속도 0 제외 평균, 원본 수치 기준 천 정/시간';
COMMENT ON COLUMN br_tableting_summary.tbl_speed_change_normalized IS '타정 속도 변경 횟수(정규화). Process.csv tbl_speed_change. 배치 크기 정규화값';
COMMENT ON COLUMN br_tableting_summary.tbl_speed_0_duration_normalized IS '속도 0 누적 시간(정규화). Process.csv tbl_speed_0_duration. 배치 크기 정규화값, 주말·휴일 정지 제외';
COMMENT ON COLUMN br_tableting_summary.total_waste_normalized IS '총 배제 정제 수(정규화). Process.csv total_waste. 타정기가 계수한 배제 정제 총수의 배치 크기 정규화값';
COMMENT ON COLUMN br_tableting_summary.weekend_run IS '주말 운전 여부. Process.csv weekend. 주말에 걸친 배치 여부, yes/no를 변환';
COMMENT ON COLUMN br_tableting_summary.fom_mean IS '평균 충전장치 회전속도. Process.csv fom_mean. 타정기 운전 중 평균, rpm';
COMMENT ON COLUMN br_tableting_summary.fom_change IS '셋업 충전장치 회전속도 변경 횟수. Process.csv fom_change. 회';
COMMENT ON COLUMN br_tableting_summary.srel_startup_mean IS '셋업 SREL 평균. Process.csv SREL_startup_mean. 셋업 중 본압축력 상대 표준편차의 평균, %';
COMMENT ON COLUMN br_tableting_summary.srel_production_mean IS '본생산 SREL 평균. Process.csv SREL_production_mean. %';
COMMENT ON COLUMN br_tableting_summary.srel_production_max IS '본생산 SREL 최댓값. Process.csv SREL_production_max. %';
COMMENT ON COLUMN br_tableting_summary.main_comp_force_mean IS '평균 본압축력. Process.csv main_CompForce mean. 본생산 중, kN';
COMMENT ON COLUMN br_tableting_summary.main_comp_force_sd IS '본압축력 표준편차. Process.csv main_CompForce_sd. 본생산 중, kN';
COMMENT ON COLUMN br_tableting_summary.main_comp_force_median IS '본압축력 중앙값. Process.csv main_CompForce_median. 본생산 중, kN';
COMMENT ON COLUMN br_tableting_summary.pre_comp_force_mean IS '평균 예압축력. Process.csv pre_CompForce_mean. 본생산 중, kN';
COMMENT ON COLUMN br_tableting_summary.tbl_fill_mean IS '평균 충전 깊이. Process.csv tbl_fill_mean. 본생산 중, mm';
COMMENT ON COLUMN br_tableting_summary.tbl_fill_sd IS '충전 깊이 표준편차. Process.csv tbl_fill_sd. 본생산 중, mm';
COMMENT ON COLUMN br_tableting_summary.cyl_height_mean IS '정제 원통부 높이 평균. Process.csv cyl_height_mean. 본생산 중, mm';
COMMENT ON COLUMN br_tableting_summary.stiffness_mean IS '하부 펀치 강성 평균. Process.csv stiffness_mean. 본생산 중, N';
COMMENT ON COLUMN br_tableting_summary.stiffness_max IS '하부 펀치 강성 최댓값. Process.csv stiffness_max. 본생산 중, N';
COMMENT ON COLUMN br_tableting_summary.stiffness_min IS '하부 펀치 강성 최솟값. Process.csv stiffness_min. 본생산 중, N';
COMMENT ON COLUMN br_tableting_summary.ejection_mean IS '정제 배출력 평균. Process.csv ejection_mean. 본생산 중 시점별 최대 배출력의 평균, N';
COMMENT ON COLUMN br_tableting_summary.ejection_max IS '정제 배출력 최댓값. Process.csv ejection_max. 본생산 중 시점별 최대 배출력의 최댓값, N';
COMMENT ON COLUMN br_tableting_summary.ejection_min IS '정제 배출력 최솟값. Process.csv ejection_min. 본생산 중 시점별 최대 배출력의 최솟값, N';
COMMENT ON COLUMN br_tableting_summary.startup_tbl_fill_range IS '셋업 충전 깊이 범위. Process.csv Startup_tbl_fill_maxDifference. 셋업 중 최대−최소 충전 깊이, mm';
COMMENT ON COLUMN br_tableting_summary.startup_main_comp_force_mean IS '셋업 평균 본압축력. Process.csv Startup_main_CompForce_mean. kN';
COMMENT ON COLUMN br_tableting_summary.startup_tbl_fill_mean IS '셋업 평균 충전 깊이. Process.csv Startup_tbl_fill_mean. mm';
COMMENT ON COLUMN br_tableting_summary.setup_duration_min IS '셋업 시간(분). Lek 원본에 없음 → Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.setup_stop_min IS '셋업 중 정지 시간(분). Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.production_stop_min IS '본생산 중 정지 시간(분). 주말·휴일 정지 제외. Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.trial_run_count IS '시운전 횟수(회). fom_change(충전장치 회전속도 변경 횟수)와 다른 값. Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.stop_reason IS '정지 사유. 기록이 없으면 NULL (화면: 기록 없음)';

-- 알림
CREATE TABLE notification (
    notification_id SERIAL NOT NULL,
    notification_type VARCHAR(20) NOT NULL,
    title VARCHAR(100) NOT NULL,
    summary VARCHAR(200) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    read_at TIMESTAMP,
    recipient_id INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    dismissed_at TIMESTAMP,
    step_no INTEGER,
    yield_pct NUMERIC(6,3),
    yield_lower_limit NUMERIC(6,3),
    CONSTRAINT notification_pkey PRIMARY KEY (notification_id),
    CONSTRAINT notification_recipient_id_fkey FOREIGN KEY (recipient_id) REFERENCES people (person_id),
    CONSTRAINT notification_order_id_fkey FOREIGN KEY (order_id) REFERENCES manufacturing_order (order_id),
    CONSTRAINT notification_step_no_fkey FOREIGN KEY (step_no, order_id) REFERENCES mo_step (step_no, order_id),
    CONSTRAINT notification_dedup_key UNIQUE NULLS NOT DISTINCT (recipient_id, order_id, step_no, notification_type)
);
CREATE INDEX notification_recipient_id_idx ON notification (recipient_id, notification_id);
COMMENT ON TABLE notification IS '알림';
COMMENT ON COLUMN notification.notification_id IS '알림 ID';
COMMENT ON COLUMN notification.notification_type IS '알림 유형. 수율 감지: incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈, → 공정 엔지니어·품질 담당자). 진행: RCA 완료 (→ 공정 엔지니어·품질 담당자) / RCA 보고서 (작성 완료 → 품질 담당자) / CAPA 보고서 (CAPA Agent 작성 완료 → 품질 담당자) / CAPA 수행 완료 (→ 품질 담당자) / 유효성 평가 (CAPA Agent 평가 초안 → 품질 담당자) / 완료 보고서 (유효성 평가 승인 → 품질 담당자). 화면 이름은 API에서 바꿈';
COMMENT ON COLUMN notification.title IS '제목';
COMMENT ON COLUMN notification.summary IS '한 줄 설명';
COMMENT ON COLUMN notification.created_at IS '생성 일시';
COMMENT ON COLUMN notification.read_at IS '읽은 일시. NULL이면 안 읽음 (빨간 점, 종 배지 건수). 지금 확인하기·수율 대시보드에서 보기로 배치를 열면 최초 한 번 채움';
COMMENT ON COLUMN notification.recipient_id IS '수신자 ID. 알림 받는 사람';
COMMENT ON COLUMN notification.order_id IS '제조 ID. 알림 대상 배치. 배치 번호·제품은 제조지시서에서 조회';
COMMENT ON COLUMN notification.dismissed_at IS '사용하지 않음. 나중에 보기·알림 센터 닫기는 화면만 닫고 알림 상태를 바꾸지 않는다';
COMMENT ON COLUMN notification.step_no IS '공정 순서. 감지된 공정 (mo_step). 공정과 무관한 알림이면 NULL';
COMMENT ON COLUMN notification.yield_pct IS '감지 당시 실제 수율(%)';
COMMENT ON COLUMN notification.yield_lower_limit IS '감지 당시 적용 하한(%). 부족분 = 적용 하한 - 실제 수율 (%p)';
COMMENT ON CONSTRAINT notification_dedup_key ON notification IS '수신자·배치·공정·유형마다 알림 1건. 같은 감지 결과를 다시 받거나 RCA를 다시 실행해도 늘지 않는다';

-- 물어보기 대화 목록
CREATE TABLE chat_thread (
    thread_id UUID NOT NULL,
    user_id VARCHAR(100) NOT NULL,
    title VARCHAR(200) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    owner_person_id INTEGER,
    CONSTRAINT chat_thread_pkey PRIMARY KEY (thread_id),
    CONSTRAINT chat_thread_owner_person_id_fkey FOREIGN KEY (owner_person_id) REFERENCES people (person_id) ON DELETE SET NULL
);
COMMENT ON TABLE chat_thread IS '물어보기 대화 목록';
COMMENT ON COLUMN chat_thread.thread_id IS '대화 ID. 에이전트 checkpointer의 thread_id와 같은 값 (메시지는 checkpointer에 저장)';
COMMENT ON COLUMN chat_thread.user_id IS '사용자 ID. 내부 식별자만 (resolve_end_user 결과). 개인정보 금지';
COMMENT ON COLUMN chat_thread.title IS '제목. 첫 질문 등';
COMMENT ON COLUMN chat_thread.created_at IS '생성 일시';
COMMENT ON COLUMN chat_thread.updated_at IS '최근 대화 일시';
COMMENT ON COLUMN chat_thread.owner_person_id IS '소유자 ID. 대화를 만든 로그인 사용자 (people.person_id). 사람이 지워지면 NULL, 소유자가 없는 대화는 아무도 열 수 없다';

COMMIT;
