-- CSV 검증과 실제 DB 적재를 담당한다. 기본은 여섯 배치 전체, 단계 실행 시에는 지정된 배치만 한 번에 커밋한다.
-- docker compose up -d로 DB를 띄운 뒤 docker compose run --rm seed 1, 2, 3 순서로 실행한다 (1: 716·717·718·850, 2: 851, 3: 852).
-- psql로 직접 실행할 때는 data 폴더에서 SEED_ENGINEER_PWD_HASH·SEED_QA_PWD_HASH를 환경변수로 주고 -f dump.sql -v stage=1처럼 지정한다.
-- 716~718(제품 17)·850~852(제품 13) 시연 시나리오 전용이다. 단계별 배치와 배치별 시나리오(알림·사건·비교 배치·용기 목록)는
-- 아래 단계 정의와 seed_batch_spec에 모여 있다.
-- 선택 변수(-v): stage=1|2|3 단계별 적재, batch_no=<번호> 배치 하나만, audit_only=1 쓰기 없이 CSV와 DB 대조,
-- backfill_missing=1 이미 적재된 배치에 빠진 기록(IPC·타정 요약)을 채우고 사건 초안의 빈 칸을 보충한다
-- (backfill_missing_ipc는 이전 이름이라 같은 뜻으로 받는다). 모두 생략하면 여섯 배치 전체를 적재한다.
\set ON_ERROR_STOP on
-- 시연 계정: 공정 엔지니어(pro)와 품질 담당자(qa). 모든 시나리오 배치의 담당자다.
\set seed_engineer_id 7
\set seed_qa_id 8
\set seed_equipment_name '테스트 타정기'
\if :{?stage}
\else
    \set stage all
\endif
\if :{?audit_only}
\else
    \set audit_only false
\endif
\if :{?backfill_missing}
\elif :{?backfill_missing_ipc}
    \set backfill_missing :backfill_missing_ipc
\else
    \set backfill_missing false
\endif
WITH mode AS (
    SELECT CASE WHEN :'audit_only'::boolean THEN 'audit'
                WHEN :'backfill_missing'::boolean THEN 'backfill'
                ELSE 'seed' END AS name
)
SELECT :'stage' = '1' AS initial, :'stage' = '2' AS incident, :'stage' = '3' AS recovery,
       :'stage' NOT IN ('all','1','2','3') AS invalid,
       name = 'backfill' AS backfill, name = 'seed' AS seed,
       name = 'seed' AND :'stage' IN ('all','1') AS prepare_schema
FROM mode
\gset run_
\if :run_invalid
    DO $$ BEGIN RAISE EXCEPTION 'stage에는 1, 2, 3 또는 all을 지정하세요'; END $$;
\endif
\if :run_initial
    \set seed_batches '716,717,718,850'
\elif :run_incident
    \set seed_batches '851'
    \set required_batches '716,717,718,850'
\elif :run_recovery
    \set seed_batches '852'
    \set required_batches '716,717,718,850,851'
\elif :{?seed_batches}
\elif :{?batch_no}
    \set seed_batches :batch_no
\else
    \set seed_batches '716,717,718,850,851,852'
\endif
\if :run_prepare_schema
    SELECT NOT EXISTS (
        SELECT FROM pg_catalog.pg_class
        WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','p','v','m','f','S')
    ) AS empty_schema \gset run_
    \if :run_empty_schema
        \ir schema.sql
    \endif
\endif
-- 예전 볼륨에는 schema.sql의 최근 변경이 없다. ALTER를 실행하지 않고 볼륨을 다시 만들게 한다.
SELECT count(*) < 7 AS outdated_schema FROM information_schema.columns
WHERE table_schema = 'public' AND (table_name, column_name) IN (
    ('manufacturing_order','engineer_id'), ('manufacturing_order','qa_id'), ('people','department'),
    ('incident_report','qa_id'), ('capa_effectiveness_review','overall_judgment'),
    ('campaign','status'), ('capa_plan','report_approved_at'))
\gset
\if :outdated_schema
    DO $$ BEGIN RAISE EXCEPTION 'DB 스키마가 현재 data/schema.sql과 다릅니다. docker compose down -v 후 docker compose up -d로 DB를 다시 만들고 1단계부터 실행하세요 (기존 데이터는 삭제됩니다)'; END $$;
\endif
BEGIN;
SET LOCAL search_path = pg_temp, public;
-- CURRENT_TIMESTAMP로 찍는 알림·발생보고서 시각을 CSV 공장 기록·API와 같은 KST로 저장한다.
SET LOCAL TIME ZONE 'Asia/Seoul';
SELECT pg_advisory_xact_lock(hashtextextended('powder_trace.seed', 0));

-- 배치별 고정 시나리오. last_seq: CSV 마지막 타정 순번, alerts: 하한 미달이면 일탈 알림, incident_no: 발생보고서 번호,
-- baseline_batch: 사건의 비교 배치, closed: 종결된 사건(closed_incident_717.sql), containers: 용기 측정 접미사(배치 번호-접미사가 용기 ID).
CREATE TEMP TABLE seed_batch_spec ON COMMIT DROP AS
SELECT * FROM (VALUES
    ('716','17',2447,false,NULL::text,NULL::text,false,ARRAY[]::text[]),
    ('717','17',2546,true,'INC-SIM-17-717','716',true,ARRAY['A','B','C','D','E']),
    ('718','17',2437,false,NULL,NULL,false,ARRAY[]::text[]),
    ('850','13',2139,false,NULL,NULL,false,ARRAY[]::text[]),
    ('851','13',2359,true,'INC-POWDER-851','850',false,ARRAY['A','B','C','D','E']),
    ('852','13',2127,true,NULL,NULL,false,ARRAY[]::text[])
) v(batch,code,last_seq,alerts,incident_no,baseline_batch,closed,containers);

\if :{?required_batches}
    SELECT NOT :'audit_only'::boolean
           AND count(*) <> cardinality(string_to_array(:'required_batches', ',')) AS missing_required
    FROM manufacturing_order
    WHERE batch_no = ANY(string_to_array(:'required_batches', ','))
    \gset
    \if :missing_required
        DO $$ BEGIN RAISE EXCEPTION '직전 단계의 배치를 먼저 적재하세요'; END $$;
    \endif
    SELECT :'seed_batches' || ',' || :'required_batches' AS check_batches \gset
\else
    \set check_batches :seed_batches
\endif
-- 사건 배치의 비교 배치가 이번 실행 범위 밖이면 이미 적재된 것을 확인하고 함께 검증한다.
SELECT :'run_seed'::boolean AS seeding, coalesce(string_agg(DISTINCT sp.baseline_batch, ','), '') AS stored_baselines
FROM seed_batch_spec sp
WHERE sp.batch = ANY(string_to_array(:'seed_batches', ',')) AND sp.baseline_batch IS NOT NULL
  AND NOT sp.baseline_batch = ANY(string_to_array(:'check_batches', ','))
\gset
SELECT :'seeding' AND :'stored_baselines' <> '' AS require_stored_baseline \gset
\if :require_stored_baseline
    \set check_batches :check_batches ',' :stored_baselines
\endif

-- 직전 단계와 비교 배치도 검증하되, 쓰기와 결과 출력에는 요청 배치만 사용한다.
CREATE TEMP TABLE seed_batch_scope ON COMMIT DROP AS
SELECT batch, batch=ANY(string_to_array(:'seed_batches', ',')) AS requested
FROM unnest(string_to_array(:'check_batches', ',')) AS selected(batch);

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
-- 상속한 공통 열은 CSV 앞부분에 오며, 부모를 조회하면 두 제품의 행을 함께 읽는다.
CREATE TEMP TABLE trace_17 (LIKE trace_container_fields) INHERITS (trace_common_fields) ON COMMIT DROP;
CREATE TEMP TABLE trace_13 (
    approved_yield_lower_pct numeric, yield_spec_ref text, LIKE trace_container_fields
) INHERITS (trace_common_fields) ON COMMIT DROP;

SELECT count(*) FILTER (WHERE code='17') > 0 AS load_17,
       count(*) FILTER (WHERE code='13') > 0 AS load_13
FROM seed_batch_spec WHERE batch IN (SELECT batch FROM seed_batch_scope)
\gset wf_
-- \copy는 psql의 작업 폴더에서 CSV를 읽는다. 기존 저장소 루트 실행도 지원한다.
\getenv powder_os OS
\if :{?powder_os}
    SELECT :'powder_os' = 'Windows_NT' AS windows_client \gset
\else
    \set windows_client false
\endif
\if :windows_client
    \set at_repo_root `if exist data/dump.sql (echo true) else (echo false)`
\else
    \set at_repo_root `if test -f data/dump.sql; then echo true; else echo false; fi`
\endif
\if :at_repo_root
    \cd data
\endif
\if :wf_load_17
\echo '제품 17 타정 원본 읽기'
\copy trace_17 FROM 'csv/17_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
\endif
\if :wf_load_13
\echo '제품 13 타정 원본 읽기'
\copy trace_13 FROM 'csv/13_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
\endif
\if :at_repo_root
    \cd ..
\endif

CREATE TEMP TABLE tableting_samples ON COMMIT DROP AS
SELECT batch, code, campaign, sample_seq, chipping_reject_qty_interval,
       to_timestamp(U&"\FEFFtimestamp", 'DDMMYYYY HH24:MI')::timestamp AS observed_at,
       jsonb_build_object('temp_c', temp_c, 'rh_pct', rh_pct, 'outdoor_rh_pct', outdoor_rh_pct,
                          'initial_moisture_pct', initial_moisture_pct, 'feed_moisture_pct', feed_moisture_pct) AS ipc_detail,
       nullif(nullif(produced, ''), 'NULL')::integer AS produced,
       nullif(nullif(waste, ''), 'NULL')::integer AS waste,
       array_replace(array_replace(
           ARRAY[tbl_speed, fom, main_comp, pre_comp, tbl_fill, cyl_main, cyl_pre, stiffness, ejection, "SREL"],
           'NULL', NULL), '', NULL)::numeric[] AS measurements
FROM trace_common_fields
WHERE record_type='tableting' AND batch IN (SELECT batch FROM seed_batch_scope);

CREATE TEMP TABLE seed_production ON COMMIT DROP AS
SELECT batch, code, campaign, source_type, lower_limit, file_code
FROM (
    SELECT batch, code, campaign, source_type, record_type, 95.0 AS lower_limit, '17' AS file_code FROM trace_17
    UNION ALL
    SELECT batch, code, campaign, source_type, record_type, approved_yield_lower_pct, '13' FROM trace_13
) production
WHERE record_type='production' AND batch IN (SELECT batch FROM seed_batch_scope);
ALTER TABLE seed_production ADD PRIMARY KEY (batch);

DO $$
DECLARE invalid_sample record;
BEGIN
    SELECT p.batch,p.code,p.file_code,e.code AS expected INTO invalid_sample
    FROM seed_production p LEFT JOIN seed_batch_spec e USING (batch)
    WHERE e.batch IS NULL OR p.code IS DISTINCT FROM e.code OR p.file_code <> e.code
    ORDER BY p.batch LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %: 제품 코드 불일치 (기대 %, 파일 %, 입력 %)',
            invalid_sample.batch,invalid_sample.expected,invalid_sample.file_code,invalid_sample.code;
    END IF;

    WITH ordered AS (
        SELECT s.*, row_number() OVER seq AS expected_seq, lag(observed_at) OVER seq AS previous_at,
               max(produced) OVER prior AS prior_produced, max(waste) OVER prior AS prior_waste
        FROM tableting_samples s
        WINDOW seq AS (PARTITION BY batch ORDER BY sample_seq),
               prior AS (seq ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    ), checks AS (
        SELECT s.batch,s.sample_seq,s.expected_seq, CASE
            WHEN s.sample_seq IS DISTINCT FROM s.expected_seq THEN
                format('타정 순번이 연속되지 않습니다 (기대 %s, 입력 %s)', s.expected_seq,s.sample_seq)
            WHEN p.batch IS NULL THEN
                format('제품 코드 %s·캠페인 %s에 일치하는 생산 행이 없습니다', s.code,s.campaign)
            WHEN s.observed_at IS NULL THEN '관측 시각이 없습니다'
            WHEN s.measurements && ARRAY['NaN','Infinity','-Infinity']::numeric[] THEN
                '타정 측정값에 NaN 또는 무한대가 있습니다'
            WHEN s.observed_at < s.previous_at THEN '관측 시각이 이전 순번보다 이릅니다'
            WHEN s.chipping_reject_qty_interval IS NULL THEN '구간 깨짐 수량이 없습니다'
            WHEN s.chipping_reject_qty_interval < 0 THEN '구간 깨짐 수량은 음수일 수 없습니다'
            WHEN s.produced IS NULL OR s.waste IS NULL THEN '누적 생산량 또는 폐기량이 없습니다'
            WHEN s.produced < coalesce(s.prior_produced,0) THEN
                format('누적 생산량이 이전 수량보다 작습니다 (기준 %s, 입력 %s)', coalesce(s.prior_produced,0),s.produced)
            WHEN s.waste < coalesce(s.prior_waste,0) THEN
                format('누적 폐기량이 이전 수량보다 작습니다 (기준 %s, 입력 %s)', coalesce(s.prior_waste,0),s.waste)
        END AS reason
        FROM ordered s LEFT JOIN seed_production p
          ON (p.batch,p.code,p.campaign)=(s.batch,s.code,s.campaign)
    )
    SELECT * INTO invalid_sample FROM checks WHERE reason IS NOT NULL ORDER BY batch,expected_seq LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %, 순번 %: %', invalid_sample.batch, invalid_sample.sample_seq, invalid_sample.reason;
    END IF;

    -- 고정 시연 원본의 마지막 순번. 입력 파일 자체에서 기준을 구하면 끝부분 누락을 검출할 수 없다.
    SELECT p.batch, e.last_seq, max(s.sample_seq) AS actual_seq INTO invalid_sample
    FROM seed_production p
    JOIN seed_batch_spec e USING (batch)
    LEFT JOIN tableting_samples s USING (batch)
    GROUP BY p.batch,e.last_seq
    HAVING max(s.sample_seq) IS DISTINCT FROM e.last_seq
    ORDER BY p.batch LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %: 타정 마지막 순번 불일치 (기대 %, 입력 %)',
            invalid_sample.batch, invalid_sample.last_seq, coalesce(invalid_sample.actual_seq::text, '없음');
    END IF;
END $$;

-- 구간별 깨짐은 합산하고 누적 생산·폐기는 가장 마지막 관측값을 사용한다.
CREATE TEMP TABLE import_batches ON COMMIT DROP AS
WITH batch_totals AS (
    SELECT DISTINCT ON (batch) batch, produced, waste,
           min(observed_at) OVER samples AS first_at, max(observed_at) OVER samples AS last_at,
           sum(chipping_reject_qty_interval) OVER samples AS chipped
    FROM tableting_samples
    WINDOW samples AS (PARTITION BY batch)
    ORDER BY batch, sample_seq DESC
)
SELECT p.batch, p.code, p.campaign, p.source_type, t.first_at, t.last_at, t.chipped,
       t.produced + t.waste AS batch_size, t.produced - t.chipped AS good_qty,
       p.lower_limit, NULL::integer AS order_id
FROM seed_production p JOIN batch_totals t USING (batch);
ALTER TABLE import_batches ADD PRIMARY KEY (batch);
ALTER TABLE import_batches ADD COLUMN yield_pct numeric
    GENERATED ALWAYS AS (100.0 * good_qty / nullif(batch_size, 0)) STORED;
SELECT count(*) = (SELECT count(*) FROM seed_batch_scope)
       AND bool_and((source_type = 'synthetic' AND batch_size > 0 AND good_qty BETWEEN 0 AND batch_size
                     AND lower_limit BETWEEN 0 AND 100) IS TRUE) AS valid FROM import_batches \gset
\if :valid
\else
    DO $$ BEGIN RAISE EXCEPTION '요청한 배치의 CSV 수량·기준값을 확인하세요'; END $$;
\endif

-- 적재와 재실행 검증에 동일한 열 이름·정밀도의 타정 기록을 사용한다.
CREATE TEMP TABLE seed_tableting_log ON COMMIT DROP AS
SELECT s.batch, s.sample_seq, s.observed_at,
       'minute'::text AS observed_at_precision, s.measurements[1]::numeric(12,4) AS tbl_speed,
       s.measurements[2]::numeric(12,4) AS fom,
       s.measurements[3]::numeric(12,4) AS main_comp,
       s.measurements[4]::numeric(12,4) AS pre_comp,
       s.measurements[5]::numeric(12,4) AS tbl_fill,
       s.measurements[6]::numeric(12,4) AS main_cyl_height,
       s.measurements[7]::numeric(12,4) AS pre_cyl_height,
       s.measurements[8]::numeric(12,4) AS stiffness,
       s.measurements[9]::numeric(12,4) AS ejection,
       s.measurements[10]::numeric(12,4) AS srel,
       s.produced, s.waste, NULL::numeric AS tbl_cyl_height
FROM tableting_samples s;

-- 타정 요약은 본생산(타정 속도 > 0) 구간의 원본 기록에서 계산한다. 소수 넷째 자리까지 반올림해 적재·대조에 같은 값을 쓴다.
-- 원본에 없는 열(셋업·정지·시운전·정규화·정지 사유)과 정제 원통부 높이는 NULL로 둔다.
CREATE TEMP TABLE seed_tableting_summary ON COMMIT DROP AS
SELECT l.batch,
       round(avg(l.tbl_speed),4) AS tbl_speed_mean,
       round(avg(l.fom),4) AS fom_mean,
       round(avg(l.main_comp),4) AS main_comp_force_mean,
       round(stddev_samp(l.main_comp),4) AS main_comp_force_sd,
       round((percentile_cont(0.5) WITHIN GROUP (ORDER BY l.main_comp))::numeric,4) AS main_comp_force_median,
       round(avg(l.pre_comp),4) AS pre_comp_force_mean,
       round(avg(l.tbl_fill),4) AS tbl_fill_mean,
       round(stddev_samp(l.tbl_fill),4) AS tbl_fill_sd,
       round(avg(l.stiffness),4) AS stiffness_mean,
       max(l.stiffness) AS stiffness_max,
       min(l.stiffness) AS stiffness_min,
       round(avg(l.ejection),4) AS ejection_mean,
       max(l.ejection) AS ejection_max,
       min(l.ejection) AS ejection_min,
       round(avg(l.srel),4) AS srel_production_mean,
       max(l.srel) AS srel_production_max,
       -- 작업 기간에 토·일요일이 걸치면 주말 운전
       EXISTS (SELECT FROM generate_series(b.first_at::date, b.last_at::date, interval '1 day') d
               WHERE extract(isodow FROM d) IN (6,7)) AS weekend_run
FROM seed_tableting_log l JOIN import_batches b USING (batch)
WHERE l.tbl_speed > 0
GROUP BY l.batch, b.first_at, b.last_at;

-- 적재와 감사가 같은 CSV 기대값을 사용한다. 신규 배치는 제조지시 생성 후 batch로 연결한다.
CREATE TEMP TABLE seed_containers ON COMMIT DROP AS
WITH containers AS (
    SELECT to_jsonb(t) AS fields FROM trace_17 t WHERE record_type='container_feed'
    UNION ALL
    SELECT to_jsonb(t) FROM trace_13 t WHERE record_type='container_feed'
)
SELECT fields->>'batch' AS batch, fields->>'container_id' AS container_id,
       to_timestamp(fields->>U&'\FEFFtimestamp','DDMMYYYY HH24:MI')::timestamp AS observed_at,
       to_timestamp(nullif(nullif(btrim(fields->>'moisture_sample_at'),''),'NULL'),
                    'FXDDMMYYYY HH24:MI')::timestamp AS tested_at,
       (fields->>'feed_moisture_pct')::numeric AS moisture, fields - U&'\FEFFtimestamp' AS detail
FROM containers WHERE fields->>'batch' IN (SELECT batch FROM seed_batch_scope);

DO $$
DECLARE invalid_container record;
BEGIN
    SELECT * INTO invalid_container FROM (
        SELECT c.batch, c.container_id, c.tested_at, CASE
            WHEN btrim(c.container_id) IN ('','NULL') THEN '용기 ID 누락'
            WHEN c.observed_at IS NULL THEN '용기 기록 시각 누락'
            WHEN c.tested_at IS NULL OR to_char(c.tested_at,'DDMMYYYY HH24:MI') <> c.detail->>'moisture_sample_at'
                THEN '수분 측정 시각 누락 또는 형식 오류'
            WHEN c.moisture IS NULL OR c.moisture NOT BETWEEN 0 AND 100 THEN '수분 범위 오류 (0~100%)'
            WHEN p.batch IS NULL THEN '생산 행의 제품 코드 또는 캠페인과 불일치'
        END AS reason
        FROM seed_containers c LEFT JOIN seed_production p
          ON (p.batch,p.code,p.campaign)=(c.batch,c.detail->>'code',c.detail->>'campaign')
    ) checked
    WHERE reason IS NOT NULL ORDER BY batch,tested_at,container_id LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %, 용기 %: %', invalid_container.batch, invalid_container.container_id,
            invalid_container.reason;
    END IF;
END $$;

ALTER TABLE seed_containers ADD PRIMARY KEY (batch,container_id,tested_at);

DO $$
DECLARE invalid_container record;
BEGIN
    -- seed_batch_spec.containers에 적은 용기만 각각 한 번 측정한다.
    WITH inventory AS (
        SELECT b.batch,
               ARRAY(SELECT b.batch||'-'||u.suffix FROM seed_batch_spec sp,
                     unnest(sp.containers) AS u(suffix)
                     WHERE sp.batch=b.batch ORDER BY u.suffix COLLATE "C") AS expected,
               ARRAY(SELECT c.container_id FROM seed_containers c
                     WHERE c.batch=b.batch ORDER BY c.container_id COLLATE "C") AS actual
        FROM import_batches b
    )
    SELECT * INTO invalid_container FROM inventory WHERE actual <> expected ORDER BY batch LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %: 용기 목록 불일치 (기대 %, 입력 %)',
            invalid_container.batch, invalid_container.expected, invalid_container.actual;
    END IF;
END $$;

CREATE TEMP TABLE powder_ipc ON COMMIT DROP AS
SELECT batch, sample_seq AS test_seq, 'powder_interval_chipped'::text AS item_code,
       chipping_reject_qty_interval::numeric AS measured_value, observed_at AS tested_at, ipc_detail AS detail
FROM tableting_samples
UNION ALL
SELECT batch, row_number() OVER (PARTITION BY batch ORDER BY tested_at, container_id)::integer,
       'powder_container_moisture', moisture, tested_at, detail
FROM seed_containers
UNION ALL
-- 작업실 온·습도와 외기 습도는 같은 분의 첫 관측 하나만 분석할 수 있는 숫자 항목으로 적재한다.
SELECT m.batch, row_number() OVER (PARTITION BY m.batch, v.item_code ORDER BY m.observed_at)::integer,
       v.item_code, v.measured_value, m.observed_at, m.ipc_detail
FROM (SELECT DISTINCT ON (batch, observed_at) batch, observed_at, ipc_detail
      FROM tableting_samples ORDER BY batch, observed_at, sample_seq) m
CROSS JOIN LATERAL (VALUES
    ('powder_room_temp', nullif(nullif(m.ipc_detail->>'temp_c','NULL'),'')::numeric),
    ('powder_room_rh', nullif(nullif(m.ipc_detail->>'rh_pct','NULL'),'')::numeric),
    ('powder_outdoor_rh', nullif(nullif(m.ipc_detail->>'outdoor_rh_pct','NULL'),'')::numeric)
) v(item_code, measured_value)
WHERE v.measured_value IS NOT NULL
UNION ALL
-- 같은 분말을 같은 조건에서 개방/밀폐로 대기시킨 비교시험(CSV trial 행)은 제조지시가 없는 별도 번호로 들어 있다.
-- 조사에서 확인한 시험 결과이므로 같은 제품·캠페인의 사건 배치(incident_no가 있는 배치)의 IPC 기록으로 적재한다.
SELECT i.batch, 1, 'powder_trial_' || t.handling || '_' || v.metric, v.measured_value,
       to_timestamp(nullif(U&"\FEFFtimestamp",'NULL'), 'DDMMYYYY HH24:MI')::timestamp,
       jsonb_build_object('comparison_id', t.comparison_id, 'handling', t.handling, 'open_min', t.open_min,
                          'trial_batch', t.batch)
FROM trace_common_fields t
JOIN (SELECT DISTINCT batch, code, campaign FROM tableting_samples) i
  ON i.code=t.code AND i.campaign=t.campaign
JOIN seed_batch_spec sp ON sp.batch=i.batch AND sp.incident_no IS NOT NULL
CROSS JOIN LATERAL (VALUES
    ('moisture', t.feed_moisture_pct),
    ('peak_ejection', nullif(t.trial_peak_ejection_n,'N/A')::numeric),
    ('chipped', t.trial_chipped),
    ('examined', t.trial_examined),
    ('chip_rate', round(100.0 * t.trial_chipped / nullif(t.trial_examined, 0), 3))
) v(metric, measured_value)
WHERE t.record_type='trial' AND t.handling IN ('open','closed') AND v.measured_value IS NOT NULL;

CREATE TEMP TABLE seed_ipc_items ON COMMIT DROP AS
SELECT * FROM (VALUES
    ('powder_interval_chipped','타정 구간별 깨짐 수량','정',1),
    ('powder_container_moisture','용기 투입 시 수분','%',1),
    ('powder_room_temp','작업실 온도','°C',1),
    ('powder_room_rh','작업실 상대습도','%',1),
    ('powder_outdoor_rh','외기 상대습도','%',1),
    ('powder_trial_open_moisture','시험 개방 대기 수분','%',1),
    ('powder_trial_open_peak_ejection','시험 개방 대기 최대 배출력','N',1),
    ('powder_trial_open_chipped','시험 개방 대기 치핑 수량','정',1),
    ('powder_trial_open_examined','시험 개방 대기 검사 수량','정',1),
    ('powder_trial_open_chip_rate','시험 개방 대기 치핑률','%',1),
    ('powder_trial_closed_moisture','시험 밀폐 대기 수분','%',1),
    ('powder_trial_closed_peak_ejection','시험 밀폐 대기 최대 배출력','N',1),
    ('powder_trial_closed_chipped','시험 밀폐 대기 치핑 수량','정',1),
    ('powder_trial_closed_examined','시험 밀폐 대기 검사 수량','정',1),
    ('powder_trial_closed_chip_rate','시험 밀폐 대기 치핑률','%',1)
) AS v(item_code,item_name,unit,process_id);

CREATE TEMP VIEW seed_ipc_conflicts AS
SELECT e.item_code AS item,
       jsonb_build_object('process_id',e.process_id,'unit',e.unit) AS expected,
       jsonb_build_object('process_id',i.process_id,'unit',i.unit) AS actual
FROM seed_ipc_items e JOIN ipc_item i USING (item_code)
WHERE (i.process_id,i.unit) IS DISTINCT FROM (e.process_id,e.unit);

CREATE TEMP VIEW seed_step_results AS
SELECT scope.requested, o.batch_no, o.order_id, o.campaign_id, s.step_no,
       o.engineer_id, o.qa_id, s.work_start, s.work_end,
       m.process_id, p.process_name, s.yield_pct, m.yield_lower_limit, m.yield_upper_limit,
       format('%s 수율 %s, 하한 %s 아래', p.process_name, s.yield_pct, m.yield_lower_limit) AS deviation_summary,
       sp.alerts, sp.incident_no, sp.baseline_batch, sp.closed,
       sp.alerts AND s.yield_pct < m.yield_lower_limit AS needs_alert,
       n.notification_id, n.notification_type, n.created_at AS notified_at,
       n.yield_pct AS notified_yield, n.yield_lower_limit AS notified_lower_limit,
       i.incident_id, i.status, i.compare_batch_count, i.compare_avg_yield
FROM seed_batch_scope scope JOIN manufacturing_order o ON o.batch_no=scope.batch
JOIN seed_batch_spec sp ON sp.batch=o.batch_no
JOIN br_step s USING (order_id)
JOIN mo_step m USING (order_id,step_no) JOIN process p USING (process_id)
LEFT JOIN notification n ON (n.order_id,n.step_no,n.recipient_id)=(s.order_id,s.step_no,o.engineer_id)
                        AND n.notification_type='수율 일탈'
LEFT JOIN incident_report i ON (i.order_id,i.step_no)=(s.order_id,s.step_no)
                           AND i.incident_type='수율 일탈' AND i.incident_no=sp.incident_no
WHERE o.source_type='synthetic' AND s.step_no=3 AND p.process_name='타정';

-- 발생보고서를 만드는 배치(incident_no가 있는 배치)와 그 비교 배치의 수율
CREATE TEMP VIEW seed_incident_report AS
SELECT s.*, prev.yield_pct AS baseline_yield
FROM seed_step_results s LEFT JOIN seed_step_results prev
  ON prev.batch_no=s.baseline_batch AND prev.campaign_id=s.campaign_id AND prev.process_id=s.process_id
WHERE s.incident_no IS NOT NULL AND s.needs_alert;

-- 발생보고서 초안 칸. 적재할 때와 빠진 칸을 보충할 때 같은 값을 쓴다. 원인은 적지 않는다(RCA가 조사).
CREATE TEMP VIEW seed_incident_draft AS
SELECT s.requested, s.order_id, s.step_no, s.incident_id, s.notified_at AS reported_at,
       '타정 공정팀' AS department,
       format('수율 %s%%로 하한 %s%%에 %s%%p 미달. 원인은 RCA에서 조사한다.',
              s.yield_pct, s.yield_lower_limit, s.yield_lower_limit - s.yield_pct) AS initial_assessment,
       CASE WHEN w.first_at IS NULL THEN '해당 배치 출하 보류 후 타정 기록 확인'
            ELSE format('해당 배치 출하 보류. 배출력이 비교 배치 최대값(%s N)을 넘은 %s~%s 생산분을 우선 보류하고 타정 기록 확인',
                        trim(trailing '.' from trim(trailing '0' from w.baseline_max::text)),
                        to_char(w.first_at,'HH24:MI'), to_char(w.last_at,'HH24:MI')) END AS initial_action,
       s.notified_at AS initial_action_from, '출하 보류 및 격리' AS disposition,
       s.engineer_id AS initial_action_person_id
FROM seed_incident_report s
LEFT JOIN LATERAL (
    SELECT b.baseline_max, min(l.observed_at) AS first_at, max(l.observed_at) AS last_at
    FROM (SELECT max(ejection) AS baseline_max FROM seed_tableting_log WHERE batch=s.baseline_batch) b
    JOIN seed_tableting_log l ON l.batch=s.batch_no AND l.ejection > b.baseline_max
    GROUP BY b.baseline_max
) w ON true;

CREATE TEMP VIEW seed_missing_alerts AS
SELECT s.batch_no, v.item
FROM seed_step_results s
CROSS JOIN LATERAL (VALUES ('notification', s.notification_id),
                           ('incident_report', s.incident_id)) v(item, id)
WHERE s.needs_alert AND v.id IS NULL
  AND (v.item='notification' OR s.incident_no IS NOT NULL);

CREATE TEMP VIEW seed_alert_conflicts AS
SELECT s.batch_no AS batch, v.item, to_jsonb(v.expected) AS expected, to_jsonb(v.actual) AS actual
FROM seed_step_results s
CROSS JOIN LATERAL (VALUES ('notification.yield_pct',s.yield_pct,s.notified_yield),
                           ('notification.yield_lower_limit',s.yield_lower_limit,s.notified_lower_limit)
) AS v(item,expected,actual)
WHERE s.alerts AND s.notification_id IS NOT NULL
  AND v.expected IS DISTINCT FROM v.actual;

-- 제조지시가 있는 배치의 IPC를 삽입 전후에 같은 기준으로 대조한다.
CREATE TEMP VIEW seed_order_ipc AS
SELECT b.requested, o.order_id, r.batch, r.item_code, r.test_seq,
       r.measured_value, r.tested_at, r.detail::text AS result_text
FROM powder_ipc r JOIN seed_batch_scope b USING (batch)
JOIN manufacturing_order o ON o.batch_no=r.batch;

CREATE TEMP VIEW seed_ipc_differences AS
WITH expected_ipc AS (
    SELECT batch, item_code, test_seq, measured_value, tested_at, result_text FROM seed_order_ipc
), actual_ipc AS (
    SELECT b.batch, i.item_code, a.test_seq, a.measured_value, a.tested_at, a.result_text
    FROM seed_batch_scope b JOIN manufacturing_order o ON o.batch_no=b.batch
    JOIN br_ipc_result a ON a.order_id=o.order_id AND a.step_no=3
    JOIN ipc_item i USING (ipc_item_id) JOIN seed_ipc_items e USING (item_code)
)
SELECT batch, test_seq AS seq, item_code AS item, to_jsonb(e) AS expected, to_jsonb(a) AS actual,
       a.batch IS NULL AS missing
FROM expected_ipc e FULL JOIN actual_ipc a USING (batch,item_code,test_seq)
WHERE e.batch IS NULL OR a.batch IS NULL
   OR (e.measured_value,e.tested_at,e.result_text) IS DISTINCT FROM
      (a.measured_value,a.tested_at,a.result_text);

-- 제조지시가 있는 배치의 타정 요약을 CSV에서 계산한 값과 대조한다. 요약 행이 없으면 missing이다.
CREATE TEMP VIEW seed_summary_differences AS
SELECT b.batch, v.item, v.expected, v.actual, t.order_id IS NULL AS missing
FROM seed_batch_scope b JOIN manufacturing_order o ON o.batch_no=b.batch
JOIN seed_tableting_summary e USING (batch)
LEFT JOIN br_tableting_summary t ON t.order_id=o.order_id AND t.step_no=3
CROSS JOIN LATERAL (VALUES
    ('tableting_summary.tbl_speed_mean',to_jsonb(e.tbl_speed_mean),to_jsonb(t.tbl_speed_mean)),
    ('tableting_summary.fom_mean',to_jsonb(e.fom_mean),to_jsonb(t.fom_mean)),
    ('tableting_summary.main_comp_force_mean',to_jsonb(e.main_comp_force_mean),to_jsonb(t.main_comp_force_mean)),
    ('tableting_summary.main_comp_force_sd',to_jsonb(e.main_comp_force_sd),to_jsonb(t.main_comp_force_sd)),
    ('tableting_summary.main_comp_force_median',to_jsonb(e.main_comp_force_median),to_jsonb(t.main_comp_force_median)),
    ('tableting_summary.pre_comp_force_mean',to_jsonb(e.pre_comp_force_mean),to_jsonb(t.pre_comp_force_mean)),
    ('tableting_summary.tbl_fill_mean',to_jsonb(e.tbl_fill_mean),to_jsonb(t.tbl_fill_mean)),
    ('tableting_summary.tbl_fill_sd',to_jsonb(e.tbl_fill_sd),to_jsonb(t.tbl_fill_sd)),
    ('tableting_summary.stiffness_mean',to_jsonb(e.stiffness_mean),to_jsonb(t.stiffness_mean)),
    ('tableting_summary.stiffness_max',to_jsonb(e.stiffness_max),to_jsonb(t.stiffness_max)),
    ('tableting_summary.stiffness_min',to_jsonb(e.stiffness_min),to_jsonb(t.stiffness_min)),
    ('tableting_summary.ejection_mean',to_jsonb(e.ejection_mean),to_jsonb(t.ejection_mean)),
    ('tableting_summary.ejection_max',to_jsonb(e.ejection_max),to_jsonb(t.ejection_max)),
    ('tableting_summary.ejection_min',to_jsonb(e.ejection_min),to_jsonb(t.ejection_min)),
    ('tableting_summary.srel_production_mean',to_jsonb(e.srel_production_mean),to_jsonb(t.srel_production_mean)),
    ('tableting_summary.srel_production_max',to_jsonb(e.srel_production_max),to_jsonb(t.srel_production_max)),
    ('tableting_summary.weekend_run',to_jsonb(e.weekend_run),to_jsonb(t.weekend_run))
) v(item,expected,actual)
WHERE v.expected IS DISTINCT FROM v.actual;

-- 기존 제조지시가 있는 배치만 검사한다. 순번이 같은 추가 장비 기록도 추가 행으로 센다.
CREATE TEMP TABLE seed_differences ON COMMIT DROP AS
WITH existing AS (
    SELECT b.batch, b.code, b.campaign, b.source_type, b.batch_size, b.chipped, b.good_qty, b.yield_pct, b.lower_limit,
           b.first_at, b.last_at,
           o.order_id AS stored_id, o.source_type AS stored_source, o.batch_size AS stored_size,
           o.engineer_id, o.qa_id,
           o.batch_size_unit, p.product_code, c.campaign_no
    FROM import_batches b JOIN manufacturing_order o ON o.batch_no=b.batch
    JOIN product_standard ps USING (ps_id) JOIN product p USING (product_id)
    JOIN campaign c USING (campaign_id)
), expected_log AS (
    SELECT l.* FROM seed_tableting_log l JOIN existing USING (batch)
), actual_log AS (
    SELECT b.batch, l.sample_seq, l.observed_at, l.observed_at_precision,
           l.tbl_speed,l.fom,l.main_comp,l.pre_comp,l.tbl_fill,l.main_cyl_height,
           l.pre_cyl_height,l.stiffness,l.ejection,l.srel,
           l.produced,l.waste,l.tbl_cyl_height,
           row_number() OVER (PARTITION BY b.batch,l.sample_seq ORDER BY l.equipment_id) AS occurrence
    FROM existing b JOIN br_tableting_log l ON l.order_id=b.stored_id AND l.step_no=3
), logs AS (
    SELECT coalesce(e.batch,a.batch) AS batch,coalesce(e.sample_seq,a.sample_seq) AS seq,
           to_jsonb(e)-'sample_seq'-'batch' AS expected,
           to_jsonb(a)-'sample_seq'-'batch'-'occurrence' AS actual
    FROM expected_log e FULL JOIN actual_log a
      ON (e.batch,e.sample_seq)=(a.batch,a.sample_seq) AND a.occurrence=1
), summaries AS (
    SELECT b.batch, v.item, v.expected, v.actual
    FROM existing b
    LEFT JOIN mo_step m ON m.order_id=b.stored_id AND m.step_no=3
    LEFT JOIN process p ON p.process_id=m.process_id
    LEFT JOIN br_step s ON s.order_id=b.stored_id AND s.step_no=3
    LEFT JOIN batch_record r ON r.order_id=b.stored_id
    LEFT JOIN LATERAL (
        SELECT sum(loss_qty) AS chipped FROM br_step_loss
        WHERE order_id=b.stored_id AND step_no=3 AND loss_type='깨짐'
          AND scope_type='STEP_TOTAL' AND loss_unit='정'
    ) loss ON true
    CROSS JOIN LATERAL (VALUES
        ('product_code',to_jsonb(b.code),to_jsonb(b.product_code)),
        ('campaign_no',to_jsonb(b.campaign),to_jsonb(b.campaign_no)),
        ('source_type',to_jsonb(b.source_type),to_jsonb(b.stored_source)),
        ('batch_size',to_jsonb(b.batch_size),to_jsonb(b.stored_size)),
        ('batch_size_unit',to_jsonb('정'::text),to_jsonb(b.batch_size_unit)),
        ('chipped',to_jsonb(b.chipped),to_jsonb(loss.chipped)),
        ('actual_output',to_jsonb(b.good_qty),to_jsonb(s.actual_output)),
        ('work_start',to_jsonb(b.first_at),to_jsonb(s.work_start)),
        ('verifier_id',to_jsonb(:seed_qa_id),to_jsonb(s.verifier_id)),
        ('engineer_id',to_jsonb(:seed_engineer_id),to_jsonb(b.engineer_id)),
        ('qa_id',to_jsonb(:seed_qa_id),to_jsonb(b.qa_id)),
        ('equipment_id',to_jsonb(ARRAY[(SELECT equipment_id FROM equipment WHERE equipment_name=:'seed_equipment_name')]),
            to_jsonb(ARRAY(SELECT eq.equipment_id FROM br_step_equipment eq
                           WHERE eq.order_id=b.stored_id AND eq.step_no=3 ORDER BY eq.equipment_id))),
        ('work_end',to_jsonb(b.last_at),to_jsonb(s.work_end)),
        ('yield_basis_qty',to_jsonb(b.batch_size),to_jsonb(s.yield_basis_qty)),
        ('yield_basis_unit',to_jsonb('정'::text),to_jsonb(s.yield_basis_unit)),
        ('yield_basis_type',to_jsonb('제조지시 수량'::text),to_jsonb(s.yield_basis_type)),
        ('yield_pct',to_jsonb(round(b.yield_pct,3)),to_jsonb(s.yield_pct)),
        ('batch_yield',to_jsonb(round(b.yield_pct,2)),to_jsonb(r.batch_yield)),
        ('yield_lower_limit',to_jsonb(round(b.lower_limit,3)),to_jsonb(m.yield_lower_limit)),
        ('yield_upper_limit',to_jsonb(100),to_jsonb(m.yield_upper_limit)),
        ('process_id',to_jsonb(1),to_jsonb(m.process_id)),
        ('process_name',to_jsonb('타정'::text),to_jsonb(p.process_name))
    ) v(item,expected,actual)
), differences AS (
    SELECT batch,seq,'타정 기록' AS item,expected,actual FROM logs WHERE expected IS NULL OR actual IS NULL
    UNION ALL
    SELECT batch,seq,e.key,e.value,actual->e.key
    FROM logs CROSS JOIN LATERAL jsonb_each(expected) e
    WHERE expected <> actual AND e.value IS DISTINCT FROM actual->e.key
    UNION ALL
    SELECT batch,NULL,item,expected,actual FROM summaries WHERE expected IS DISTINCT FROM actual
    UNION ALL
    SELECT '공통',NULL,item,expected,actual FROM seed_ipc_conflicts
    UNION ALL
    SELECT batch,NULL,item,expected,actual FROM seed_alert_conflicts
    UNION ALL
    SELECT batch_no,NULL,'incident_report.compare_batch_count',to_jsonb(1),to_jsonb(compare_batch_count)
    FROM seed_incident_report WHERE incident_id IS NOT NULL AND compare_batch_count IS DISTINCT FROM 1
    UNION ALL
    SELECT batch_no,NULL,'incident_report.compare_avg_yield','"필수"'::jsonb,NULL::jsonb
    FROM seed_incident_report WHERE incident_id IS NOT NULL AND compare_avg_yield IS NULL
    UNION ALL
    SELECT d.batch,d.seq,d.item,d.expected,d.actual
    FROM seed_ipc_differences d JOIN seed_batch_scope b USING (batch)
    WHERE NOT (:'run_backfill'::boolean AND b.requested AND d.missing)
    UNION ALL
    SELECT d.batch,NULL,d.item,d.expected,d.actual
    FROM seed_summary_differences d JOIN seed_batch_scope b USING (batch)
    WHERE NOT (:'run_backfill'::boolean AND b.requested AND d.missing)
)
SELECT DISTINCT ON (batch,item) batch,item,count(*) OVER (PARTITION BY batch,item) AS differences,
       seq AS first_seq,expected,actual
FROM differences ORDER BY batch,item,seq;

\if :audit_only
    SELECT batch, item, differences, first_seq, expected, actual FROM seed_differences
    UNION ALL
    SELECT batch_no, item, 1, NULL, 'true'::jsonb, 'false'::jsonb FROM seed_missing_alerts
    ORDER BY batch,item;
    SELECT batch FROM import_batches WHERE batch NOT IN (SELECT batch_no FROM manufacturing_order) ORDER BY batch;
    -- 독립 비교시험은 제조지시 대신 같은 제품·캠페인으로 연결한다.
    SELECT t.code, t.campaign, t.batch AS trial_batch, t.comparison_id, t.handling,
           t.feed_moisture_pct, t.trial_peak_ejection_n, t.trial_chipped, t.trial_examined
    FROM trace_common_fields t JOIN (SELECT DISTINCT code, campaign FROM import_batches) b USING (code, campaign)
    WHERE t.record_type='trial'
    ORDER BY t.code, t.batch, t.handling;
    ROLLBACK;
\else
    DO $$
    DECLARE d record;
    BEGIN
        SELECT * INTO d FROM seed_differences ORDER BY batch,item LIMIT 1;
        IF FOUND THEN
            RAISE EXCEPTION '배치 %, 항목 %, 불일치 %건, 첫 순번 %, 기대값 %, 실제값 %',
                d.batch,d.item,d.differences,d.first_seq,d.expected,d.actual;
        END IF;
    END $$;
\if :run_seed
\if :require_stored_baseline
DO $$
DECLARE missing record;
BEGIN
    SELECT sp.batch, sp.baseline_batch INTO missing
    FROM seed_batch_spec sp JOIN seed_batch_scope b ON b.batch=sp.batch AND b.requested
    WHERE sp.baseline_batch IS NOT NULL
      AND NOT EXISTS (SELECT FROM manufacturing_order o WHERE o.batch_no=sp.baseline_batch)
    ORDER BY sp.batch LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %의 비교 배치 %을 먼저 적재하거나 함께 지정하세요', missing.batch, missing.baseline_batch;
    END IF;
END $$;
\endif
\if :run_recovery
DO $$
DECLARE missing_items text; incident_batches text;
BEGIN
    SELECT string_agg(DISTINCT a.item, ', ' ORDER BY a.item), string_agg(DISTINCT a.batch_no, ', ')
    INTO missing_items, incident_batches
    FROM seed_missing_alerts a JOIN seed_batch_spec sp ON sp.batch=a.batch_no
    WHERE sp.incident_no IS NOT NULL;
    IF missing_items IS NOT NULL THEN
        RAISE EXCEPTION '배치 %: % 누락. 앞 단계를 다시 실행하세요.', incident_batches, missing_items;
    END IF;
END $$;
\endif
DELETE FROM import_batches b USING manufacturing_order o WHERE o.batch_no = b.batch;
SELECT EXISTS (SELECT FROM import_batches) AS has_new \gset
-- 인증 정보는 백엔드에서 사용하는 Argon2id 해시를 외부에서 받는다.
-- 해시가 없거나 잘못되면 로그인할 수 없는 계정이 생기므로 적재하지 않는다 (이미 비밀번호가 있는 계정은 그대로 둔다).
\set engineer_hash ''
\set qa_hash ''
\getenv engineer_hash SEED_ENGINEER_PWD_HASH
\getenv qa_hash SEED_QA_PWD_HASH
SELECT bool_or(p.pwd_hash IS NULL AND v.hash NOT LIKE '$argon2id$%') AS hash_missing
FROM (VALUES (:seed_engineer_id, :'engineer_hash'), (:seed_qa_id, :'qa_hash')) v(person_id, hash)
LEFT JOIN people p USING (person_id)
\gset
\if :hash_missing
    DO $$ BEGIN RAISE EXCEPTION '.env의 SEED_ENGINEER_PWD_HASH와 SEED_QA_PWD_HASH에 Argon2id 해시를 작은따옴표로 감싸 넣으세요'; END $$;
\endif
INSERT INTO people AS p (person_id, role, person_name, login_id, pwd_hash, department)
VALUES (:seed_engineer_id, '공정 엔지니어', '김민준', 'pro', nullif(:'engineer_hash',''), '타정 공정팀'),
       (:seed_qa_id, '품질 담당자', '이서연', 'qa', nullif(:'qa_hash',''), '품질보증팀')
ON CONFLICT (person_id) DO UPDATE SET pwd_hash = coalesce(p.pwd_hash, excluded.pwd_hash),
    person_name = coalesce(p.person_name, excluded.person_name),
    department = coalesce(p.department, excluded.department)
WHERE (p.role,p.login_id) = (excluded.role,excluded.login_id);
-- 충돌 조건에 걸려 건너뛴 계정은 INSERT의 처리 행 수에 포함되지 않는다.
SELECT :ROW_COUNT <> 2 AS account_conflict \gset
\if :account_conflict
    DO $$ BEGIN RAISE EXCEPTION '시드 담당자 ID가 기존 계정과 충돌합니다'; END $$;
\endif

\if :has_new
-- 공정 순서(step_no)는 칭량 → 혼합 → 타정 → 코팅 → 포장이다. CSV에 있는 공정은 타정(step_no 3)뿐이라
-- 나머지 공정의 작업 시각과 수율 하한·상한은 시연용 합성값이고, 수율은 기록하지 않는다(NULL).
CREATE TEMP TABLE seed_process ON COMMIT DROP AS
SELECT * FROM (VALUES (1,2,'칭량'), (2,3,'혼합'), (3,1,'타정'), (4,4,'코팅'), (5,5,'포장'))
    v(step_no,process_id,process_name);
INSERT INTO process (process_id, process_name)
SELECT process_id, process_name FROM seed_process ON CONFLICT (process_id) DO NOTHING;
DO $$ BEGIN
    IF EXISTS (SELECT FROM process p JOIN seed_process e USING (process_id)
               WHERE p.process_name <> e.process_name) THEN
        RAISE EXCEPTION '시드 공정 ID(1~5)가 다른 공정에 사용 중입니다';
    END IF;
END $$;
INSERT INTO equipment (equipment_name)
SELECT :'seed_equipment_name' WHERE NOT EXISTS (SELECT FROM equipment WHERE equipment_name=:'seed_equipment_name');
SELECT (SELECT equipment_id FROM equipment WHERE equipment_name=:'seed_equipment_name') AS equipment_id \gset import_

INSERT INTO product (product_code, product_name, dosage_form, description)
SELECT DISTINCT code, '테스트 제품 ' || code, '정제', '적재 검증용' FROM import_batches
ON CONFLICT (product_code) DO NOTHING;
INSERT INTO product_standard
    (product_id, indications, dosage_admin, standard_batch_size, batch_size_unit, written_date)
SELECT DISTINCT p.product_id, '테스트', '테스트', b.batch_size, '정', DATE '2020-01-01'
FROM import_batches b JOIN product p ON p.product_code = b.code
WHERE NOT EXISTS (SELECT FROM product_standard ps WHERE ps.product_id = p.product_id
                  AND ps.standard_batch_size = b.batch_size AND ps.batch_size_unit = '정'
                  AND ps.written_date = DATE '2020-01-01');
-- 제품 17의 144는 끝난 캠페인, 제품 13의 920013은 운영 중인 캠페인이다 (수율 대시보드는 운영 중만 보여 준다).
INSERT INTO campaign (campaign_no, status)
SELECT DISTINCT campaign, CASE campaign WHEN '144' THEN '종료' ELSE '운영 중' END
FROM import_batches ON CONFLICT DO NOTHING;

WITH orders AS (
    INSERT INTO manufacturing_order
        (batch_no, campaign_id, ps_id, batch_size, batch_size_unit, source_type, instructor_id, instructed_date,
         engineer_id, qa_id)
    SELECT b.batch, c.campaign_id, ps.ps_id, b.batch_size, '정', b.source_type, :seed_engineer_id, b.first_at::date - 1,
           :seed_engineer_id, :seed_qa_id
    FROM import_batches b JOIN product p ON p.product_code = b.code
    JOIN product_standard ps ON ps.product_id = p.product_id AND ps.standard_batch_size = b.batch_size
        AND ps.batch_size_unit = '정' AND ps.written_date = DATE '2020-01-01'
    JOIN campaign c ON c.campaign_no = b.campaign
    RETURNING batch_no, order_id
)
UPDATE import_batches b SET order_id = o.order_id FROM orders o WHERE b.batch = o.batch_no;
INSERT INTO mo_step (order_id,step_no,process_id,yield_lower_limit,yield_upper_limit)
SELECT order_id,step_no,process_id,lower_limit,100 FROM import_batches CROSS JOIN seed_process;
INSERT INTO batch_record (order_id,recorder_id,mfg_date,batch_yield)
SELECT order_id,:seed_engineer_id,last_at::date,yield_pct FROM import_batches;
INSERT INTO br_step (order_id,step_no,operator_id,verifier_id,work_desc,actual_output,yield_pct,
                     work_start,work_end,yield_basis_qty,yield_basis_unit,yield_basis_type,yield_out_reason)
SELECT order_id,3,:seed_engineer_id,:seed_qa_id,'타정 및 깨짐 선별',good_qty,yield_pct,
       first_at,last_at,batch_size,'정','제조지시 수량',
       CASE WHEN yield_pct < lower_limit THEN '깨짐 선별 후 수율 하한 미달' END
FROM import_batches;
-- 칭량·혼합은 타정 전에 끝났다. 코팅·포장은 정상 배치와 출하를 승인해 종결한 717만 끝났고,
-- 일탈 사건이 열려 있는 851과 가장 최근 배치 852는 아직 시작하지 않았다.
INSERT INTO br_step (order_id,step_no,operator_id,verifier_id,work_desc,work_start,work_end)
SELECT b.order_id,p.step_no,:seed_engineer_id,:seed_qa_id,p.process_name,
       t.at + make_interval(hours => w.from_hour), t.at + make_interval(hours => w.to_hour)
FROM import_batches b
CROSS JOIN seed_process p
JOIN (VALUES (1,-6,-5), (2,-4,-1), (4,2,6), (5,8,12)) w(step_no,from_hour,to_hour) USING (step_no)
CROSS JOIN LATERAL (
    SELECT CASE WHEN p.step_no < 3 THEN b.first_at
                WHEN b.batch = '717' THEN timestamp '2020-09-08 11:00'
                ELSE b.last_at END AS at
) t
WHERE p.step_no < 3 OR b.batch NOT IN ('851','852');
INSERT INTO br_step_equipment (order_id, step_no, equipment_id)
SELECT order_id, 3, :'import_equipment_id'::integer FROM import_batches;

INSERT INTO br_tableting_log (
    order_id, step_no, equipment_id, sample_seq, observed_at, observed_at_precision,
    tbl_speed, fom, main_comp, pre_comp, tbl_fill, main_cyl_height, pre_cyl_height,
    stiffness, ejection, srel, produced, waste, tbl_cyl_height
)
SELECT b.order_id, 3, :'import_equipment_id'::integer, l.sample_seq, l.observed_at, l.observed_at_precision,
       l.tbl_speed, l.fom, l.main_comp, l.pre_comp, l.tbl_fill, l.main_cyl_height, l.pre_cyl_height,
       l.stiffness, l.ejection, l.srel, l.produced, l.waste, l.tbl_cyl_height
FROM seed_tableting_log l JOIN import_batches b USING (batch);
INSERT INTO br_step_loss (loss_seq,step_no,order_id,loss_type,loss_qty,loss_unit,scope_type,source_ref)
SELECT 1,3,order_id,'깨짐',chipped,'정','STEP_TOTAL',
       format('data/csv/%s_powder_trace.csv · chipping_reject_qty_interval',code)
FROM import_batches;
\endif
\endif

-- 같은 제품의 시나리오 배치는 같은 주성분 로트를 쓴다 (원료 로트·배합 동일 가설을 기각하는 근거).
-- 로트 번호는 합성값이다. 요청 배치 중 제조지시가 있는 배치만 적재하고, 이미 있는 행은 건드리지 않는다.
CREATE TEMP TABLE seed_api_lots ON COMMIT DROP AS
SELECT r.record_id, sp.code, 'DEMO-' || sp.code || '-API-01' AS lot_no,
       format('시연 주성분 (제품 %s)', sp.code) AS material_name
FROM seed_batch_scope sc
JOIN seed_batch_spec sp ON sp.batch = sc.batch
JOIN manufacturing_order o ON o.batch_no = sc.batch
JOIN batch_record r ON r.order_id = o.order_id
WHERE sc.requested AND (:'run_seed'::boolean OR :'run_backfill'::boolean);
INSERT INTO material (material_name, is_active_ingredient)
SELECT DISTINCT l.material_name, true FROM seed_api_lots l
WHERE NOT EXISTS (SELECT FROM material m WHERE m.material_name = l.material_name);
INSERT INTO material_lot (material_lot_no, material_id)
SELECT DISTINCT l.lot_no, m.material_id
FROM seed_api_lots l JOIN material m ON m.material_name = l.material_name
ON CONFLICT DO NOTHING;
INSERT INTO br_material_usage (record_id, material_lot_no, material_id)
SELECT l.record_id, l.lot_no, m.material_id
FROM seed_api_lots l JOIN material m ON m.material_name = l.material_name
ON CONFLICT DO NOTHING;

INSERT INTO ipc_item (item_code, item_name, unit, process_id)
SELECT e.item_code,e.item_name,e.unit,e.process_id FROM seed_ipc_items e
WHERE NOT EXISTS (SELECT FROM ipc_item i WHERE i.item_code=e.item_code)
  AND (:'run_seed'::boolean OR EXISTS (
      SELECT FROM seed_order_ipc r WHERE r.requested AND r.item_code=e.item_code
  ))
ON CONFLICT (item_code) DO NOTHING;
DO $$ BEGIN
    IF EXISTS (SELECT FROM seed_ipc_conflicts) THEN
        RAISE EXCEPTION '시드 IPC 코드가 기존 공정 또는 단위와 충돌합니다';
    END IF;
END $$;

INSERT INTO br_ipc_result (order_id, step_no, test_seq, ipc_item_id, measured_value, tested_at, result_text)
SELECT r.order_id, 3, r.test_seq, i.ipc_item_id, r.measured_value, r.tested_at, r.result_text
FROM seed_order_ipc r JOIN ipc_item i USING (item_code)
WHERE r.requested AND (:'run_backfill'::boolean OR EXISTS (SELECT FROM import_batches b WHERE b.batch=r.batch))
ON CONFLICT (test_seq,step_no,order_id,ipc_item_id) DO NOTHING;
DO $$ BEGIN
    IF EXISTS (SELECT FROM seed_ipc_differences) THEN
        RAISE EXCEPTION 'IPC 적재 후 CSV와 다른 기록이 있습니다';
    END IF;
END $$;

INSERT INTO br_tableting_summary (
    order_id, step_no, tbl_speed_mean, fom_mean, main_comp_force_mean, main_comp_force_sd,
    main_comp_force_median, pre_comp_force_mean, tbl_fill_mean, tbl_fill_sd, stiffness_mean,
    stiffness_max, stiffness_min, ejection_mean, ejection_max, ejection_min,
    srel_production_mean, srel_production_max, weekend_run
)
SELECT o.order_id, 3, s.tbl_speed_mean, s.fom_mean, s.main_comp_force_mean, s.main_comp_force_sd,
       s.main_comp_force_median, s.pre_comp_force_mean, s.tbl_fill_mean, s.tbl_fill_sd, s.stiffness_mean,
       s.stiffness_max, s.stiffness_min, s.ejection_mean, s.ejection_max, s.ejection_min,
       s.srel_production_mean, s.srel_production_max, s.weekend_run
FROM seed_tableting_summary s JOIN seed_batch_scope b USING (batch)
JOIN manufacturing_order o ON o.batch_no=s.batch
WHERE b.requested AND (:'run_backfill'::boolean OR EXISTS (SELECT FROM import_batches i WHERE i.batch=s.batch))
ON CONFLICT (step_no, order_id) DO NOTHING;
DO $$ BEGIN
    IF EXISTS (SELECT FROM seed_summary_differences) THEN
        RAISE EXCEPTION '타정 요약 적재 후 CSV와 다른 기록이 있습니다';
    END IF;
END $$;

-- 실제 타정 수율이 하한에 미달하면 배치 담당 공정 엔지니어·품질 담당자에게 알림을 만든다 (발생보고서 버튼).
-- 종결된 사건의 알림은 작업이 끝난 때 온 것으로 둔다. 이미 있는 알림은 그대로 둔다 (dedup).
\if :run_seed
INSERT INTO notification (
    notification_type, title, summary, recipient_id, order_id, step_no, yield_pct, yield_lower_limit,
    created_at
)
SELECT '수율 일탈', format('수율 일탈, Batch %s', s.batch_no),
       s.deviation_summary,
       r.recipient_id, s.order_id, s.step_no, s.yield_pct, s.yield_lower_limit,
       CASE WHEN s.closed THEN s.work_end ELSE LOCALTIMESTAMP END
FROM seed_step_results s
CROSS JOIN LATERAL (VALUES (s.engineer_id), (s.qa_id)) AS r(recipient_id)
WHERE s.requested AND s.needs_alert AND r.recipient_id IS NOT NULL
ON CONFLICT ON CONSTRAINT notification_dedup_key DO NOTHING;
DO $$ BEGIN
    IF EXISTS (SELECT FROM seed_alert_conflicts) THEN
        RAISE EXCEPTION '기존 수율 일탈 알림의 수율 또는 하한이 타정 기록과 다릅니다';
    END IF;
END $$;

-- 담당자는 제조지시에서 복사한다. 엔지니어가 발생보고서를 승인하면 RCA가 시작된다. 사건 배치(seed_batch_spec.incident_no)만 준비하고 진행 상태는 보존한다.
DO $$
DECLARE missing record;
BEGIN
    SELECT batch_no, baseline_batch INTO missing FROM seed_incident_report
    WHERE requested AND baseline_yield IS NULL ORDER BY batch_no LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %과 같은 캠페인·공정의 비교 배치 % 수율이 필요합니다', missing.batch_no, missing.baseline_batch;
    END IF;
END $$;
INSERT INTO incident_report (
    incident_no, incident_type, occurred_from, occurred_to, discovered_at,
    compare_batch_count, compare_avg_yield, process_boundary, yield_lower_limit,
    yield_upper_limit, occurrence_detail, reporter_id, step_no, order_id, yield_calc_basis, status,
    reported_at, department, initial_assessment, initial_action, initial_action_from,
    disposition, initial_action_person_id, engineer_id, qa_id, equipment_id
)
SELECT s.incident_no, s.notification_type, s.work_start, s.work_end, s.notified_at,
       1, s.baseline_yield,
       s.process_name, s.yield_lower_limit,
       s.yield_upper_limit, s.deviation_summary, s.engineer_id, s.step_no, s.order_id, 'COUNT', '발생보고서 확인 중',
       d.reported_at, d.department, d.initial_assessment, d.initial_action, d.initial_action_from,
       d.disposition, d.initial_action_person_id, s.engineer_id, s.qa_id,
       (SELECT equipment_id FROM equipment WHERE equipment_name=:'seed_equipment_name')
FROM seed_incident_report s JOIN seed_incident_draft d ON (d.order_id,d.step_no)=(s.order_id,s.step_no)
WHERE s.requested AND s.notification_id IS NOT NULL AND s.incident_id IS NULL;
\ir closed_incident_717.sql
\endif

-- 보충 모드: 이미 있는 발생보고서의 비어 있는 초안 칸만 채운다. 사람이 적은 값은 덮어쓰지 않는다.
\if :run_backfill
UPDATE incident_report i SET
    reported_at = coalesce(i.reported_at, d.reported_at),
    department = coalesce(i.department, d.department),
    initial_assessment = coalesce(i.initial_assessment, d.initial_assessment),
    initial_action = coalesce(i.initial_action, d.initial_action),
    initial_action_from = coalesce(i.initial_action_from, d.initial_action_from),
    disposition = coalesce(i.disposition, d.disposition),
    initial_action_person_id = coalesce(i.initial_action_person_id, d.initial_action_person_id)
FROM seed_incident_draft d
WHERE d.requested AND i.incident_id = d.incident_id;
\endif

-- 이번 단계의 수율, 알림, 사건 상태를 함께 출력한다.
SELECT batch_no, yield_pct, yield_lower_limit, notification_id, incident_id, status
FROM seed_step_results WHERE requested ORDER BY batch_no;

COMMIT;
\endif
-- 같은 psql 세션에서 여러 파일을 이어 실행해도 이전 실행의 값이 남지 않게 지운다.
\unset required_batches
\unset check_batches
\unset seeding
\unset stored_baselines
\unset require_stored_baseline
\unset missing_required
\unset has_new
\unset valid
\unset account_conflict
\unset import_equipment_id
\unset engineer_hash
\unset qa_hash
\unset hash_missing
\unset outdated_schema
\unset powder_os
\unset windows_client
\unset at_repo_root
\unset wf_load_17
\unset wf_load_13
\unset run_initial
\unset run_incident
\unset run_recovery
\unset run_invalid
\unset run_backfill
\unset run_seed
\unset run_prepare_schema
\unset run_empty_schema
\unset seed_engineer_id
\unset seed_qa_id
\unset seed_equipment_name
\unset seed_batches
\unset audit_only
\unset backfill_missing
\unset backfill_missing_ipc
\unset stage
