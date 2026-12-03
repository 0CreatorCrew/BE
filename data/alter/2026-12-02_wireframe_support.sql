-- 와이어프레임(공정 엔지니어 화면 18개) 지원을 위한 스키마 변경. 2026-12-02
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 RDS에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-02_wireframe_support.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.
--
-- 적용 전 확인
-- 1. product.product_code: 기존 행에 값을 채운 뒤 맨 아래 SET NOT NULL 주석을 풀고 적용한다.
-- 2. incident_report.incident_type, rca_hypothesis.review_status에 CHECK 밖의 값이 있으면 실패한다.

BEGIN;

-- 1. 수율 기준 정밀도: 97.684처럼 소수 셋째 자리
ALTER TABLE ps_process_step ALTER COLUMN yield_lower_limit TYPE NUMERIC(6,3), ALTER COLUMN yield_upper_limit TYPE NUMERIC(6,3);
ALTER TABLE mo_step ALTER COLUMN yield_lower_limit TYPE NUMERIC(6,3), ALTER COLUMN yield_upper_limit TYPE NUMERIC(6,3);
ALTER TABLE incident_report ALTER COLUMN yield_lower_limit TYPE NUMERIC(6,3), ALTER COLUMN yield_upper_limit TYPE NUMERIC(6,3);

-- 2. 제품 코드
ALTER TABLE product ADD COLUMN product_code VARCHAR(20);
ALTER TABLE product ADD CONSTRAINT product_product_code_key UNIQUE (product_code);
COMMENT ON COLUMN product.product_code IS '제품 코드. UNIQUE. Lek code (예: 13). 화면 제품 선택(Code 13)에 사용';

-- 3. 주성분 구분
ALTER TABLE material ADD COLUMN is_active_ingredient BOOLEAN DEFAULT false NOT NULL;
COMMENT ON COLUMN material.is_active_ingredient IS '주성분 여부. 배치 카드의 원료 번호(주성분 로트)를 찾을 때 사용. Lek은 api_batch 원료만 true';

-- 4. 셋업 지표
ALTER TABLE br_tableting_summary
    ADD COLUMN setup_duration_min NUMERIC,
    ADD COLUMN setup_stop_min NUMERIC,
    ADD COLUMN production_stop_min NUMERIC,
    ADD COLUMN trial_run_count INTEGER,
    ADD COLUMN stop_reason TEXT;
COMMENT ON COLUMN br_tableting_summary.setup_duration_min IS '셋업 시간(분). Lek 원본에 없음 → Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.setup_stop_min IS '셋업 중 정지 시간(분). Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.production_stop_min IS '본생산 중 정지 시간(분). 주말·휴일 정지 제외. Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.trial_run_count IS '시운전 횟수(회). fom_change(충전장치 회전속도 변경 횟수)와 다른 값. Lek 적재분은 NULL';
COMMENT ON COLUMN br_tableting_summary.stop_reason IS '정지 사유. 기록이 없으면 NULL (화면: 기록 없음)';

-- 5. 발생 유형 CHECK, 초안을 위한 NULL 허용
ALTER TABLE incident_report ADD CONSTRAINT incident_report_incident_type_check CHECK (incident_type IN ('수율 이상', '수율 일탈'));
ALTER TABLE incident_report
    ALTER COLUMN reported_at DROP NOT NULL,
    ALTER COLUMN department DROP NOT NULL,
    ALTER COLUMN initial_action DROP NOT NULL,
    ALTER COLUMN initial_action_from DROP NOT NULL,
    ALTER COLUMN disposition DROP NOT NULL,
    ALTER COLUMN reporter_id DROP NOT NULL,
    ALTER COLUMN initial_action_person_id DROP NOT NULL;
COMMENT ON COLUMN incident_report.incident_type IS '발생 유형. CHECK IN (수율 이상, 수율 일탈). 화면 이름은 API에서 바꿈 (수율 이상 → 이상 추세)';
COMMENT ON COLUMN incident_report.reported_at IS '보고 일시. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.department IS '관할 부서. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_assessment IS '초기 원인 추정, 공정 및 제품 품질 영향. 발생 보고서 4절 제품 품질 영향 평가도 여기에 기록';
COMMENT ON COLUMN incident_report.initial_action IS '초기 조치 내용. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_action_from IS '초기 조치 시작 일시. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.disposition IS '제품 처분 상태. 출하 보류 및 격리 / 폐기 / 재가공 / 기타. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.reporter_id IS '보고자 ID. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';
COMMENT ON COLUMN incident_report.initial_action_person_id IS '초기 조치 담당자 ID. 시스템이 초안을 만들 때는 NULL, 승인 전에 앱에서 필수 확인';

ALTER TABLE rca_report
    ALTER COLUMN department DROP NOT NULL,
    ALTER COLUMN investigation_scope DROP NOT NULL,
    ALTER COLUMN observed_problem DROP NOT NULL;
COMMENT ON COLUMN rca_report.department IS '담당부서. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.investigation_scope IS '조사 기간 및 비교 범위. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.observed_problem IS '관찰된 문제. Agent 초안에서 비어 있을 수 있음. 품질 담당자에게 보내기 전에 앱에서 필수 확인';
COMMENT ON COLUMN rca_report.five_why IS '5Why 분석 경로 요약. 가설별 단계는 rca_five_why';

-- 6. 가설 = 6M 칸 = 원인 후보
ALTER TABLE rca_hypothesis
    ADD COLUMN category_6m VARCHAR(10),
    ADD COLUMN title VARCHAR(100),
    ADD COLUMN key_value VARCHAR(50);
ALTER TABLE rca_hypothesis ADD CONSTRAINT rca_hypothesis_review_status_check CHECK (review_status IN ('채택', '보류', '기각', '미확인'));
ALTER TABLE rca_hypothesis ADD CONSTRAINT rca_hypothesis_category_6m_check CHECK (category_6m IN ('자재', '설비', '방법', '측정', '인력', '환경'));
COMMENT ON COLUMN rca_hypothesis.hypothesis_text IS '가설 내용. 6M 칸·원인 후보 카드의 설명 줄, 근거 자료 탭의 요약 한 줄';
COMMENT ON COLUMN rca_hypothesis.review_status IS '리뷰 상태. CHECK IN (채택, 보류, 기각, 미확인). 채택은 rca_root_cause가 참조, 미확인은 원인 후보 카드의 ?';
COMMENT ON COLUMN rca_hypothesis.category_6m IS '6M 범주. CHECK IN (자재, 설비, 방법, 측정, 인력, 환경). 원인 후보의 공정 칸: 자재면 원료, 그 외는 발생 공정명';
COMMENT ON COLUMN rca_hypothesis.title IS '짧은 이름. 예: 셋업 장기화, 주성분 로트 205, 원인 미확인';
COMMENT ON COLUMN rca_hypothesis.key_value IS '대표 값. 단위 포함 표시값 (예: 212분, 205 로트, 42,173정)';

-- 7. 영향을 준 인자, 근거 자료 표
ALTER TABLE rca_data_source
    ADD COLUMN category_6m VARCHAR(10),
    ADD COLUMN current_value VARCHAR(50),
    ADD COLUMN usual_value VARCHAR(50),
    ADD COLUMN factor_order INTEGER,
    ADD COLUMN related_causes VARCHAR(50);
ALTER TABLE rca_data_source ADD CONSTRAINT rca_data_source_category_6m_check CHECK (category_6m IN ('자재', '설비', '방법', '측정', '인력', '환경'));
ALTER TABLE rca_data_source ADD CONSTRAINT rca_data_source_factor_order_check CHECK (factor_order BETWEEN 1 AND 6);
COMMENT ON COLUMN rca_data_source.category_6m IS '6M 범주. 근거 자료 화면의 탭. CHECK IN (자재, 설비, 방법, 측정, 인력, 환경)';
COMMENT ON COLUMN rca_data_source.current_value IS '이번 값. 단위 포함 표시값 (예: 212분, 기록 없음)';
COMMENT ON COLUMN rca_data_source.usual_value IS '평소 값. 비교 배치 기준 표시값 (예: 48분). 없으면 NULL';
COMMENT ON COLUMN rca_data_source.factor_order IS '영향을 준 인자 순서. 1~6이면 RCA 결과의 영향을 준 인자, NULL이면 근거 자료 표에만 나옴. 배치별 값 그래프는 data_item으로 조회해 계산';
COMMENT ON COLUMN rca_data_source.related_causes IS '관련 원인 표시값. 예: R1,R2 / 보류 / ?. 분석할 때마다 다시 씀';

-- 8. 알림 목록에서 빼기
ALTER TABLE notification ADD COLUMN dismissed_at TIMESTAMP;
COMMENT ON COLUMN notification.notification_type IS '알림 유형. incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈)';
COMMENT ON COLUMN notification.read_at IS '읽은 일시. NULL이면 안 읽음 (빨간 점). 알림 센터 판을 열면 채움';
COMMENT ON COLUMN notification.dismissed_at IS '목록에서 뺀 일시. NULL이면 알림 센터 목록에 남음 (숫자 배지). 수율 대시보드에서 보기를 누르면 채움';

-- 9. 새 테이블
-- RCA 가설별 5 Why
CREATE TABLE rca_five_why (
    hypothesis_id INTEGER NOT NULL,
    rca_id INTEGER NOT NULL,
    why_seq INTEGER NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    confirmation VARCHAR(4) NOT NULL,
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

-- 물어보기 대화 목록
CREATE TABLE chat_thread (
    thread_id UUID NOT NULL,
    user_id VARCHAR(100) NOT NULL,
    title VARCHAR(200) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT chat_thread_pkey PRIMARY KEY (thread_id)
);
COMMENT ON TABLE chat_thread IS '물어보기 대화 목록';
COMMENT ON COLUMN chat_thread.thread_id IS '대화 ID. 에이전트 checkpointer의 thread_id와 같은 값 (메시지는 checkpointer에 저장)';
COMMENT ON COLUMN chat_thread.user_id IS '사용자 ID. 내부 식별자만 (resolve_end_user 결과). 개인정보 금지';
COMMENT ON COLUMN chat_thread.title IS '제목. 첫 질문 등';
COMMENT ON COLUMN chat_thread.created_at IS '생성 일시';
COMMENT ON COLUMN chat_thread.updated_at IS '최근 대화 일시';

-- product_code를 채운 뒤 적용
-- ALTER TABLE product ALTER COLUMN product_code SET NOT NULL;

COMMIT;
