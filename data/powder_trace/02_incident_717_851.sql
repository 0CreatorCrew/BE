-- 일탈 배치 717·851. 저장소 루트에서 psql로 실행한다. 원본은 tests/csv/{13,17}_powder_trace.csv다.
-- 기본 동작 seed는 원본을 검증하고 알림·발생보고서·RCA(5 Why)·CAPA 미승인 초안을 한 트랜잭션으로 만든다.
-- 읽기 전용으로 실행할 때는 -v action=records(타정 원본 대조), list(알림 목록), verify(두 배치의 보고서 검증)를 쓴다.
-- 알림 하나의 두 보고서는 -v action=report -v notification_id=<ID>로 조회한다.
-- 단계별 실행은 prepare → open → submit → approve → rca → capa → report 순서다.
-- prepare 이후 각 단계는 notification_id를 받는다. open·approve는 로그인한 확인자가 처리한다.
-- submit은 로그인한 보고자의 report_fields(JSON)를 받는다. 필수 필드는 department, initial_action,
-- initial_action_from(UTC), initial_action_person_id, disposition이며 disposition_note는 선택이다.
-- 처분은 출하 보류 및 격리, 폐기, 재가공, 기타 중 하나다.
-- prepare·seed는 두 배치, 제출·승인·분석은 선택한 배치의 DB 타정값과 구간별 깨짐 수량을 포함한 CSV를 검증한다.
-- 읽기 전용 records·verify는 DB 타정값을 원본 SHA-256과 대조한다. verify는 보고서의 발생·발견 시각도 검증한다.
-- 별도 시험 DB에서 -v action=test로 두 배치의 제출·승인·분석·초안 생성과 재실행을 검증한다.
-- 새 DB에는 data/schema.sql, 기존 DB에는 data/alter/2026-12-04_user_session.sql을 먼저 적용한다.
-- 빈 시연 DB는 저장소 루트에서 uv sync 후 아래 명령으로 배치와 담당자를 1회 적재한다.
-- psql -X -h localhost -U p8_3 -d p8_3 -v action=import -f data/powder_trace/02_incident_717_851.sql
-- 단일 배치만 적재할 때는 -v batch_no=716처럼 지정한다.
-- 같은 디렉터리에서 bash/zsh용 함수를 정의하면 비밀번호를 숨김 입력한다.
-- powder_psql() (
--     printf '계정 비밀번호: ' >&2
--     IFS= read -rs POWDER_TRACE_PASSWORD || return 1
--     printf '\n' >&2
--     export POWDER_TRACE_PASSWORD
--     psql -X -h localhost -U p8_3 -d p8_3 "$@"
-- )
-- 시연 데이터의 확인자 계정을 등록한 뒤 같은 비밀번호로 로그인하거나 배치 업무를 실행한다.
-- powder_psql -v action=setup -v person_id=-71602 -v login_id=reviewer -f data/powder_trace/02_incident_717_851.sql
-- powder_psql -v action=login -v login_id=reviewer -f data/powder_trace/02_incident_717_851.sql
-- powder_psql -v login_id=reviewer -f data/powder_trace/02_incident_717_851.sql

\set ON_ERROR_STOP on
\if :{?action}
    \set powder_command :action
\else
    \set powder_command seed
\endif
SELECT :'powder_command' = 'import' AS importing \gset wf_
\if :wf_importing
    \set account_run_workflow false
    \set wf_csv true
BEGIN;
SET LOCAL search_path = pg_temp, public;
SET LOCAL TIME ZONE 'UTC';
\if :{?batch_no}
    SET LOCAL powder_trace.batch TO :'batch_no';
\else
    SET LOCAL powder_trace.batch TO '';
\endif
\else
    \set wf_csv false
    \set powder_account_only true
    \ir 01_normal_716_850.sql
\endif

\if :account_run_workflow
\set powder_actor_id :powder_login_person_id
\set powder_step_action :powder_command
\if :{?actor_id}
    SELECT :'powder_step_action' IN ('open', 'submit', 'approve')
       AND (nullif(:'actor_id', '')::integer <> :'powder_actor_id'::integer) IS TRUE AS actor_mismatch
    \gset
    \if :actor_mismatch
        DO $$ BEGIN RAISE EXCEPTION 'actor_id가 로그인한 사람과 다릅니다'; END $$;
    \endif
\endif
SELECT :'powder_step_action' = 'test' AS test,
       :'powder_step_action' IN ('list','records','report','verify') AS read_only \gset wf_
\if :wf_read_only
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
\else
BEGIN ISOLATION LEVEL READ COMMITTED;
\endif

\if :wf_test
    \set powder_step_action prepare
\endif

\if :{?notification_id}
\else
\set notification_id ''
\endif
\if :{?report_fields}
\else
\set report_fields '{}'
\endif
\set allowed_dispositions '{"출하 보류 및 격리","폐기","재가공","기타"}'
SELECT :'powder_step_action' IN ('prepare','seed','submit','approve','rca','capa') AS csv,
       :'powder_step_action' IN ('records','verify','seed','prepare','submit','approve','rca','capa') AS records,
       :'powder_command' IN ('records','verify','seed','test') AS show_records,
       :'powder_step_action' IN ('prepare','seed') AS install,
       :'powder_step_action' IN ('prepare','seed','rca','capa') AS process,
       :'powder_step_action' IN ('open','submit','approve','rca','capa','report') AS single,
       :'powder_step_action' IN ('open','approve') AS review,
       :'powder_step_action' = 'submit' AS submit,
       :'powder_command' IN ('seed','capa','verify','test') AS check_reports,
       :'powder_command' IN ('seed','verify','test') AS show_checks,
       :'powder_step_action' IN ('prepare','list') AS list
\gset wf_

SET LOCAL search_path = pg_temp, public;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL powder_trace.action TO :'powder_step_action';
SET LOCAL powder_trace.batch TO '';
-- 스키마 설치와 개별 단계가 겹칠 때도 스키마 잠금, 제조지시 잠금 순서를 지킨다.
\if :wf_install
SELECT pg_advisory_xact_lock(hashtextextended('powder_trace.install', 0));
\elif :wf_single
SELECT pg_advisory_xact_lock_shared(hashtextextended('powder_trace.install', 0));
\endif
\if :wf_test
-- 두 배치의 시험을 한 트랜잭션에서 실행한다.
SET LOCAL plpgsql.check_asserts = on;
DO $$
BEGIN
    IF current_database() <> 'p8_3' OR EXISTS (SELECT FROM public.incident_report i JOIN public.manufacturing_order o USING (order_id)
               WHERE o.batch_no IN ('717','851'))
       OR EXISTS (SELECT FROM public.notification n JOIN public.manufacturing_order o USING (order_id)
                  WHERE o.batch_no IN ('717','851')) THEN
        RAISE EXCEPTION '이 테스트는 사건이 없는 별도 DB에서 실행하세요';
    END IF;
END $$;
\endif
DO $$
BEGIN
    IF current_database() <> 'p8_3' THEN
        RAISE EXCEPTION '717·851 합성 워크플로는 로컬 p8_3용입니다 (현재 DB %)', current_database();
    END IF;
    IF current_setting('powder_trace.action') NOT IN
       ('records','prepare','seed','list','open','submit','approve','rca','capa','report','verify') THEN
        RAISE EXCEPTION '지원하지 않는 단계 %', current_setting('powder_trace.action');
    END IF;
    IF current_setting('powder_trace.action') NOT IN ('records','prepare','seed')
       AND to_regclass('powder_trace.notifications') IS NULL THEN
        RAISE EXCEPTION 'action=prepare 또는 seed로 SQL 워크플로를 먼저 준비하세요';
    END IF;
END $$;

-- 시드가 알림을 만든 뒤에도 같은 열람 조건을 현재 데이터에 적용한다.
SELECT format($query$
    SELECT n.notification_id
    FROM powder_trace.notifications n
    JOIN public.incident_report i USING (incident_id)
    JOIN public.br_step s ON (s.order_id, s.step_no) = (i.order_id, i.step_no)
    LEFT JOIN LATERAL (
        SELECT min(p.person_id) AS person_id FROM public.people p
        WHERE p.role = '작업자' AND (s.operator_id IS NULL OR p.person_id = s.operator_id)
        HAVING count(*) = 1
    ) worker ON true
    WHERE %L::integer IN (n.recipient_id, i.reporter_id, worker.person_id)
$query$, :'powder_actor_id'::integer) AS readable_notifications
\gset wf_

\if :wf_single
SELECT (SELECT batch_no FROM powder_trace.notifications
        WHERE notification_id = nullif(:'notification_id', '')::integer
          AND notification_id IN (:wf_readable_notifications)) AS selected_batch
\gset wf_
\if :{?wf_selected_batch}
    SET LOCAL powder_trace.batch TO :'wf_selected_batch';
\else
    DO $$ BEGIN RAISE EXCEPTION '담당 사건에 연결된 notification_id가 필요합니다'; END $$;
\endif
\endif

\endif

\if :wf_csv
-- 두 파일 모두 첫 헤더에 UTF-8 BOM이 있다. HEADER MATCH로 열 이름과 순서를 검사한다.
CREATE TEMP TABLE trace_common_fields (
    U&"\FEFFtimestamp" text, campaign text, batch text, code text, tbl_speed text, fom text,
    main_comp text, tbl_fill text, "SREL" text, pre_comp text, produced text, waste text,
    cyl_main text, cyl_pre text, stiffness text, ejection text, sample_seq integer,
    source_type text, chipping_reject_qty_interval integer, record_type text, role text,
    handling text, temp_c text, rh_pct text, wait_min text, open_min numeric,
    initial_moisture_pct text, feed_moisture_pct numeric, trial_peak_ejection_n text,
    trial_chipped numeric, trial_examined numeric, comparison_id text, outdoor_rh_pct text
) ON COMMIT DROP;
CREATE TEMP TABLE trace_container_fields (
    container_id text, feed_until text, moisture_sample_at text, min_transit_run_min text,
    max_transit_run_min text, die_main_container_model text, die_main_share_model text,
    die_wettest_share_model text, die_moisture_model_pct text
) ON COMMIT DROP;
CREATE TEMP TABLE trace_17 (LIKE trace_common_fields, LIKE trace_container_fields) ON COMMIT DROP;
CREATE TEMP TABLE trace_13 (
    LIKE trace_common_fields, approved_yield_lower_pct numeric, yield_spec_ref text, LIKE trace_container_fields
) ON COMMIT DROP;

SELECT current_setting('powder_trace.batch') IN ('', '716', '717', '718') AS load_17,
       current_setting('powder_trace.batch') IN ('', '850', '851', '852') AS load_13
\gset wf_
\if :wf_load_17
\echo '제품 17 타정 원본 읽기'
\copy trace_17 FROM 'tests/csv/17_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
\endif
\if :wf_load_13
\echo '제품 13 타정 원본 읽기'
\copy trace_13 FROM 'tests/csv/13_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
\endif

CREATE TEMP VIEW trace_source AS
WITH samples AS (
    SELECT '17' AS file_code, U&"\FEFFtimestamp" AS sample_time, campaign, batch, code, produced, waste,
           ejection, sample_seq, source_type, chipping_reject_qty_interval, record_type, role, handling,
           open_min, feed_moisture_pct, trial_chipped, trial_examined, comparison_id, container_id,
           ARRAY[tbl_speed, fom, main_comp, pre_comp, tbl_fill, cyl_main, cyl_pre, stiffness, ejection, "SREL"]
                AS measurements, NULL::numeric AS approved_yield_lower_pct FROM trace_17
    UNION ALL
    SELECT '13', U&"\FEFFtimestamp", campaign, batch, code, produced, waste,
           ejection, sample_seq, source_type, chipping_reject_qty_interval, record_type, role, handling,
           open_min, feed_moisture_pct, trial_chipped, trial_examined, comparison_id, container_id,
           ARRAY[tbl_speed, fom, main_comp, pre_comp, tbl_fill, cyl_main, cyl_pre, stiffness, ejection, "SREL"],
           approved_yield_lower_pct FROM trace_13
)
SELECT file_code, sample_time, campaign, batch, code,
       nullif(nullif(produced, ''), 'NULL')::integer AS produced,
       nullif(nullif(waste, ''), 'NULL')::integer AS waste,
       nullif(nullif(ejection, ''), 'NULL')::numeric AS ejection,
       sample_seq, source_type, chipping_reject_qty_interval, record_type, role, handling,
       open_min, feed_moisture_pct, trial_chipped, trial_examined, comparison_id, container_id,
       array_replace(array_replace(measurements, 'NULL', NULL), '', NULL)::numeric[] AS measurements,
       approved_yield_lower_pct
FROM samples;
\endif

\if :wf_importing
-- production 행마다 새 제조지시를 만들고 같은 제품·캠페인·배치의 관측을 연결한다.
CREATE TEMP TABLE import_batches ON COMMIT DROP AS
SELECT batch, code, campaign, source_type,
       CASE WHEN file_code = '13' THEN approved_yield_lower_pct ELSE 95.0 END AS yield_lower_limit,
       NULL::integer AS order_id
FROM trace_source
WHERE record_type = 'production' AND current_setting('powder_trace.batch') IN ('', batch);
ALTER TABLE import_batches ADD PRIMARY KEY (batch);
DO $$
BEGIN
    IF (SELECT count(*) FROM import_batches) <>
       (CASE WHEN current_setting('powder_trace.batch') = '' THEN 6 ELSE 1 END) THEN
        RAISE EXCEPTION '요청한 시연 배치의 production 행을 확인하세요';
    END IF;
END $$;

INSERT INTO public.process (process_id, process_name) VALUES (1, '타정');
INSERT INTO public.equipment (equipment_name) VALUES ('테스트 타정기')
RETURNING equipment_id \gset import_
INSERT INTO public.product (product_code, product_name, dosage_form, description)
SELECT DISTINCT code, '테스트 제품 ' || code, '정제', '적재 검증용' FROM import_batches;
INSERT INTO public.product_standard
    (product_id, indications, dosage_admin, standard_batch_size, batch_size_unit, written_date)
SELECT product_id, '테스트', '테스트', 100000, '정', DATE '2020-01-01'
FROM public.product WHERE product_code IN (SELECT code FROM import_batches);
INSERT INTO public.campaign (campaign_no) SELECT DISTINCT campaign FROM import_batches;

WITH orders AS (
    INSERT INTO public.manufacturing_order
        (batch_no, campaign_id, ps_id, batch_size, batch_size_unit, source_type)
    SELECT b.batch, c.campaign_id, ps.ps_id, 100000, '정', b.source_type
    FROM import_batches b
    JOIN public.product p ON p.product_code = b.code
    JOIN public.product_standard ps USING (product_id)
    JOIN public.campaign c ON c.campaign_no = b.campaign
    RETURNING batch_no, order_id
)
UPDATE import_batches b SET order_id = o.order_id FROM orders o WHERE b.batch = o.batch_no;
INSERT INTO public.mo_step (order_id, step_no, process_id, yield_lower_limit)
SELECT order_id, 1, 1, yield_lower_limit FROM import_batches;
INSERT INTO public.batch_record (order_id) SELECT order_id FROM import_batches;
INSERT INTO public.br_step (order_id, step_no) SELECT order_id, 1 FROM import_batches;
INSERT INTO public.br_step_equipment (order_id, step_no, equipment_id)
SELECT order_id, 1, :'import_equipment_id'::integer FROM import_batches;

INSERT INTO public.br_tableting_log (
    order_id, step_no, equipment_id, sample_seq, observed_at, observed_at_precision,
    tbl_speed, fom, main_comp, pre_comp, tbl_fill, main_cyl_height, pre_cyl_height,
    stiffness, ejection, srel, produced, waste, tbl_cyl_height
)
SELECT b.order_id, 1, :'import_equipment_id'::integer, s.sample_seq,
       to_timestamp(s.sample_time, 'DDMMYYYY HH24:MI')::timestamp, 'minute',
       s.measurements[1], s.measurements[2], s.measurements[3], s.measurements[4], s.measurements[5],
       s.measurements[6], s.measurements[7], s.measurements[8], s.ejection, s.measurements[10],
       s.produced, s.waste, CASE WHEN (s.code, s.campaign, s.batch) = ('17','144','716') THEN 2 END
FROM trace_source s
LEFT JOIN import_batches b USING (code, campaign, batch)
WHERE s.record_type = 'tableting' AND current_setting('powder_trace.batch') IN ('', s.batch);

-- 기준 배치와 일탈 배치의 담당자를 연결하고 716의 제조기록과 수율을 완성한다.
DO $$
DECLARE
    baseline integer;
    last_sample record;
    staff_count integer;
    baseline_yield numeric;
BEGIN
    IF NOT EXISTS (SELECT FROM import_batches WHERE batch IN ('716','717','851')) THEN RETURN; END IF;
    INSERT INTO public.people AS p (person_id, role, person_name)
    VALUES (-71601, '작업자', '시연 작업자 716'), (-71602, '확인자', '시연 확인자 716')
    ON CONFLICT (person_id) DO UPDATE SET role = EXCLUDED.role
    WHERE (p.role, p.person_name) = (EXCLUDED.role, EXCLUDED.person_name);
    GET DIAGNOSTICS staff_count = ROW_COUNT;
    IF staff_count <> 2 THEN RAISE EXCEPTION '시연 담당자 ID 충돌'; END IF;
    UPDATE public.br_step SET operator_id = -71601, verifier_id = -71602
    WHERE step_no = 1 AND order_id IN (SELECT order_id FROM import_batches WHERE batch IN ('716','717','851'));

    SELECT order_id INTO baseline FROM import_batches WHERE (code, campaign, batch) = ('17','144','716');
    IF NOT FOUND THEN RETURN; END IF;
    SELECT min(l.observed_at) OVER () AS first_at, count(*) OVER () AS samples,
           l.sample_seq, l.observed_at, l.produced, l.waste, o.batch_size
    INTO last_sample FROM public.br_tableting_log l JOIN public.manufacturing_order o USING (order_id)
    WHERE l.order_id = baseline AND o.source_type = 'synthetic' AND o.batch_size_unit = '정'
    ORDER BY l.sample_seq DESC LIMIT 1;
    IF NOT FOUND OR (last_sample.samples, last_sample.sample_seq, last_sample.produced,
                     last_sample.waste, last_sample.batch_size) IS DISTINCT FROM (2447,2447,99000,1000,100000) THEN
        RAISE EXCEPTION '716번 시연 CSV의 관측 건수 또는 최종 생산 수량 불일치';
    END IF;
    baseline_yield := 100.0 * last_sample.produced / last_sample.batch_size;
    UPDATE public.manufacturing_order SET instructor_id = -71602, instructed_date = last_sample.first_at::date - 1
    WHERE order_id = baseline;
    UPDATE public.batch_record SET recorder_id = -71601, mfg_date = last_sample.observed_at::date,
        batch_yield = baseline_yield WHERE order_id = baseline;
    UPDATE public.mo_step SET yield_upper_limit = 100 WHERE order_id = baseline AND step_no = 1;
    UPDATE public.br_step SET work_desc = '시연용 타정 작업 및 수량 확인', actual_output = last_sample.produced,
        yield_pct = baseline_yield,
        yield_out_reason = '시연 수율 기준 충족', work_start = last_sample.first_at - interval '5 minutes',
        work_end = last_sample.observed_at + interval '5 minutes', startup_waste_count = 0,
        startup_waste_source = '시연 설정(가동 전 폐기 0정)', reject_count = 0,
        yield_basis_qty = last_sample.batch_size, yield_basis_unit = '정', yield_basis_type = '제조지시 수량'
    WHERE order_id = baseline AND step_no = 1;
END $$;
DROP VIEW pg_temp.trace_source;
COMMIT;
\elif :account_run_workflow
\if :wf_csv

-- 제조지시와 타정 행을 트랜잭션 끝까지 잠가 검증과 문서 저장이 같은 관측값을 사용하게 한다.
DO $$
DECLARE
    focus_batch text := nullif(current_setting('powder_trace.batch'), '');
    order_ids integer[];
BEGIN
    SELECT array_agg(o.order_id) INTO order_ids FROM (
        SELECT order_id FROM public.manufacturing_order
        WHERE (batch_no IN ('716','717','718') AND (focus_batch IS NULL OR focus_batch = '717'))
           OR (batch_no IN ('850','851','852') AND (focus_batch IS NULL OR focus_batch = '851'))
        ORDER BY batch_no FOR UPDATE
    ) o;
    -- 각 자식의 FK 검사가 참조하는 부모 행을 같은 순서로 잠근다.
    -- 기존 로그의 행 잠금만으로는 같은 설비에 새 sample_seq를 추가하는 INSERT를 막을 수 없다.
    PERFORM FROM public.mo_step WHERE order_id = ANY (order_ids)
    ORDER BY order_id, step_no FOR UPDATE;
    PERFORM FROM public.br_step WHERE order_id = ANY (order_ids)
    ORDER BY order_id, step_no FOR UPDATE;
    PERFORM FROM public.br_step_equipment WHERE order_id = ANY (order_ids)
    ORDER BY order_id, step_no, equipment_id FOR UPDATE;
    PERFORM FROM public.br_tableting_log l WHERE l.order_id = ANY (order_ids)
    ORDER BY l.order_id, l.step_no, l.equipment_id, l.sample_seq FOR SHARE;
END $$;

-- 선택한 사건의 선행·후속 배치를 검증한다.
-- 기준값은 tests/csv/{13,17}_powder_trace.csv의 tableting 행에서 계산했다.
-- 각 배치의 관측 순번은 1부터 CSV 행 수까지 연속이다. 추가 행에는 중복 순번과 범위 밖 순번이 포함된다.
DECLARE normal_checks SCROLL CURSOR FOR
WITH expected (incident_batch, batch_no, product_code, campaign_no, csv_rows, csv_sha256) AS (
    VALUES
        ('717', '716', '17', '144',    2447, 'eebce5cb88bc73b610f9872daecc1be513cb21eb649efe846d3c50c87c014123'),
        ('851', '850', '13', '920013', 2139, 'e3f5e8e41c230ae147613a7582c0a7fe9ed8c3e314e7b59fbfde3ba66583ac59'),
        ('717', '718', '17', '144',    2437, '971bb84e06ed9cfb7e49cce259fa2f940872f0d387c397f16af5934949e012fd'),
        ('851', '852', '13', '920013', 2127, 'a197f2e40ee7be55509e616bff12c2aa051297f38c6de75e2464a870641b1668')
),
observations AS (
    SELECT o.batch_no, l.sample_seq, x.csv_rows,
           (p.product_code = x.product_code AND c.campaign_no = x.campaign_no
            AND o.source_type = 'synthetic' AND br.record_id IS NOT NULL
            AND o.batch_size = 100000 AND o.batch_size_unit = '정'
            AND ps.standard_batch_size = 100000 AND ps.batch_size_unit = '정'
            AND s.step_no = 1 AND proc.process_name = '타정' AND s.yield_lower_limit = 95.0
            AND eq.equipment_name = '테스트 타정기'
            AND l.observed_at_precision = 'minute'
            -- 716은 원통부 높이와 제조지시·제조기록·공정 기준·공정 기록의 모든 필드를 확인한다.
            AND CASE WHEN o.batch_no = '716'
                     THEN l.tbl_cyl_height = 2 AND o IS NOT NULL AND br IS NOT NULL
                          AND s IS NOT NULL AND bs IS NOT NULL
                          -- 마지막 관측의 누적 양품으로 공정 생산량과 공정·배치 수율을 검산한다.
                          AND (l.sample_seq <> x.csv_rows OR (
                              bs.actual_output = l.produced
                              AND bs.yield_pct * o.batch_size = 100.0 * l.produced
                              AND br.batch_yield = bs.yield_pct
                          ))
                     ELSE l.tbl_cyl_height IS NULL END
           ) IS TRUE AS references_ok,
           -- 순번·시각·측정값·누적 수량을 아래 순서로 직렬화한다. NULL은 ~, 필드 구분은 |,
           -- 행 구분은 LF이며 마지막 개행은 없다. 숫자의 소수부 끝 0은 제거한다.
           array_to_string(ARRAY[
               l.sample_seq::text, to_char(l.observed_at, 'YYYY-MM-DD"T"HH24:MI:SS.US'),
               trim_scale(l.tbl_speed)::text,       trim_scale(l.fom)::text,
               trim_scale(l.main_comp)::text,       trim_scale(l.pre_comp)::text,
               trim_scale(l.tbl_fill)::text,        trim_scale(l.main_cyl_height)::text,
               trim_scale(l.pre_cyl_height)::text,  trim_scale(l.stiffness)::text,
               trim_scale(l.ejection)::text,        trim_scale(l.srel)::text,
               l.produced::text, l.waste::text
           ], '|', '~') AS sample_text
    FROM public.br_tableting_log l
    JOIN public.manufacturing_order o USING (order_id)
    JOIN expected x ON x.batch_no = o.batch_no
    LEFT JOIN public.campaign c ON c.campaign_id = o.campaign_id
    LEFT JOIN public.product_standard ps ON ps.ps_id = o.ps_id
    LEFT JOIN public.product p ON p.product_id = ps.product_id
    LEFT JOIN public.batch_record br ON br.order_id = o.order_id
    LEFT JOIN public.br_step_equipment se
        ON (se.order_id, se.step_no, se.equipment_id) = (l.order_id, l.step_no, l.equipment_id)
    LEFT JOIN public.equipment eq ON eq.equipment_id = se.equipment_id
    LEFT JOIN public.br_step bs ON (bs.order_id, bs.step_no) = (se.order_id, se.step_no)
    LEFT JOIN public.mo_step s ON (s.order_id, s.step_no) = (bs.order_id, bs.step_no)
    LEFT JOIN public.process proc ON proc.process_id = s.process_id
),
stored AS (
    SELECT batch_no, count(*) AS db_rows,
           count(DISTINCT sample_seq) FILTER (WHERE sample_seq BETWEEN 1 AND csv_rows) AS found_seq,
           count(*) FILTER (WHERE NOT references_ok) AS reference_errors,
           encode(sha256(convert_to(
               string_agg(sample_text, E'\n' ORDER BY sample_seq, sample_text), 'UTF8'
           )), 'hex') AS db_sha256
    FROM observations
    GROUP BY batch_no
),
checks AS (
    SELECT batch_no, x.csv_rows, coalesce(s.db_rows, 0) AS db_rows,
           x.csv_rows - coalesce(s.found_seq, 0) AS missing_seq,
           coalesce(s.db_rows, 0) - coalesce(s.found_seq, 0) AS extra_rows,
           coalesce(s.reference_errors, 0) AS reference_errors,
           (SELECT count(*) FROM public.incident_report i JOIN public.manufacturing_order m USING (order_id)
            WHERE m.batch_no = x.batch_no) AS incident_count,
           x.csv_sha256 IS NOT DISTINCT FROM s.db_sha256 AS values_match
    FROM expected x LEFT JOIN stored s USING (batch_no)
    WHERE current_setting('powder_trace.batch') IN ('', x.incident_batch)
)
SELECT current_database() AS "DB",
       CASE WHEN grouping(batch_no) = 1 THEN '합계' ELSE batch_no END AS "배치",
       sum(csv_rows) AS "CSV 행", sum(db_rows) AS "DB 행",
       sum(missing_seq) AS "누락 순번", sum(extra_rows) AS "추가 행",
       sum(reference_errors) AS "기준정보 불일치 행",
       sum(incident_count) AS "발생보고서 수",
       CASE WHEN bool_and(values_match) THEN '일치' ELSE '불일치' END AS "원본값 대조",
       CASE WHEN bool_and(missing_seq = 0 AND extra_rows = 0 AND reference_errors = 0
                          AND values_match AND incident_count = 0) THEN 'PASS' ELSE 'FAIL' END AS "판정"
FROM checks
GROUP BY GROUPING SETS ((batch_no), ())
ORDER BY grouping(batch_no), batch_no;
DO $$
DECLARE
    checks refcursor := 'normal_checks';
    result record;
BEGIN
    LOOP
        FETCH checks INTO result;
        EXIT WHEN NOT FOUND;
        IF result."판정" IS DISTINCT FROM 'PASS' THEN
            RAISE EXCEPTION '정상 배치 % 검증 실패', result."배치";
        END IF;
    END LOOP;
END $$;
CLOSE normal_checks;
\endif

\if :wf_records
-- 기준값은 tests/csv/{13,17}_powder_trace.csv의 tableting 행에서 계산했다.
-- 각 배치의 관측 순번은 1부터 CSV 행 수까지 연속이다. 추가 행에는 중복 순번과 범위 밖 순번이 포함된다.
DECLARE powder_tableting_checks SCROLL CURSOR FOR
WITH expected AS (
    SELECT * FROM (VALUES
        ('717', '17', '144', 2546, '589ddace8385c6143426dcbcf4fc6583720d5e914ded567419ec47c8f76057c0',
                                   'c162f2d22f4ec41c43554bcbda888055a8d0b8be7a86d809593b0fb28e436d68'),
        ('851', '13', '920013', 2359, 'be3de9e06d8eb4edd7f47d03da8edeefdec2089ee9eaaeaf46585d98987b16ee',
                                      '31d72b1e8d9a2c71d41e504c49ce6f86f12066d946b0ee60519be1a96328eb4f')
    ) AS targets(batch_no, product_code, campaign_no, csv_rows, db_fields_sha256, csv_sha256)
    WHERE current_setting('powder_trace.batch') IN ('', batch_no)
),
observations AS (
    SELECT o.batch_no, false AS from_csv, l.sample_seq, x.csv_rows,
           (p.product_code = x.product_code AND c.campaign_no = x.campaign_no
            AND o.source_type = 'synthetic' AND br.record_id IS NOT NULL
            AND o.batch_size = 100000 AND o.batch_size_unit = '정'
            AND ps.standard_batch_size = 100000 AND ps.batch_size_unit = '정'
            AND s.step_no = 1 AND proc.process_name = '타정' AND s.yield_lower_limit = 95.0
            AND eq.equipment_name = '테스트 타정기'
            AND l.observed_at_precision = 'minute' AND l.tbl_cyl_height IS NULL
           ) IS TRUE AS references_ok,
           l.observed_at, ARRAY[l.tbl_speed, l.fom, l.main_comp, l.pre_comp, l.tbl_fill,
                                l.main_cyl_height, l.pre_cyl_height, l.stiffness, l.ejection, l.srel] AS measurements,
           l.produced, l.waste, NULL::integer AS chipping_reject_qty_interval
    FROM public.br_tableting_log l
    JOIN public.manufacturing_order o USING (order_id)
    JOIN expected x ON x.batch_no = o.batch_no
    LEFT JOIN public.campaign c ON c.campaign_id = o.campaign_id
    LEFT JOIN public.product_standard ps ON ps.ps_id = o.ps_id
    LEFT JOIN public.product p ON p.product_id = ps.product_id
    LEFT JOIN public.batch_record br ON br.order_id = o.order_id
    LEFT JOIN public.br_step_equipment se
        ON (se.order_id, se.step_no, se.equipment_id) = (l.order_id, l.step_no, l.equipment_id)
    LEFT JOIN public.equipment eq ON eq.equipment_id = se.equipment_id
    LEFT JOIN public.br_step bs ON (bs.order_id, bs.step_no) = (se.order_id, se.step_no)
    LEFT JOIN public.mo_step s ON (s.order_id, s.step_no) = (bs.order_id, bs.step_no)
    LEFT JOIN public.process proc ON proc.process_id = s.process_id
\if :wf_csv
    UNION ALL
    SELECT src.batch, true, src.sample_seq, x.csv_rows,
           ((src.file_code, src.code, src.campaign, src.role, src.source_type) =
            (x.product_code, x.product_code, x.campaign_no, 'incident', 'synthetic_container_response')) IS TRUE,
           to_timestamp(nullif(src.sample_time, 'NULL'), 'DDMMYYYY HH24:MI')::timestamp,
           src.measurements,
           src.produced, src.waste, src.chipping_reject_qty_interval
    FROM trace_source src JOIN expected x ON x.batch_no = src.batch WHERE src.record_type = 'tableting'
\endif
),
samples AS (
    -- 순번·시각·측정값 10개·누적 수량을 직렬화하고 CSV 행에는 구간별 깨짐 수량을 덧붙인다.
    -- NULL은 ~, 필드 구분은 |, 행 구분은 LF이며 숫자의 소수부 끝 0은 제거한다.
    SELECT batch_no, from_csv, sample_seq, csv_rows, references_ok,
           array_to_string(ARRAY[sample_seq::text, to_char(observed_at, 'YYYY-MM-DD"T"HH24:MI:SS.US')]
               || ARRAY(SELECT trim_scale(value)::text FROM unnest(measurements) AS m(value))
               || ARRAY[produced::text, waste::text]
               || CASE WHEN from_csv THEN ARRAY[chipping_reject_qty_interval::text] ELSE ARRAY[]::text[] END,
               '|', '~') AS sample_text
    FROM observations
),
stored AS (
    SELECT batch_no, from_csv, count(*) AS row_count,
           count(DISTINCT sample_seq) FILTER (WHERE sample_seq BETWEEN 1 AND csv_rows) AS found_seq,
           count(*) FILTER (WHERE NOT references_ok) AS reference_errors,
           encode(sha256(convert_to(
               string_agg(sample_text, E'\n' ORDER BY sample_seq, sample_text), 'UTF8'
           )), 'hex') AS digest
    FROM samples
    GROUP BY batch_no, from_csv
),
checks AS (
    SELECT x.batch_no, x.csv_rows, coalesce(db.row_count, 0) AS db_rows,
           x.csv_rows - coalesce(db.found_seq, 0) AS missing_seq,
           coalesce(db.row_count, 0) - coalesce(db.found_seq, 0) AS extra_rows,
           coalesce(db.reference_errors, 0)
\if :wf_csv
               + coalesce(csv.reference_errors, 0)
\endif
               AS reference_errors,
           (db.digest = x.db_fields_sha256
\if :wf_csv
            AND csv.digest = x.csv_sha256 AND csv.row_count = x.csv_rows AND csv.found_seq = x.csv_rows
\endif
           ) IS TRUE AS values_match
    FROM expected x LEFT JOIN stored db ON db.batch_no = x.batch_no AND NOT db.from_csv
\if :wf_csv
    LEFT JOIN stored csv ON csv.batch_no = x.batch_no AND csv.from_csv
\endif
)
SELECT current_database() AS "DB",
       CASE WHEN grouping(batch_no) = 1 THEN '합계' ELSE batch_no END AS "배치",
       sum(csv_rows) AS "CSV 행", sum(db_rows) AS "DB 행",
       sum(missing_seq) AS "누락 순번", sum(extra_rows) AS "추가 행",
       sum(reference_errors) AS "기준정보 불일치 행",
       CASE WHEN bool_and(values_match) THEN '일치' ELSE '불일치' END AS "원본값 대조",
       CASE WHEN bool_and(missing_seq = 0 AND extra_rows = 0 AND reference_errors = 0
                          AND values_match) THEN 'PASS' ELSE 'FAIL' END AS "판정"
FROM checks
GROUP BY GROUPING SETS ((batch_no), ())
ORDER BY grouping(batch_no), batch_no;

\if :wf_show_records
FETCH ALL FROM powder_tableting_checks;
MOVE ABSOLUTE 0 IN powder_tableting_checks;
\endif
DO $$
DECLARE
    checks refcursor := 'powder_tableting_checks';
    result record;
BEGIN
    LOOP
        FETCH checks INTO result;
        EXIT WHEN NOT FOUND;
        IF result."판정" IS DISTINCT FROM 'PASS' THEN
            RAISE EXCEPTION '배치 % 타정 기록이 원본 CSV 검증 기준과 다릅니다', result."배치";
        END IF;
    END LOOP;
END $$;
CLOSE powder_tableting_checks;
\endif

\if :wf_show_records
-- 각 배치에서 타정 속도가 처음 양수가 된 관측과 연결된 제조지시서·설비를 표시한다.
-- 제품 13의 수율 하한은 CSV의 승인값이고 제품 17의 수율 하한은 검증용 설정값이다.
SELECT DISTINCT ON (o.batch_no)
       o.batch_no AS "배치", o.batch_size AS "지시 수량(정)", s.yield_lower_limit AS "수율 하한(%)",
       eq.equipment_name AS "설비", l.sample_seq AS "관측 순번", l.observed_at AS "관측 시각",
       l.tbl_speed AS "타정 속도(정/h)", l.main_comp AS "본압축력(kN)",
       l.produced AS "누적 양품(정)", l.waste AS "누적 폐기(정)"
FROM public.br_tableting_log l
JOIN public.manufacturing_order o USING (order_id)
JOIN public.mo_step s USING (order_id, step_no)
JOIN public.equipment eq USING (equipment_id)
WHERE o.batch_no IN ('717', '851') AND l.tbl_speed > 0
ORDER BY o.batch_no, l.sample_seq, l.step_no, l.equipment_id;
\endif

\if :wf_install
-- SQL 전용 시연 객체는 도메인 테이블과 분리한다. 권한은 실행한 DB 역할을 따른다.
DO $$
BEGIN
    IF (SELECT atttypid FROM pg_attribute WHERE attrelid = 'public.rca_hypothesis'::regclass
        AND attname = 'score') IS DISTINCT FROM 'numeric'::regtype::oid
       OR (SELECT atttypid FROM pg_attribute WHERE attrelid = 'public.rca_five_why'::regclass
           AND attname = 'evidence') IS DISTINCT FROM 'jsonb'::regtype::oid THEN
        RAISE EXCEPTION 'RCA 열 타입이 data/schema.sql과 다릅니다'
            USING HINT = '기존 DB용 data/dump.sql의 RCA 타입 보정을 적용한 뒤 실행하세요.';
    END IF;
END $$;
CREATE SCHEMA IF NOT EXISTS powder_trace;

-- 원본으로 실제 계산한 시각과 분자·분모를 보관한다. RCA Agent 실행 표는 LangGraph 전용이다.
CREATE TABLE IF NOT EXISTS powder_trace.rca_calculation (
    rca_id integer PRIMARY KEY REFERENCES public.rca_report ON DELETE CASCADE,
    calculated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    comparison_id text NOT NULL,
    open_chipped integer NOT NULL, open_examined integer NOT NULL CHECK (open_examined > 0),
    closed_chipped integer NOT NULL, closed_examined integer NOT NULL CHECK (closed_examined > 0),
    open_feed_moisture_pct numeric NOT NULL, closed_feed_moisture_pct numeric NOT NULL,
    open_rate_pct numeric GENERATED ALWAYS AS (round(100.0 * open_chipped / open_examined, 4)) STORED,
    closed_rate_pct numeric GENERATED ALWAYS AS (round(100.0 * closed_chipped / closed_examined, 4)) STORED,
    CHECK (open_chipped BETWEEN 0 AND open_examined), CHECK (closed_chipped BETWEEN 0 AND closed_examined)
);

CREATE OR REPLACE VIEW powder_trace.notifications AS
SELECT n.notification_id, n.recipient_id, n.title, n.summary, n.created_at, n.read_at, n.dismissed_at,
       o.batch_no, o.order_id, p.product_code, i.incident_id, i.incident_no, i.status, r.rca_id, r.rca_no,
       c.capa_id, c.capa_no
FROM public.notification n
JOIN public.manufacturing_order o USING (order_id)
JOIN public.product_standard ps USING (ps_id)
JOIN public.product p USING (product_id)
JOIN public.campaign camp USING (campaign_id)
JOIN public.incident_report i ON i.order_id = n.order_id AND i.incident_no = 'INC-SIM-' || o.batch_no
LEFT JOIN public.rca_report r USING (incident_id)
LEFT JOIN public.capa_plan c ON c.rca_id = r.rca_id
WHERE (o.batch_no, p.product_code, camp.campaign_no) IN (('717','17','144'), ('851','13','920013'))
  AND o.source_type = 'synthetic' AND n.notification_type = i.incident_type
  AND strpos(n.summary, '[' || i.incident_no || ']') > 0;

-- data/schema.sql의 incident_report.disposition 값과 같은 목록을 제출·승인·검증에 사용한다.
CREATE OR REPLACE FUNCTION powder_trace.is_valid_disposition(value text)
RETURNS boolean LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
RETURN value = ANY (:'allowed_dispositions'::text[]);

-- 시스템 초안에 없는 보고자·부서·초기 조치·처분은 보고자가 제출한 값으로 채운다.
CREATE OR REPLACE FUNCTION powder_trace.submit_incident(p_id integer, p_reporter integer, p_fields jsonb)
RETURNS integer LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
    i public.incident_report%ROWTYPE;
    department_name text := nullif(btrim(p_fields->>'department'), '');
    initial_step text := nullif(btrim(p_fields->>'initial_action'), '');
    initial_start timestamp := (p_fields->>'initial_action_from')::timestamptz AT TIME ZONE 'UTC';
    initial_actor integer := (p_fields->>'initial_action_person_id')::integer;
    disposition_name text := nullif(btrim(p_fields->>'disposition'), '');
    disposition_comment text := p_fields->>'disposition_note';
    submitted_at timestamp;
BEGIN
    SELECT doc.* INTO STRICT i FROM powder_trace.notifications n
    JOIN public.incident_report doc ON doc.incident_id = n.incident_id
    WHERE n.notification_id = p_id FOR UPDATE OF doc;
    IF jsonb_typeof(p_fields) IS DISTINCT FROM 'object'
       OR p_fields - ARRAY['department','initial_action','initial_action_from','initial_action_person_id',
                           'disposition','disposition_note'] <> '{}'::jsonb
       OR department_name IS NULL OR initial_step IS NULL OR initial_start IS NULL OR disposition_name IS NULL
       OR NOT EXISTS (SELECT FROM public.people WHERE person_id = p_reporter)
       OR NOT EXISTS (SELECT FROM public.people WHERE person_id = initial_actor) THEN
        RAISE EXCEPTION '보고자, 부서, 초기 조치 내용·시작 일시·담당자, 처분을 확인하세요';
    END IF;
    IF NOT powder_trace.is_valid_disposition(disposition_name) THEN
        RAISE EXCEPTION '발생보고서 %의 허용되지 않은 처분값 (%)', i.incident_no, disposition_name;
    END IF;
    IF i.reported_at IS NOT NULL AND (i.reporter_id,i.department,i.initial_action,i.initial_action_from,
          i.initial_action_person_id,i.disposition,i.disposition_note) IS NOT DISTINCT FROM
          (p_reporter,department_name,initial_step,initial_start,initial_actor,disposition_name,disposition_comment) THEN
        RETURN i.incident_id;
    END IF;
    IF i.status NOT IN ('발생보고서 작성 중','발생보고서 확인 중') OR i.approved_at IS NOT NULL
       OR i.approver_id IS NOT NULL OR (i.reporter_id IS NOT NULL AND i.reporter_id <> p_reporter) THEN
        RAISE EXCEPTION '발생보고서 %의 제출 상태 또는 보고자가 다릅니다', i.incident_no;
    END IF;
    submitted_at := clock_timestamp();
    UPDATE public.incident_report SET department = department_name, reporter_id = p_reporter,
           reported_at = coalesce(reported_at, submitted_at), initial_action = initial_step,
           initial_action_from = initial_start, initial_action_person_id = initial_actor,
           disposition = disposition_name, disposition_note = disposition_comment,
           status = '발생보고서 확인 중', updated_at = submitted_at WHERE incident_id = i.incident_id;
    RETURN i.incident_id;
END $$;

CREATE OR REPLACE FUNCTION powder_trace.review_notification(p_id integer, p_actor integer, p_approve boolean)
RETURNS integer LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
    incident public.incident_report%ROWTYPE;
    reviewed_at timestamp;
BEGIN
    SELECT i.* INTO STRICT incident FROM powder_trace.notifications x
    JOIN public.notification n ON n.notification_id = x.notification_id
    JOIN public.incident_report i ON i.incident_id = x.incident_id
    JOIN public.people person ON person.person_id = n.recipient_id
    WHERE x.notification_id = p_id AND n.recipient_id = p_actor AND person.role = '확인자'
    FOR UPDATE OF i, n;
    reviewed_at := clock_timestamp();
    IF p_approve THEN
        IF (incident.disposition IS NOT NULL OR incident.approved_at IS NOT NULL OR incident.approver_id IS NOT NULL)
           AND powder_trace.is_valid_disposition(incident.disposition) IS NOT TRUE THEN
            RAISE EXCEPTION '발생보고서 %의 허용되지 않은 처분값 (%)', incident.incident_no, incident.disposition;
        END IF;
        IF incident.approved_at IS NOT NULL OR incident.approver_id IS NOT NULL THEN
            IF incident.approved_at IS NULL OR incident.approver_id IS DISTINCT FROM p_actor THEN
                RAISE EXCEPTION '발생보고서 %의 기존 승인 기록 충돌', incident.incident_no;
            END IF;
        ELSIF incident.status IN ('발생보고서 작성 중', '발생보고서 확인 중') THEN
            IF incident.status <> '발생보고서 확인 중' OR incident.reported_at IS NULL OR incident.reporter_id IS NULL
               OR nullif(btrim(incident.department),'') IS NULL OR nullif(btrim(incident.initial_action),'') IS NULL
               OR incident.initial_action_from IS NULL OR incident.initial_action_person_id IS NULL
               OR nullif(btrim(incident.disposition),'') IS NULL THEN
                RAISE EXCEPTION '승인 전에 발생보고서 필수 항목을 submit으로 제출하세요';
            END IF;
            UPDATE public.incident_report SET approved_at = reviewed_at, approver_id = p_actor,
                   status = 'RCA 진행 중', updated_at = reviewed_at
            WHERE incident_id = incident.incident_id;
        ELSE
            RAISE EXCEPTION '% 상태인 %의 과거 승인을 소급할 수 없습니다', incident.status, incident.incident_no;
        END IF;
    END IF;
    UPDATE public.notification SET read_at = reviewed_at WHERE notification_id = p_id AND read_at IS NULL;
    RETURN incident.incident_id;
EXCEPTION WHEN no_data_found THEN
    RAISE EXCEPTION '알림 % 또는 지정 확인자 %의 연결을 찾을 수 없습니다', p_id, p_actor;
END $$;

-- 어느 단계에서 열어도 현재 저장된 문서를 반환한다. 아직 생성되지 않은 보고서는 NULL이다.
CREATE OR REPLACE VIEW powder_trace.reports AS
SELECT x.notification_id, x.batch_no, x.incident_no, x.status, x.rca_no, x.capa_no,
       to_jsonb(n) AS notification, to_jsonb(i) AS incident,
       CASE WHEN r.rca_id IS NOT NULL THEN jsonb_build_object(
           'report', to_jsonb(r), 'calculation', to_jsonb(calc),
           'open_minus_closed_pp', calc.open_rate_pct - calc.closed_rate_pct,
           'evidence', (SELECT jsonb_agg(to_jsonb(d) ORDER BY d.factor_order, d.data_source_id)
                        FROM public.rca_data_source d WHERE d.rca_id = r.rca_id),
           'hypotheses', (SELECT jsonb_agg(to_jsonb(h) ORDER BY h.priority, h.hypothesis_id)
                          FROM public.rca_hypothesis h WHERE h.rca_id = r.rca_id),
           'causes', (SELECT jsonb_agg(to_jsonb(k) ORDER BY k.cause_no) FROM public.rca_root_cause k
                      WHERE k.rca_id = r.rca_id),
           'five_why', COALESCE((SELECT jsonb_agg(to_jsonb(w) ORDER BY w.hypothesis_id, w.why_seq)
                                 FROM public.rca_five_why w WHERE w.rca_id = r.rca_id), '[]'::jsonb)
       ) END AS rca_report,
       CASE WHEN c.capa_id IS NOT NULL THEN jsonb_build_object(
           'plan', to_jsonb(c),
           'actions', (SELECT jsonb_agg(to_jsonb(a) || jsonb_build_object('evaluation_batches', (
                          SELECT jsonb_agg(jsonb_build_object('batch_no', o.batch_no, 'step_no', e.step_no)
                                           ORDER BY o.batch_no, e.step_no)
                          FROM public.capa_eval_batch e JOIN public.manufacturing_order o USING (order_id)
                          WHERE (e.rca_id, e.cause_no, e.action_type) = (a.rca_id, a.cause_no, a.action_type)
                      )) ORDER BY a.cause_no, a.action_type)
                      FROM public.capa_action a WHERE a.rca_id = c.rca_id)
       ) END AS capa_report
FROM powder_trace.notifications x
JOIN public.notification n USING (notification_id)
JOIN public.incident_report i ON i.incident_id = x.incident_id
LEFT JOIN public.rca_report r ON r.rca_id = x.rca_id
LEFT JOIN powder_trace.rca_calculation calc ON calc.rca_id = r.rca_id
LEFT JOIN public.capa_plan c ON c.capa_id = x.capa_id;
\endif

\if :wf_process
CREATE TEMP TABLE trace_steps ON COMMIT DROP AS
    SELECT o.batch_no, o.order_id, p.product_code, c.campaign_no, m.step_no, se.equipment_id,
           m.yield_lower_limit, m.yield_upper_limit, s.yield_pct, s.operator_id, s.verifier_id
    FROM public.manufacturing_order o
    JOIN public.product_standard ps USING (ps_id)
    JOIN public.product p USING (product_id)
    JOIN public.campaign c USING (campaign_id)
    JOIN public.mo_step m USING (order_id)
    JOIN public.process pr USING (process_id)
    JOIN public.br_step s USING (order_id, step_no)
    JOIN public.br_step_equipment se USING (order_id, step_no)
    WHERE o.batch_no IN ('717', '718', '851', '852')
      AND o.source_type = 'synthetic' AND pr.process_name = '타정';

-- 공정에 지정된 사람이 우선이다. 미지정 시 해당 역할이 정확히 1명이어야 한다.
CREATE OR REPLACE FUNCTION pg_temp.powder_assignee(required_role text, recorded_id integer)
RETURNS TABLE (person_id integer) LANGUAGE sql STABLE AS $$
    SELECT min(p.person_id) FROM public.people p
    WHERE p.role = required_role AND (recorded_id IS NULL OR p.person_id = recorded_id)
    HAVING count(*) = 1
$$;

-- 준비·시드·RCA·CAPA와 단계별 시험이 같은 문서 생성 로직을 호출한다.
CREATE PROCEDURE pg_temp.write_drafts(operation text, selected_notice integer, selected_batch text)
LANGUAGE plpgsql AS $drafts$
DECLARE
    t record;
    s trace_steps%ROWTYPE;
    follow_step trace_steps%ROWTYPE;
    prod trace_source%ROWTYPE;
    follow_prod trace_source%ROWTYPE;
    trial record;
    obs record;
    follow_start timestamp;
    plan_date date;
    action_due date;
    verifier integer;
    operator_person integer;
    incident public.incident_report%ROWTYPE;
    notice public.notification%ROWTYPE;
    rca integer;
    hypothesis integer;
    capa integer;
    active_batch text;
    new_incident boolean;
    new_calculation boolean;
    calc powder_trace.rca_calculation%ROWTYPE;
    why record;
    observation_ref jsonb;
    trial_ref jsonb;
    inc_no text;
    comparison text;
    observed text;
    open_result text;
    closed_result text;
    candidate constant text := '합성 비교시험은 타정 전 분말의 개방 취급을 정제 깨짐의 원인 후보로 지지한다.';
    stage text;
BEGIN
    FOR t IN SELECT * FROM (VALUES ('717', '17', '144', '718'), ('851', '13', '920013', '852'))
        AS targets(batch, code, campaign, follow_batch)
        WHERE selected_batch IS NULL OR targets.batch = selected_batch ORDER BY targets.batch
    LOOP
        active_batch := t.batch;
        stage := '사건·후속 배치의 제품, 캠페인, 타정 공정 및 설비 매핑';
        SELECT * INTO STRICT s FROM trace_steps WHERE batch_no = t.batch;
        SELECT * INTO STRICT follow_step FROM trace_steps WHERE batch_no = t.follow_batch;
        IF (s.product_code, s.campaign_no) IS DISTINCT FROM (t.code, t.campaign)
           OR (follow_step.product_code, follow_step.campaign_no) IS DISTINCT FROM (t.code, t.campaign) THEN
            RAISE EXCEPTION '제조지시서의 제품 또는 캠페인 불일치 (후속 %)', t.follow_batch;
        END IF;
        SELECT min(observed_at) INTO follow_start FROM br_tableting_log
        WHERE (order_id, step_no, equipment_id) = (follow_step.order_id, follow_step.step_no, follow_step.equipment_id);

        stage := 'CSV production 원본 매핑';
        SELECT * INTO STRICT prod FROM trace_source WHERE batch = t.batch AND record_type = 'production';
        SELECT * INTO STRICT follow_prod FROM trace_source WHERE batch = t.follow_batch AND record_type = 'production';
        IF (prod.file_code, prod.code, prod.campaign, prod.source_type, prod.role, prod.handling)
               IS DISTINCT FROM (t.code, t.code, t.campaign, 'synthetic', 'incident', 'open')
           OR (follow_prod.file_code, follow_prod.code, follow_prod.campaign, follow_prod.source_type, follow_prod.role, follow_prod.handling)
               IS DISTINCT FROM (t.code, t.code, t.campaign, 'synthetic', 'follow_up', 'closed')
           OR (prod.open_min > 0 AND prod.feed_moisture_pct BETWEEN 0 AND 100) IS NOT TRUE
           OR nullif(prod.container_id, 'NULL') IS NULL
           OR (t.code = '13' AND prod.approved_yield_lower_pct IS DISTINCT FROM s.yield_lower_limit) THEN
            RAISE EXCEPTION '제품·캠페인·역할·투입 기록 또는 수율 기준 불일치';
        END IF;

        stage := '제품별 개방·밀폐 비교시험';
        SELECT min(comparison_id) AS id,
               max(trial_chipped) FILTER (WHERE handling = 'open') AS open_chipped,
               max(trial_examined) FILTER (WHERE handling = 'open') AS open_examined,
               max(feed_moisture_pct) FILTER (WHERE handling = 'open') AS open_moisture,
               max(trial_chipped) FILTER (WHERE handling = 'closed') AS closed_chipped,
               max(trial_examined) FILTER (WHERE handling = 'closed') AS closed_examined,
               max(feed_moisture_pct) FILTER (WHERE handling = 'closed') AS closed_moisture,
               max(to_timestamp(nullif(sample_time, 'NULL'), 'DDMMYYYY HH24:MI')::timestamp) AS tested_at
        INTO STRICT trial
        FROM trace_source WHERE file_code = t.code AND record_type = 'trial'
        HAVING count(*) = 2 AND count(*) FILTER (WHERE handling = 'open') = 1
           AND count(*) FILTER (WHERE handling = 'closed') = 1
           AND bool_and((code = t.code AND campaign = t.campaign AND role = 'paired_trial'
               AND source_type = 'synthetic' AND comparison_id = 'P' || t.code || '-OPEN-CLOSED-01'
               AND trial_examined > 0 AND trial_chipped BETWEEN 0 AND trial_examined
               AND trial_examined = trunc(trial_examined) AND trial_chipped = trunc(trial_chipped)
               AND feed_moisture_pct BETWEEN 0 AND 100) IS TRUE);
        IF trial.open_chipped * trial.closed_examined <= trial.closed_chipped * trial.open_examined THEN
            RAISE EXCEPTION '개방 조건에서 깨짐 비율이 더 크다는 원인 후보를 지지하지 않음';
        END IF;
        open_result := format('개방 %s/%s정 · 투입 전 수분 %s%%', trim_scale(trial.open_chipped),
                              trim_scale(trial.open_examined), trim_scale(trial.open_moisture));
        closed_result := format('밀폐 %s/%s정 · 투입 전 수분 %s%%', trim_scale(trial.closed_chipped),
                                trim_scale(trial.closed_examined), trim_scale(trial.closed_moisture));
        comparison := format('%s_powder_trace.csv · %s (깨짐/검사) · %s, %s',
                             t.code, trial.id, open_result, closed_result);

        stage := 'CSV 구간별 깨짐과 DB 타정 관측 대조';
        SELECT count(*) AS samples, sum(x.chipping_reject_qty_interval) AS chipped,
               max(l.ejection) AS peak, max(l.observed_at) AS last_at,
               min(l.observed_at) FILTER (WHERE x.chipping_reject_qty_interval > 0) AS first_chip,
               max(l.observed_at) FILTER (WHERE x.chipping_reject_qty_interval > 0) AS last_chip
        INTO STRICT obs
        FROM (SELECT * FROM trace_source WHERE batch = t.batch AND record_type = 'tableting') x
        FULL JOIN (SELECT * FROM br_tableting_log
                   WHERE (order_id, step_no, equipment_id) = (s.order_id, s.step_no, s.equipment_id)) l
            USING (sample_seq)
        HAVING count(*) > 0 AND count(*) = count(DISTINCT x.sample_seq)
           AND bool_and((x.file_code = t.code AND x.code = t.code AND x.campaign = t.campaign
               AND x.role = 'incident' AND x.chipping_reject_qty_interval >= 0
               AND x.sample_time = to_char(l.observed_at, 'DDMMYYYY HH24:MI')
               AND (x.ejection, x.produced, x.waste) IS NOT DISTINCT FROM (l.ejection, l.produced, l.waste)) IS TRUE);
        IF obs.first_chip IS NULL OR obs.peak IS NULL OR follow_start IS NULL
           OR follow_start < obs.last_at THEN
            RAISE EXCEPTION '깨짐 관측, 배출력 또는 후속 평가 배치 시각 불일치';
        END IF;
        observed := format('배치 %s 타정 관측 %s건, CSV 구간별 깨짐 합계 %s정, 최대 배출력 %s N. '
                           '투입 기록의 용기 %s는 개방 %s분, 투입 전 수분 %s%%.',
                           t.batch, obs.samples, obs.chipped, trim_scale(obs.peak),
                           prod.container_id, trim_scale(prod.open_min), trim_scale(prod.feed_moisture_pct));
        plan_date := greatest(obs.last_at, trial.tested_at)::date;
        -- 초안 기한은 계획 작성일과 후속 타정 시작일 중 늦은 날이다.
        action_due := greatest(plan_date, follow_start::date);

        stage := '초안 확인자 배정';
        SELECT person_id INTO STRICT verifier FROM pg_temp.powder_assignee('확인자', s.verifier_id);
        stage := '초안 작업자 배정';
        SELECT person_id INTO STRICT operator_person FROM pg_temp.powder_assignee('작업자', s.operator_id);

        stage := '알림과 발생보고서 연결';
        inc_no := 'INC-SIM-' || t.batch;
        SELECT * INTO incident FROM public.incident_report WHERE incident_no = inc_no FOR UPDATE;
        new_incident := NOT FOUND;
        IF new_incident THEN
            IF operation NOT IN ('prepare','seed')
               OR EXISTS (SELECT FROM incident_report WHERE order_id = s.order_id)
               OR EXISTS (SELECT FROM notification WHERE order_id = s.order_id AND recipient_id = verifier
                          AND notification_type = '수율 일탈' AND strpos(summary, '[' || inc_no || ']') > 0)
               OR EXISTS (SELECT FROM rca_report WHERE rca_no = 'RCA-SIM-' || t.batch)
               OR EXISTS (SELECT FROM capa_plan WHERE capa_no = 'CAPA-SIM-' || t.batch) THEN
                RAISE EXCEPTION '알림·발생보고서 또는 RCA·CAPA 문서번호 충돌';
            END IF;
            INSERT INTO incident_report (incident_no, incident_type, occurred_from, occurred_to, discovered_at,
                compare_batch_count, process_boundary, yield_calc_basis, yield_lower_limit, yield_upper_limit,
                occurrence_detail, initial_assessment, order_id, step_no, equipment_id, status)
            VALUES (inc_no, '수율 일탈', obs.first_chip, obs.last_chip, obs.first_chip, 0,
                '분말 투입부터 타정 종료까지의 정제 수량', 'COUNT', s.yield_lower_limit, s.yield_upper_limit,
                observed, '합성 시나리오에서 일탈로 분류했다. ' ||
                    CASE WHEN s.yield_pct IS NULL THEN '공정 수율 측정값이 없어 수율 기준 판정은 보류한다.'
                         ELSE format('타정 공정의 기록 수율은 %s%%다.', trim_scale(s.yield_pct)) END,
                s.order_id, s.step_no, s.equipment_id,
                CASE WHEN operation = 'seed' THEN 'CAPA 보고서 작성 중' ELSE '발생보고서 작성 중' END)
            RETURNING * INTO incident;
            INSERT INTO notification (notification_type, title, summary, created_at, recipient_id, order_id)
            VALUES ('수율 일탈', format('배치 %s 타정 중 정제 깨짐 관측', t.batch),
                format('[%s] 합성 일탈 시나리오 · 타정 중 정제 깨짐 첫 관측', inc_no),
                obs.first_chip, verifier, s.order_id);
        ELSE
            SELECT * INTO STRICT notice FROM notification
            WHERE order_id = s.order_id AND recipient_id = verifier
              AND notification_type = incident.incident_type AND strpos(summary, '[' || inc_no || ']') > 0;
            IF (incident.order_id, incident.step_no, incident.equipment_id, incident.occurrence_detail)
                    IS DISTINCT FROM (s.order_id, s.step_no, s.equipment_id, observed)
               OR (incident.occurred_from, incident.occurred_to, incident.discovered_at)
                    IS DISTINCT FROM (obs.first_chip, obs.last_chip, obs.first_chip)
               OR (notice.order_id, notice.recipient_id, notice.created_at, notice.notification_type)
                    IS DISTINCT FROM (s.order_id, verifier, obs.first_chip, incident.incident_type)
               OR strpos(notice.summary, '[' || inc_no || ']') = 0
               OR (selected_batch IS NOT NULL AND notice.notification_id <> selected_notice)
               OR (SELECT count(*) FROM incident_report WHERE order_id = s.order_id) <> 1 THEN
                RAISE EXCEPTION '기존 %의 알림·관측·담당자 충돌', inc_no;
            END IF;
        END IF;
        IF operation = 'prepare' THEN CONTINUE; END IF;
        IF (incident.reported_at IS NOT NULL OR incident.approved_at IS NOT NULL OR incident.disposition IS NOT NULL)
           AND powder_trace.is_valid_disposition(incident.disposition) IS NOT TRUE THEN
            RAISE EXCEPTION '발생보고서 %의 허용되지 않은 처분값 (%)', inc_no, incident.disposition;
        END IF;

        stage := 'RCA 원인 후보와 근거';
        SELECT rca_id INTO rca FROM rca_report WHERE incident_id = incident.incident_id FOR UPDATE;
        IF EXISTS (SELECT FROM rca_agent_run WHERE incident_id = incident.incident_id AND status = 'running') THEN
            RAISE EXCEPTION 'RCA Agent가 분석 중입니다';
        END IF;
        IF rca IS NULL THEN
            IF operation = 'capa' THEN RAISE EXCEPTION 'rca 단계를 먼저 실행하세요'; END IF;
            IF operation = 'seed' AND NOT new_incident THEN RAISE EXCEPTION '기존 사건의 RCA 누락'; END IF;
            IF operation = 'rca' AND (incident.status <> 'RCA 진행 중' OR incident.approved_at IS NULL
                                      OR incident.approver_id IS DISTINCT FROM verifier) THEN
                RAISE EXCEPTION '확인자의 발생보고서 승인이 필요합니다';
            END IF;
            INSERT INTO rca_report (rca_no, incident_id, investigator_id, started_at, investigation_scope,
                observed_problem, evidence_ref, limitations)
            VALUES ('RCA-SIM-' || t.batch, incident.incident_id, verifier,
                CASE WHEN operation = 'seed' THEN obs.last_at ELSE clock_timestamp()::timestamp END,
                '타정 관측 및 동일 제품의 합성 개방·밀폐 비교시험',
                observed, comparison, '합성 시험에서 확인한 관계다. 실제 현장 인과관계와 공정 수율은 추가 확인이 필요하다.')
            RETURNING rca_id INTO rca;
            INSERT INTO rca_hypothesis (rca_id, hypothesis_code, hypothesis_text, category_6m, title, review_status, priority, rationale)
            VALUES (rca, 'H1', candidate, '방법', '분말 개방 취급과 정제 깨짐', '채택', 1, comparison)
            RETURNING hypothesis_id INTO hypothesis;
            INSERT INTO rca_root_cause (rca_id, cause_no, hypothesis_id, category_6m, cause_desc, adoption_evidence)
            VALUES (rca, 1, hypothesis, '방법', candidate, comparison);
            INSERT INTO rca_data_source (rca_id, source_system, data_item, data_detail, current_value, usual_value,
                                         category_6m, factor_order, related_causes)
            VALUES (rca, '기타', '개방·밀폐 비교시험', comparison, open_result, closed_result, '방법', 1, 'R1'),
                   (rca, '기타', '배치 타정 관측', observed, format('구간별 깨짐 합계 %s정', obs.chipped), NULL, '방법', 2, 'R1');
        ELSE
            -- 시드 또는 앞선 SQL 실행의 R1과 두 출처만 재사용한다.
            SELECT h.hypothesis_id INTO STRICT hypothesis FROM rca_report r
            JOIN rca_root_cause k ON k.rca_id = r.rca_id AND k.cause_no = 1
            JOIN rca_hypothesis h ON (h.rca_id, h.hypothesis_id) = (k.rca_id, k.hypothesis_id)
            JOIN rca_data_source d ON d.rca_id = r.rca_id AND d.source_system = '기타' AND d.data_item = '개방·밀폐 비교시험'
            JOIN rca_data_source b ON b.rca_id = r.rca_id AND b.source_system = '기타' AND b.data_item = '배치 타정 관측'
            WHERE r.rca_id = rca AND r.rca_no = 'RCA-SIM-' || t.batch AND r.investigator_id = verifier
              AND ((incident.approved_at IS NULL AND r.started_at = obs.last_at)
                   OR (incident.approved_at IS NOT NULL AND r.started_at >= incident.approved_at))
              AND r.observed_problem = observed AND r.evidence_ref = comparison
              AND k.cause_desc = candidate AND k.adoption_evidence = comparison AND h.hypothesis_code = 'H1'
              AND h.hypothesis_text = candidate AND h.rationale = comparison
              AND (d.data_detail, d.current_value, d.usual_value) = (comparison, open_result, closed_result)
              AND b.data_detail = observed;
        END IF;

        stage := 'SQL 비교시험 계산과 5 Why';
        IF NOT (operation = 'seed' AND new_incident)
           AND (incident.approved_at IS NULL OR incident.approver_id IS DISTINCT FROM verifier)
           AND NOT (incident.approved_at IS NULL AND incident.approver_id IS NULL
                    AND incident.status = 'CAPA 보고서 작성 중' AND EXISTS (
                        SELECT FROM capa_plan WHERE rca_id = rca AND capa_no = 'CAPA-SIM-' || t.batch
                          AND owner_id = verifier)) THEN
            RAISE EXCEPTION '확인자의 발생보고서 승인이 필요합니다';
        END IF;
        SELECT * INTO calc FROM powder_trace.rca_calculation WHERE rca_id = rca;
        new_calculation := NOT FOUND;
        IF new_calculation THEN
            IF operation = 'capa' THEN RAISE EXCEPTION 'SQL rca 단계를 먼저 실행하세요'; END IF;
            IF EXISTS (SELECT FROM rca_five_why WHERE rca_id = rca) THEN
                RAISE EXCEPTION '기존 5 Why와 SQL 분석이 충돌합니다';
            END IF;
            INSERT INTO powder_trace.rca_calculation (rca_id, comparison_id, open_chipped, open_examined,
                closed_chipped, closed_examined, open_feed_moisture_pct, closed_feed_moisture_pct)
            VALUES (rca, trial.id, trial.open_chipped, trial.open_examined, trial.closed_chipped,
                    trial.closed_examined, trial.open_moisture, trial.closed_moisture)
            RETURNING * INTO calc;
        ELSIF (calc.comparison_id, calc.open_chipped, calc.open_examined, calc.closed_chipped, calc.closed_examined,
               calc.open_feed_moisture_pct, calc.closed_feed_moisture_pct) IS DISTINCT FROM
              (trial.id, trial.open_chipped, trial.open_examined, trial.closed_chipped, trial.closed_examined,
               trial.open_moisture, trial.closed_moisture) THEN
            RAISE EXCEPTION '저장된 SQL 분석과 비교시험 원본이 다릅니다';
        END IF;
        observation_ref := jsonb_build_array(jsonb_build_object('kind','record','summary',observed,
            'batches',jsonb_build_array(t.batch)));
        trial_ref := jsonb_build_array(jsonb_build_object('kind','document','summary',comparison,
            'ref',jsonb_build_object('kind','document','label','합성 개방·밀폐 비교시험',
                                     'ref',t.code || '_powder_trace.csv#' || trial.id)));
        FOR why IN SELECT * FROM (VALUES
            (1, '왜 이 타정 배치를 조사하는가?', observed, '확인', observation_ref),
            (2, '왜 분말의 개방 취급을 검토하는가?',
             format('용기 %s의 투입 기록에 개방 %s분과 투입 전 수분 %s%%가 함께 기록됐다.',
                    prod.container_id, trim_scale(prod.open_min), trim_scale(prod.feed_moisture_pct)), '확인', observation_ref),
            (3, '개방 취급 가설을 어떤 비교가 지지하는가?',
             format('합성 시험의 깨짐 비율은 개방 %s%%, 밀폐 %s%%로 차이는 %s%%p였다.',
                    trim_scale(calc.open_rate_pct), trim_scale(calc.closed_rate_pct),
                    trim_scale(calc.open_rate_pct - calc.closed_rate_pct)), '확인', trial_ref),
            (4, '왜 투입 전 수분을 추가로 조사하는가?',
             format('비교시험에서 개방 %s%%, 밀폐 %s%%였다. 수분이 깨짐에 기여했는지는 별도 확인이 필요하다.',
                    trim_scale(trial.open_moisture), trim_scale(trial.closed_moisture)), '추정', trial_ref),
            (5, '왜 해당 용기를 개방 상태로 취급했는가?',
             '개방을 선택한 사유는 원본에 기록되지 않았다. 당시 작업 절차와 작업자 기록의 확인이 필요하다.',
             '추정', '[]'::jsonb)
        ) AS steps(seq, question, answer, confirmation, evidence)
        LOOP
            IF new_calculation THEN
                INSERT INTO rca_five_why (hypothesis_id, rca_id, why_seq, question, answer, confirmation, evidence)
                VALUES (hypothesis, rca, why.seq, why.question, why.answer, why.confirmation, why.evidence);
            ELSIF NOT EXISTS (SELECT FROM rca_five_why w WHERE w.rca_id = rca AND w.hypothesis_id = hypothesis
                AND (w.why_seq,w.question,w.answer,w.confirmation,w.evidence)
                  = (why.seq,why.question,why.answer,why.confirmation,why.evidence)) THEN
                RAISE EXCEPTION 'R1의 기존 5 Why %단계가 원본 계산과 다릅니다', why.seq;
            END IF;
        END LOOP;
        IF operation = 'rca' THEN
            UPDATE incident_report SET status = 'RCA 보고서 작성 중', updated_at = clock_timestamp()
            WHERE incident_id = incident.incident_id AND status = 'RCA 진행 중';
            CONTINUE;
        END IF;

        stage := 'CAPA 계획·조치·후속 평가 배치 연결';
        SELECT capa_id INTO capa FROM capa_plan WHERE rca_id = rca FOR UPDATE;
        IF capa IS NULL THEN
            IF (operation = 'seed' AND NOT new_incident)
               OR (operation = 'capa' AND (incident.status <> 'RCA 보고서 작성 중' OR incident.approved_at IS NULL
                                           OR incident.approver_id IS DISTINCT FROM verifier))
               OR EXISTS (SELECT FROM capa_action WHERE rca_id = rca) THEN
                RAISE EXCEPTION 'CAPA 생성 선행 단계 또는 기존 조치 충돌';
            END IF;
            IF operation = 'capa' THEN
                plan_date := clock_timestamp()::date;
                action_due := greatest(plan_date, follow_start::date);
            END IF;
            INSERT INTO capa_plan (capa_no, plan_version, written_date, rca_id, owner_id)
            VALUES ('CAPA-SIM-' || t.batch, 'v1.0', plan_date, rca, verifier);
            INSERT INTO capa_action (rca_id, cause_no, action_type, risk_desc, action_desc, scope, department,
                due_date, eval_metric, eval_scope, eval_period, acceptance_criteria, status, assignee_id)
            SELECT rca, 1, a.kind, candidate, a.description, format('제품 %s 타정 전 분말 취급', t.code),
                   '부서 배정 대기', action_due, a.metric, format('배치 %s의 타정 투입 기록', t.follow_batch),
                   '후속 배치의 용기별 투입 시점', a.criterion, '미착수', a.assignee
            FROM (VALUES
                ('시정조치', '타정 투입 전까지 분말 용기를 밀폐 취급한다.', '밀폐 취급 이력 및 정제 깨짐 비율',
                 '모든 용기의 밀폐 취급 이력을 확인하고 개방 비교시험 대비 깨짐 비율 감소를 확인한다.', operator_person),
                ('예방조치', '용기별 개방시간과 투입 전 수분을 기록한다.', '두 항목의 기록 완결성',
                 '모든 투입 건에 개방시간과 투입 전 수분이 기록되어 있다.', verifier)
            ) AS a(kind, description, metric, criterion, assignee);
            INSERT INTO capa_eval_batch (rca_id, cause_no, action_type, order_id, step_no)
            SELECT rca_id, cause_no, action_type, follow_step.order_id, follow_step.step_no
            FROM capa_action WHERE rca_id = rca AND cause_no = 1;
            UPDATE incident_report SET status = 'CAPA 보고서 작성 중', updated_at = clock_timestamp()
            WHERE incident_id = incident.incident_id AND status = 'RCA 보고서 작성 중';
        ELSE
            PERFORM 1 FROM capa_plan c
            JOIN capa_action a ON a.rca_id = c.rca_id AND a.action_type = '시정조치'
            JOIN capa_action b ON b.rca_id = c.rca_id AND b.action_type = '예방조치'
            WHERE c.capa_id = capa AND c.capa_no = 'CAPA-SIM-' || t.batch AND c.owner_id = verifier
              AND ((incident.approved_at IS NULL AND c.written_date = plan_date)
                   OR (incident.approved_at IS NOT NULL AND EXISTS (
                       SELECT FROM powder_trace.rca_calculation v WHERE v.rca_id = rca
                         AND c.written_date >= (v.calculated_at AT TIME ZONE 'UTC')::date)))
              AND a.due_date = greatest(c.written_date, follow_start::date) AND b.due_date = a.due_date
              AND a.assignee_id = operator_person AND b.assignee_id = verifier;
            IF NOT FOUND THEN RAISE EXCEPTION '기존 CAPA의 담당자·기한·조치와 충돌합니다'; END IF;
        END IF;
    END LOOP;
EXCEPTION WHEN OTHERS THEN
    RAISE EXCEPTION '배치 % [%] %', coalesce(active_batch, selected_batch, '717·851'), stage, SQLERRM USING ERRCODE = SQLSTATE;
END $drafts$;
CALL pg_temp.write_drafts(:'powder_step_action', nullif(:'notification_id', '')::integer,
                          nullif(current_setting('powder_trace.batch'), ''));
\endif

\if :wf_review
SELECT powder_trace.review_notification(:'notification_id'::int, nullif(:'powder_actor_id','')::int, :'powder_step_action' = 'approve');
\endif
\if :wf_submit
SELECT powder_trace.submit_incident(:'notification_id'::int, nullif(:'powder_actor_id','')::int, :'report_fields'::jsonb);
\endif

\if :wf_test
-- prepare와 같은 규칙으로 각 사건의 타정 작업자를 보고자와 초기 조치 담당자로 지정한다.
CREATE TEMP TABLE powder_test_submissions ON COMMIT DROP AS
SELECT n.batch_no, n.notification_id, n.recipient_id AS reviewer_id, p.person_id AS test_reporter,
       jsonb_build_object('department','테스트 품질팀','initial_action','테스트 시료 확인',
                          'initial_action_from',clock_timestamp(),'initial_action_person_id',p.person_id,
                          'disposition','기타','disposition_note','격리 DB 검증용') AS report_fields
FROM powder_trace.notifications n
JOIN public.incident_report i USING (incident_id)
JOIN public.br_step s ON (s.order_id, s.step_no) = (i.order_id, i.step_no)
CROSS JOIN LATERAL pg_temp.powder_assignee('작업자', s.operator_id) p;
SELECT batch_no AS test_batch, notification_id, reviewer_id, test_reporter, report_fields FROM powder_test_submissions WHERE batch_no = '717'
\gset
DO $$
DECLARE
    pending powder_trace.notifications%ROWTYPE;
BEGIN
    ASSERT (SELECT count(*) = 2 AND bool_and(status = '발생보고서 작성 중' AND rca_id IS NULL AND capa_id IS NULL)
            FROM powder_trace.notifications);
    SELECT * INTO STRICT pending FROM powder_trace.notifications WHERE batch_no = '717';
    BEGIN
        PERFORM powder_trace.review_notification(pending.notification_id, pending.recipient_id, true);
        ASSERT false, '필수 항목을 제출하기 전의 승인은 거절해야 한다';
    EXCEPTION WHEN raise_exception THEN
        ASSERT SQLERRM LIKE '%필수 항목%';
    END;
    BEGIN
        PERFORM powder_trace.review_notification(pending.notification_id, NULL, false);
        ASSERT false, '확인자가 없는 열람은 거절해야 한다';
    EXCEPTION WHEN raise_exception THEN
        ASSERT SQLERRM LIKE '%지정 확인자%';
    END;
    ASSERT (SELECT read_at IS NULL FROM powder_trace.notifications WHERE notification_id = pending.notification_id);
END $$;

SELECT powder_trace.review_notification(:'notification_id'::integer, :'reviewer_id'::integer, false);
DO $$
BEGIN
    ASSERT (SELECT read_at IS NOT NULL AND status = '발생보고서 작성 중' FROM powder_trace.notifications WHERE batch_no = '717');
END $$;
SELECT powder_trace.submit_incident(:'notification_id'::integer, :'test_reporter'::integer, :'report_fields'::jsonb);
DO $$
DECLARE
    pending powder_trace.notifications%ROWTYPE;
    fields jsonb;
    reporter integer;
BEGIN
    ASSERT (SELECT status = '발생보고서 확인 중' AND incident->>'reported_at' IS NOT NULL
                   AND incident->>'department' = '테스트 품질팀' AND incident->>'approved_at' IS NULL
            FROM powder_trace.reports WHERE batch_no = '717');
    SELECT * INTO STRICT pending FROM powder_trace.notifications WHERE batch_no = '717';
    SELECT i.reporter_id, jsonb_build_object('department', i.department, 'initial_action', i.initial_action,
               'initial_action_from', i.initial_action_from, 'initial_action_person_id', i.initial_action_person_id,
               'disposition', '오입력') INTO STRICT reporter, fields
    FROM public.incident_report i WHERE i.incident_id = pending.incident_id;
    BEGIN
        PERFORM powder_trace.submit_incident(pending.notification_id, reporter, fields);
        ASSERT false, '허용되지 않은 처분은 제출할 수 없다';
    EXCEPTION WHEN raise_exception THEN
        ASSERT SQLERRM LIKE '%허용되지 않은 처분값%';
    END;
    BEGIN
        UPDATE public.incident_report SET disposition = '오입력' WHERE incident_id = pending.incident_id;
        PERFORM powder_trace.review_notification(pending.notification_id, pending.recipient_id, true);
        ASSERT false, '기존 보고서의 처분이 유효할 때만 승인할 수 있다';
    EXCEPTION WHEN raise_exception THEN
        ASSERT SQLERRM LIKE '%허용되지 않은 처분값%';
    END;
    ASSERT (SELECT disposition = '기타' AND approved_at IS NULL
            FROM public.incident_report WHERE incident_id = pending.incident_id);
END $$;
SELECT powder_trace.review_notification(:'notification_id'::integer, :'reviewer_id'::integer, true);
CREATE TEMP TABLE powder_test_approved ON COMMIT DROP AS SELECT i.approver_id, i.approved_at FROM public.incident_report i
JOIN powder_trace.notifications n USING (incident_id) WHERE n.batch_no = '717';
SELECT powder_trace.review_notification(:'notification_id'::integer, :'reviewer_id'::integer, true);
DO $$
BEGIN
    ASSERT (SELECT n.status = 'RCA 진행 중' AND n.rca_id IS NULL AND n.capa_id IS NULL
                   AND i.approved_at IS NOT NULL AND i.approver_id = n.recipient_id
                   AND (i.approver_id, i.approved_at) = (a.approver_id, a.approved_at)
            FROM powder_trace.notifications n JOIN public.incident_report i USING (incident_id)
            CROSS JOIN powder_test_approved a WHERE n.batch_no = '717');
END $$;

CALL pg_temp.write_drafts('rca', :'notification_id'::integer, :'test_batch');
DO $$
BEGIN
    ASSERT (SELECT status = 'RCA 보고서 작성 중' AND capa_report IS NULL
                   AND rca_report#>>'{hypotheses,0,hypothesis_code}' = 'H1'
                   AND jsonb_array_length(rca_report->'five_why') = 5
                   AND (rca_report->>'open_minus_closed_pp')::numeric = 4.4
            FROM powder_trace.reports WHERE batch_no = '717');
END $$;
CALL pg_temp.write_drafts('capa', :'notification_id'::integer, :'test_batch');
CREATE TEMP TABLE powder_test_first_report ON COMMIT DROP AS SELECT * FROM powder_trace.reports WHERE batch_no = '717';
CALL pg_temp.write_drafts('rca', :'notification_id'::integer, :'test_batch');
CALL pg_temp.write_drafts('capa', :'notification_id'::integer, :'test_batch');
DO $$
BEGIN
    ASSERT (SELECT status = 'CAPA 보고서 작성 중' AND jsonb_array_length(capa_report->'actions') = 2
                   AND (rca_report#>>'{report,started_at}')::timestamp >= (incident->>'approved_at')::timestamp
                   AND (capa_report#>>'{plan,written_date}')::date
                       >= ((rca_report#>>'{calculation,calculated_at}')::timestamptz AT TIME ZONE 'UTC')::date
                   AND NOT EXISTS (SELECT FROM jsonb_array_elements(capa_report->'actions') a
                                   WHERE a->>'status' <> '미착수' OR a->>'effectiveness' IS NOT NULL
                                      OR a#>>'{evaluation_batches,0,batch_no}' IS DISTINCT FROM '718')
            FROM powder_trace.reports WHERE batch_no = '717');
    ASSERT (SELECT to_jsonb(now_report) = to_jsonb(original) FROM powder_trace.reports now_report
            CROSS JOIN powder_test_first_report original WHERE now_report.batch_no = '717');
    ASSERT (SELECT status = '발생보고서 작성 중' AND rca_report IS NULL AND capa_report IS NULL
            FROM powder_trace.reports WHERE batch_no = '851');
    ASSERT NOT EXISTS (SELECT FROM public.rca_agent_run run JOIN powder_trace.notifications n USING (incident_id));
END $$;

-- 717의 보고서를 보존하면서 851에서도 같은 단계와 후속 배치를 확인한다.
SELECT batch_no AS test_batch, notification_id, reviewer_id, test_reporter, report_fields FROM powder_test_submissions WHERE batch_no = '851'
\gset
SELECT powder_trace.review_notification(:'notification_id'::integer, :'reviewer_id'::integer, false);
SELECT powder_trace.submit_incident(:'notification_id'::integer, :'test_reporter'::integer, :'report_fields'::jsonb);
SELECT powder_trace.review_notification(:'notification_id'::integer, :'reviewer_id'::integer, true);
DO $$
BEGIN
    ASSERT (SELECT n.status = 'RCA 진행 중' AND n.read_at IS NOT NULL AND i.reported_at IS NOT NULL
                   AND i.approver_id = n.recipient_id AND i.approved_at >= i.reported_at
                   AND n.rca_id IS NULL AND n.capa_id IS NULL
            FROM powder_trace.notifications n JOIN public.incident_report i USING (incident_id) WHERE n.batch_no = '851');
END $$;
CALL pg_temp.write_drafts('rca', :'notification_id'::integer, :'test_batch');
DO $$
BEGIN
    ASSERT (SELECT status = 'RCA 보고서 작성 중' AND rca_no = 'RCA-SIM-851' AND capa_report IS NULL
                   AND jsonb_array_length(rca_report->'five_why') = 5
            FROM powder_trace.reports WHERE batch_no = '851');
END $$;
CALL pg_temp.write_drafts('capa', :'notification_id'::integer, :'test_batch');
INSERT INTO powder_test_first_report SELECT * FROM powder_trace.reports WHERE batch_no = '851';
CALL pg_temp.write_drafts('rca', :'notification_id'::integer, :'test_batch');
CALL pg_temp.write_drafts('capa', :'notification_id'::integer, :'test_batch');
DO $$
BEGIN
    ASSERT (SELECT count(*) = 2 AND bool_and(to_jsonb(v) = to_jsonb(saved))
            FROM powder_trace.reports v JOIN powder_test_first_report saved USING (notification_id));
    ASSERT (SELECT jsonb_array_length(capa_report->'actions') = 2 AND
                   (SELECT bool_and(a#>>'{evaluation_batches,0,batch_no}' = '852')
                    FROM jsonb_array_elements(capa_report->'actions') a)
            FROM powder_trace.reports WHERE batch_no = '851');
    ASSERT NOT EXISTS (SELECT FROM public.rca_agent_run run JOIN powder_trace.notifications n USING (incident_id));
END $$;
\endif

-- 시드와 CAPA 저장 직전에 검사하는 쿼리를 읽기 전용 verify에서도 그대로 사용한다.
\if :wf_check_reports
DECLARE powder_report_checks SCROLL CURSOR FOR
WITH targets(batch_no, code, campaign, prior_batch, follow_batch, chipped, first_chip, last_chip, why_text_sha256) AS (
    -- CSV 구간별 깨짐 합계·최초·최종 시각, 원본으로 작성한 5단계 질문·답변의 SHA-256.
    VALUES ('717', '17', '144', '716', '718', 4783, timestamp '2020-08-26 10:34', timestamp '2020-08-26 17:09',
            'a09839c5105fa53cc802859a8eb29625f6a725537626803ff5ad20d6246cbb5f'),
           ('851', '13', '920013', '850', '852', 4998, timestamp '2026-11-25 09:00', timestamp '2026-11-25 15:26',
            'd15ca788434a661a27827151f081d4b4c8014679c2c3cb7df583d6642b64197a')
), orders AS (
    SELECT o.order_id, o.batch_no, p.product_code, c.campaign_no, o.source_type
    FROM public.manufacturing_order o
    JOIN public.product_standard ps USING (ps_id)
    JOIN public.product p USING (product_id)
    JOIN public.campaign c USING (campaign_id)
), checks AS (
    SELECT t.batch_no, o.product_code, n.ids AS notification_ids, n.summary AS notification_summary,
           i.incident_id, i.incident_no, i.status AS incident_status, r.rca_id, r.rca_no, k.cause_no,
           trial.data_detail AS trial_evidence, obs.data_detail AS batch_observations,
           c.capa_id, c.capa_no, a.n AS action_count, a.descriptions AS actions,
           ev.batches AS evaluation_batches, neighbors.incidents AS comparison_and_followup_incidents,
           i.approved_at, calc.calculated_at, calc.open_rate_pct, calc.closed_rate_pct,
           calc.open_rate_pct - calc.closed_rate_pct AS difference_pp, why.steps AS why_steps,
           a.action_types, ev.follow_batches,
           array_remove(ARRAY[
               CASE WHEN (o.product_code = t.code AND o.campaign_no = t.campaign AND o.source_type = 'synthetic'
                          AND proc.process_name = '타정' AND se.equipment_id = i.equipment_id) IS NOT TRUE
                    THEN '제품·캠페인·타정 설비' END,
               CASE WHEN (n.n = 1 AND n.link_ok) IS NOT TRUE THEN '알림 건수·수신자·사건 연결' END,
               CASE WHEN (i.occurred_from, i.occurred_to, i.discovered_at)
                         IS DISTINCT FROM (t.first_chip, t.last_chip, t.first_chip)
                    THEN '원본 깨짐 발생·발견 시각' END,
               CASE WHEN ((SELECT count(*) FROM public.incident_report ir WHERE ir.order_id = o.order_id) = 1
                          AND i.incident_no = 'INC-SIM-' || t.batch_no AND i.incident_type = '수율 일탈'
                          AND i.status = 'CAPA 보고서 작성 중'
                          AND ((i.approved_at IS NULL AND i.approver_id IS NULL)
                               OR (i.approved_at IS NOT NULL AND i.approver_id = r.investigator_id))
                          AND NOT i.initial_action_done
                          AND i.yield_lower_limit = ms.yield_lower_limit
                          AND i.yield_upper_limit IS NOT DISTINCT FROM ms.yield_upper_limit) IS NOT TRUE
                    THEN '발생보고서 건수·분류·초안 상태' END,
               CASE WHEN (r.rca_no = 'RCA-SIM-' || t.batch_no AND r.ended_at IS NULL
                          AND k.cause_desc = h.hypothesis_text AND k.cause_desc LIKE '%합성 비교시험%원인 후보%'
                          AND h.hypothesis_code = 'H1' AND h.review_status = '채택'
                          AND (SELECT count(*) FROM public.rca_root_cause root WHERE root.rca_id = r.rca_id) = 1
                          AND (SELECT count(*) FROM public.rca_hypothesis hyp WHERE hyp.rca_id = r.rca_id) = 1) IS NOT TRUE
                    THEN 'RCA 초안·원인 후보 R1' END,
               CASE WHEN (trial.current_value = '개방 50/1000정 · 투입 전 수분 3.6%'
                          AND trial.usual_value = '밀폐 6/1000정 · 투입 전 수분 3.1%'
                          AND trial.data_detail = format('%s_powder_trace.csv · P%s-OPEN-CLOSED-01 (깨짐/검사) · %s, %s',
                                                        t.code, t.code, trial.current_value, trial.usual_value)
                          AND trial.related_causes = 'R1' AND k.adoption_evidence = trial.data_detail
                          AND r.evidence_ref = trial.data_detail AND h.rationale = trial.data_detail
                          AND obs.current_value = format('구간별 깨짐 합계 %s정', t.chipped)
                          AND obs.related_causes = 'R1' AND obs.data_detail = r.observed_problem
                          AND obs.data_detail = i.occurrence_detail
                          AND starts_with(obs.data_detail, format('배치 %s 타정 관측 ', t.batch_no))
                          AND strpos(obs.data_detail, obs.current_value) > 0
                          AND (SELECT count(*) FROM public.rca_data_source d WHERE d.rca_id = r.rca_id) = 2) IS NOT TRUE
                    THEN '제품별 비교시험·배치 관측 근거' END,
               CASE WHEN ((i.disposition IS NULL AND i.reported_at IS NULL AND i.approved_at IS NULL)
                          OR i.disposition = ANY (:'allowed_dispositions'::text[])) IS NOT TRUE
                    THEN '발생보고서 처분값' END,
               CASE WHEN ((i.approved_at IS NULL AND i.approver_id IS NULL)
                          OR (i.approved_at IS NOT NULL AND i.approver_id = r.investigator_id AND n.read_at <= i.approved_at
                              AND i.reported_at <= i.approved_at AND i.reporter_id IS NOT NULL
                              AND nullif(btrim(i.department),'') IS NOT NULL AND nullif(btrim(i.initial_action),'') IS NOT NULL
                              AND i.initial_action_from IS NOT NULL AND i.initial_action_person_id IS NOT NULL
                              AND r.started_at >= i.approved_at AND (calc.calculated_at AT TIME ZONE 'UTC') >= r.started_at
                              AND c.written_date >= (calc.calculated_at AT TIME ZONE 'UTC')::date)
                         ) IS NOT TRUE THEN '발생보고서 승인 기록' END,
               CASE WHEN (r.rca_no = 'RCA-SIM-' || t.batch_no AND calc.calculated_at IS NOT NULL
                          AND calc.comparison_id = 'P' || t.code || '-OPEN-CLOSED-01'
                          AND (calc.open_chipped,calc.open_examined,calc.closed_chipped,calc.closed_examined) = (50,1000,6,1000)
                          AND (calc.open_feed_moisture_pct,calc.closed_feed_moisture_pct) = (3.6,3.1)
                          AND (calc.open_rate_pct,calc.closed_rate_pct) = (5.0,0.6)) IS NOT TRUE THEN 'SQL 비교시험 계산' END,
               CASE WHEN (why.steps = 5 AND why.sequences = ARRAY[1,2,3,4,5] AND why.supported) IS NOT TRUE
                    THEN 'R1 가설·5 Why 근거' END,
               CASE WHEN why.text_sha256 IS DISTINCT FROM t.why_text_sha256 THEN 'R1 5 Why 질문·답변' END,
               CASE WHEN (c.capa_no = 'CAPA-SIM-' || t.batch_no AND c.approved_date IS NULL
                          AND c.approver_id IS NULL AND c.owner_id = r.investigator_id) IS NOT TRUE
                    THEN 'CAPA 계획서 연결·승인 상태' END,
               CASE WHEN (a.n = 2 AND a.corrective = 1 AND a.preventive = 1 AND a.drafts_ok) IS NOT TRUE
                    THEN 'R1 시정·예방조치 건수·내용·실행 상태' END,
               CASE WHEN (ev.n = 2 AND ev.kinds = 2 AND ev.steps = 1 AND ev.follow_ok) IS NOT TRUE
                    THEN '조치별 후속 배치·제품·타정 공정' END,
               CASE WHEN (prior.product_code = t.code AND prior.campaign_no = t.campaign
                          AND neighbors.incidents = 0) IS NOT TRUE THEN '비교·후속 배치 사건' END
           ], NULL) AS failures
    FROM targets t
    LEFT JOIN orders o ON o.batch_no = t.batch_no
    LEFT JOIN orders prior ON prior.batch_no = t.prior_batch
    LEFT JOIN orders follow ON follow.batch_no = t.follow_batch
    LEFT JOIN public.incident_report i ON i.order_id = o.order_id AND i.incident_no = 'INC-SIM-' || t.batch_no
    LEFT JOIN public.mo_step ms ON (ms.order_id, ms.step_no) = (i.order_id, i.step_no)
    LEFT JOIN public.process proc ON proc.process_id = ms.process_id
    LEFT JOIN public.br_step_equipment se
        ON (se.order_id, se.step_no, se.equipment_id) = (i.order_id, i.step_no, i.equipment_id)
    LEFT JOIN public.rca_report r ON r.incident_id = i.incident_id
    LEFT JOIN powder_trace.rca_calculation calc ON calc.rca_id = r.rca_id
    LEFT JOIN public.rca_root_cause k ON k.rca_id = r.rca_id AND k.cause_no = 1
    LEFT JOIN public.rca_hypothesis h ON (h.rca_id, h.hypothesis_id) = (k.rca_id, k.hypothesis_id)
    LEFT JOIN public.rca_data_source trial
        ON trial.rca_id = r.rca_id AND trial.source_system = '기타' AND trial.data_item = '개방·밀폐 비교시험'
    LEFT JOIN public.rca_data_source obs
        ON obs.rca_id = r.rca_id AND obs.source_system = '기타' AND obs.data_item = '배치 타정 관측'
    LEFT JOIN public.capa_plan c ON c.rca_id = r.rca_id
    -- 자식별로 집계해 조치 2건이 알림이나 근거 건수를 부풀리지 않게 한다.
    CROSS JOIN LATERAL (
        SELECT count(*) AS n, max(nt.read_at) AS read_at, array_agg(nt.notification_id ORDER BY nt.notification_id) AS ids,
               string_agg(nt.summary, ' / ' ORDER BY nt.notification_id) AS summary,
               bool_and((nt.order_id = i.order_id AND nt.recipient_id = r.investigator_id
                         AND person.role = '확인자' AND nt.notification_type = i.incident_type
                         AND nt.created_at = i.discovered_at
                         AND strpos(nt.summary, '[' || i.incident_no || ']') > 0) IS TRUE) AS link_ok
        FROM public.notification nt JOIN public.people person ON person.person_id = nt.recipient_id
        WHERE nt.order_id = o.order_id AND nt.recipient_id = r.investigator_id
          AND nt.notification_type = i.incident_type AND strpos(nt.summary, '[' || i.incident_no || ']') > 0
    ) n
    CROSS JOIN LATERAL (
        SELECT count(*) AS n,
               array_agg(ca.action_type::text ORDER BY ca.action_type COLLATE "C") AS action_types,
               string_agg(format('%s (%s) %s', ca.action_type, ca.status, ca.action_desc), ' / '
                          ORDER BY ca.action_type DESC) AS descriptions,
               count(*) FILTER (WHERE ca.action_type = '시정조치' AND person.role = '작업자'
                                AND ca.action_desc LIKE '%밀폐 취급%') AS corrective,
               count(*) FILTER (WHERE ca.action_type = '예방조치' AND ca.assignee_id = c.owner_id
                                AND ca.action_desc LIKE '%개방시간%투입 전 수분%') AS preventive,
               bool_and(ca.cause_no = 1 AND ca.status = '미착수' AND ca.actual_done_date IS NULL
                        AND ca.scope = format('제품 %s 타정 전 분말 취급', t.code)
                        AND ca.eval_scope = format('배치 %s의 타정 투입 기록', t.follow_batch)
                        AND ca.execution_evidence IS NULL AND ca.evaluated_at IS NULL AND ca.eval_result IS NULL
                        AND ca.effectiveness IS NULL AND ca.judgment_basis IS NULL) AS drafts_ok
        FROM public.capa_action ca JOIN public.people person ON person.person_id = ca.assignee_id
        WHERE ca.rca_id = r.rca_id
    ) a
    CROSS JOIN LATERAL (
        SELECT count(*) AS n, count(DISTINCT e.action_type) AS kinds, count(DISTINCT (e.order_id, e.step_no)) AS steps,
               array_agg(DISTINCT dest.batch_no::text ORDER BY dest.batch_no::text) AS follow_batches,
               string_agg(format('%s → %s', e.action_type, dest.batch_no), ' / ' ORDER BY e.action_type DESC) AS batches,
               bool_and((e.cause_no = 1 AND dest.order_id = follow.order_id AND dest.product_code = t.code
                         AND dest.campaign_no = t.campaign AND dest.source_type = 'synthetic'
                         AND ep.process_name = '타정') IS TRUE) AS follow_ok
        FROM public.capa_eval_batch e
        JOIN orders dest ON dest.order_id = e.order_id
        JOIN public.mo_step em ON (em.order_id, em.step_no) = (e.order_id, e.step_no)
        JOIN public.process ep ON ep.process_id = em.process_id
        WHERE e.rca_id = r.rca_id
    ) ev
    CROSS JOIN LATERAL (
        SELECT count(*) AS steps, array_agg(w.why_seq ORDER BY w.why_seq) AS sequences,
               -- 각 단계의 [순번, 질문, 답변]을 순번순 JSON 배열로 묶어 UTF-8로 대조한다.
               encode(sha256(convert_to(jsonb_agg(jsonb_build_array(w.why_seq, w.question, w.answer)
                                                  ORDER BY w.why_seq)::text, 'UTF8')), 'hex') AS text_sha256,
               bool_and((w.confirmation = CASE WHEN w.why_seq <= 3 THEN '확인' ELSE '추정' END
                         AND w.evidence = CASE
                             WHEN w.why_seq IN (1,2) THEN jsonb_build_array(jsonb_build_object(
                                 'kind', 'record', 'summary', obs.data_detail, 'batches', jsonb_build_array(t.batch_no)))
                             WHEN w.why_seq IN (3,4) THEN jsonb_build_array(jsonb_build_object(
                                 'kind', 'document', 'summary', trial.data_detail, 'ref', jsonb_build_object(
                                     'kind', 'document', 'label', '합성 개방·밀폐 비교시험',
                                     'ref', t.code || '_powder_trace.csv#' || calc.comparison_id)))
                             ELSE '[]'::jsonb END) IS TRUE) AS supported
        FROM public.rca_root_cause k JOIN public.rca_five_why w USING (rca_id, hypothesis_id)
        WHERE k.rca_id = r.rca_id AND k.cause_no = 1
    ) why
    CROSS JOIN LATERAL (
        SELECT count(*) AS incidents FROM public.incident_report ir WHERE ir.order_id IN (prior.order_id, follow.order_id)
    ) neighbors
)
SELECT batch_no, notification_ids[1] AS notification_id, incident_no, rca_no, capa_no,
       CASE WHEN approved_at IS NULL THEN '미승인' ELSE '승인' END AS incident_approval,
       calculated_at, open_rate_pct, closed_rate_pct, difference_pp, why_steps,
       action_types, follow_batches,
       CASE WHEN cardinality(failures) = 0 THEN 'PASS' ELSE 'FAIL' END AS report_verdict,
       array_to_string(failures, ', ') AS failure_reason, product_code, notification_ids, notification_summary,
       incident_id, incident_status, rca_id, cause_no, trial_evidence, batch_observations,
       capa_id, action_count, actions, evaluation_batches, comparison_and_followup_incidents
FROM checks WHERE current_setting('powder_trace.batch') IN ('', batch_no)
  AND (notification_ids && ARRAY(:wf_readable_notifications) OR cardinality(failures) > 0)
ORDER BY batch_no;
DO $$
DECLARE
    checks refcursor := 'powder_report_checks';
    result record;
BEGIN
    LOOP
        FETCH checks INTO result;
        EXIT WHEN NOT FOUND;
        IF result.report_verdict IS DISTINCT FROM 'PASS' THEN
            RAISE EXCEPTION '배치 % 검증 실패 (%)', result.batch_no, result.failure_reason;
        END IF;
    END LOOP;
END $$;
-- 모든 실패를 먼저 검사한다. 이후 남은 PASS 행은 로그인한 사람이 볼 수 있는 보고서다.
\if :wf_show_checks
MOVE ABSOLUTE 0 IN powder_report_checks;
FETCH ALL FROM powder_report_checks;
\endif
CLOSE powder_report_checks;
\endif

\if :wf_list
SELECT notification_id, recipient_id, batch_no, incident_no, status, rca_no, capa_no
FROM powder_trace.notifications WHERE recipient_id = :'powder_actor_id'::integer ORDER BY batch_no;
\elif :wf_single
SELECT * FROM powder_trace.reports WHERE notification_id = :'notification_id'::integer
  AND notification_id IN (:wf_readable_notifications);
\endif
-- 같은 psql 세션에서 파일을 다시 실행할 수 있도록 단계 실행에 쓴 객체를 정리한다.
\if :wf_process
DROP PROCEDURE pg_temp.write_drafts(text, integer, text);
DROP TABLE pg_temp.trace_steps;
\endif
\if :wf_csv
DROP VIEW pg_temp.trace_source;
DROP TABLE pg_temp.trace_17, pg_temp.trace_13, pg_temp.trace_common_fields, pg_temp.trace_container_fields;
\endif
COMMIT;
\endif
