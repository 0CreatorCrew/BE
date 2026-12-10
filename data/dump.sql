-- 시연 데이터 적재. schema.sql을 적용한 DB에 한 번 실행하면 시연 준비가 끝난다.
--   docker compose up -d && docker compose run --rm seed
--   psql로 직접: data 폴더에서 SEED_ENGINEER_PWD_HASH·SEED_QA_PWD_HASH를 환경변수로 주고 psql -X -f dump.sql
-- 넣는 배치: 제품 17의 716·717(종결된 수율 일탈)·718, 제품 13의 850, 통계 비교용 과거 배치 704~715·838~849,
-- 운영 중 캠페인의 예정 배치 851~861(제조지시·공정 기준만, 기록 없음).
-- 캠페인: 704~715 = 143(종료), 716~718 = 144(종료), 838~849 = 920012(종료), 850~861 = 920013(운영 중, 12배치).
-- 851·852의 기록은 시연 API(POST /api/v1/demo/batches/{배치})가 같은 CSV로 예정 제조지시에 채우고, 삭제하면
-- 다시 예정으로 돌아간다. 배치 기록 규칙을 바꾸면
-- app/services/demo_source.py·demo_service.py도 같이 바꾼다 (tests/db/test_demo.py가 대조한다).
-- 전체가 한 트랜잭션이라 실패하면 아무것도 남지 않고, 이미 적재한 DB에서는 아무것도 하지 않는다.
\set ON_ERROR_STOP on
-- 시연 계정: 공정 엔지니어(pro)와 품질 담당자(qa). 모든 배치의 담당자다.
\set engineer_id 7
\set qa_id 8

-- ── 실행 전 검사 ──────────────────────────────────────────────────────────────
SELECT count(*) < 7 AS outdated_schema FROM information_schema.columns
WHERE table_schema = 'public' AND (table_name, column_name) IN (
    ('manufacturing_order','engineer_id'), ('manufacturing_order','qa_id'), ('people','department'),
    ('incident_report','qa_id'), ('capa_effectiveness_review','overall_judgment'),
    ('campaign','status'), ('capa_plan','report_approved_at'))
\gset
\if :outdated_schema
    DO $$ BEGIN RAISE EXCEPTION 'DB 스키마가 없거나 현재 data/schema.sql과 다릅니다. docker compose down -v 후 docker compose up -d로 DB를 다시 만들고 실행하세요 (기존 데이터는 삭제됩니다)'; END $$;
\endif

BEGIN;
SET LOCAL search_path = pg_temp, public;
-- CSV의 공장 기록과 API가 모두 KST다.
SET LOCAL TIME ZONE 'Asia/Seoul';
-- 시연 API(DemoRepository.lock)와 같은 잠금
SELECT pg_advisory_xact_lock(hashtextextended('powder_trace.seed', 0)) \g /dev/null

SELECT count(*) > 0 AS found,
       count(*) = 39 AND EXISTS (SELECT FROM ipc_item WHERE item_code = 'powder_tableting_raw') AS complete
FROM manufacturing_order
WHERE batch_no IN ('716','717','718','850')
   OR batch_no IN (SELECT g::text FROM generate_series(704, 715) g UNION ALL SELECT g::text FROM generate_series(838, 861) g
                   EXCEPT SELECT '850')
\gset seed_
\if :seed_complete
    ROLLBACK;
    \echo '이미 적재되어 있어 건너뜁니다.'
    \q
\endif
\if :seed_found
    DO $$ BEGIN RAISE EXCEPTION '이전 버전의 시연 데이터가 남아 있습니다. docker compose down -v 후 docker compose up -d로 DB를 다시 만들고 실행하세요 (기존 데이터는 삭제됩니다)'; END $$;
\endif

-- 백엔드에서 쓰는 Argon2id 해시를 외부에서 받는다. 없으면 로그인할 수 없는 계정이 생기므로 적재하지 않는다.
\set engineer_hash ''
\set qa_hash ''
\getenv engineer_hash SEED_ENGINEER_PWD_HASH
\getenv qa_hash SEED_QA_PWD_HASH
SELECT :'engineer_hash' NOT LIKE '$argon2id$%' OR :'qa_hash' NOT LIKE '$argon2id$%' AS hash_missing \gset
\if :hash_missing
    DO $$ BEGIN RAISE EXCEPTION '.env의 SEED_ENGINEER_PWD_HASH와 SEED_QA_PWD_HASH에 Argon2id 해시를 작은따옴표로 감싸 넣으세요'; END $$;
\endif

-- ── CSV 읽기 ─────────────────────────────────────────────────────────────────
-- 두 파일 모두 첫 헤더에 UTF-8 BOM이 있다. HEADER MATCH로 열 이름과 순서를 검사한다.
CREATE TEMP TABLE trace_common (
    U&"\FEFFtimestamp" text, campaign text, batch text, code text, tbl_speed text, fom text,
    main_comp text, tbl_fill text, "SREL" text, pre_comp text, produced text, waste text,
    cyl_main text, cyl_pre text, stiffness text, ejection text, sample_seq text,
    source_type text, reject_qty_interval text, record_type text, role text,
    handling text, temp_c text, rh_pct text, wait_min text, open_min text,
    initial_moisture_pct text, feed_moisture_pct text, trial_peak_ejection_n text,
    comparison_id text, outdoor_rh_pct text
) ON COMMIT DROP;
CREATE TEMP TABLE trace_container (
    container_id text, feed_until text, moisture_sample_at text, min_transit_run_min text,
    max_transit_run_min text, die_main_container_model text, die_main_share_model text,
    die_wettest_share_model text, die_moisture_model_pct text
) ON COMMIT DROP;
CREATE TEMP TABLE trace_17 (LIKE trace_common, LIKE trace_container) ON COMMIT DROP;
CREATE TEMP TABLE trace_13 (
    LIKE trace_common, approved_yield_lower_pct text, yield_spec_ref text, LIKE trace_container
) ON COMMIT DROP;

-- \copy는 psql의 작업 폴더에서 CSV를 읽는다. data 폴더와 저장소 루트 어디서 실행해도 된다.
\getenv seed_os OS
\if :{?seed_os}
    SELECT :'seed_os' = 'Windows_NT' AS windows_client \gset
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
\copy trace_17 FROM 'csv/17_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
\copy trace_13 FROM 'csv/13_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
\if :at_repo_root
    \cd ..
\endif
ALTER TABLE trace_17 RENAME COLUMN U&"\FEFFtimestamp" TO "timestamp";
ALTER TABLE trace_13 RENAME COLUMN U&"\FEFFtimestamp" TO "timestamp";

CREATE FUNCTION pg_temp.at(text) RETURNS timestamp LANGUAGE sql STABLE AS
$$ SELECT to_timestamp($1, 'DDMMYYYY HH24:MI')::timestamp $$;
CREATE FUNCTION pg_temp.num(text) RETURNS numeric LANGUAGE sql IMMUTABLE AS
$$ SELECT nullif(nullif($1, 'NULL'), '')::numeric $$;

-- 배치별 고정값. last_seq: CSV의 마지막 타정 순번(끝부분 누락 검사), containers: 용기 목록.
CREATE TEMP TABLE seed_spec ON COMMIT DROP AS
SELECT * FROM (VALUES
    ('716','17',2447,'716-A'),
    ('717','17',2546,'717-A,717-B,717-C,717-D,717-E'),
    ('718','17',2437,'718-A'),
    ('850','13',2139,'850-A')
) v(batch,code,last_seq,containers);

-- 한 행의 모든 열을 raw에 그대로 둔다. IPC 상세(result_text)에 넣어 CSV의 값을 하나도 버리지 않는다.
CREATE TEMP TABLE trace ON COMMIT DROP AS
SELECT x.batch, x.code, x.campaign, x.record_type, x.handling, pg_temp.at(x."timestamp") AS observed_at, x.raw
FROM (
    SELECT batch, code, campaign, record_type, handling, "timestamp", to_jsonb(t) AS raw FROM trace_17 t
    UNION ALL
    SELECT batch, code, campaign, record_type, handling, "timestamp", to_jsonb(t) FROM trace_13 t
) x;

CREATE TEMP TABLE sample ON COMMIT DROP AS
SELECT t.batch, t.code, t.campaign, (raw->>'sample_seq')::integer AS sample_seq, t.observed_at,
       pg_temp.num(raw->>'tbl_speed')::numeric(12,4) AS tbl_speed,
       pg_temp.num(raw->>'fom')::numeric(12,4) AS fom,
       pg_temp.num(raw->>'main_comp')::numeric(12,4) AS main_comp,
       pg_temp.num(raw->>'pre_comp')::numeric(12,4) AS pre_comp,
       pg_temp.num(raw->>'tbl_fill')::numeric(12,4) AS tbl_fill,
       pg_temp.num(raw->>'cyl_main')::numeric(12,4) AS main_cyl_height,
       pg_temp.num(raw->>'cyl_pre')::numeric(12,4) AS pre_cyl_height,
       pg_temp.num(raw->>'stiffness')::numeric(12,4) AS stiffness,
       pg_temp.num(raw->>'ejection')::numeric(12,4) AS ejection,
       pg_temp.num(raw->>'SREL')::numeric(12,4) AS srel,
       pg_temp.num(raw->>'produced')::integer AS produced,
       pg_temp.num(raw->>'waste')::integer AS waste,
       pg_temp.num(raw->>'reject_qty_interval')::integer AS rejected,
       t.raw
FROM trace t JOIN seed_spec USING (batch) WHERE t.record_type = 'tableting';

-- 용기별 투입 기록. container_feed 행이 없는 배치는 그 용기를 처음 쓴 타정 행에서 읽는다.
CREATE TEMP TABLE container ON COMMIT DROP AS
SELECT DISTINCT ON (t.batch, raw->>'container_id')
       t.batch, raw->>'container_id' AS container_id, pg_temp.at(raw->>'moisture_sample_at') AS tested_at,
       pg_temp.num(raw->>'feed_moisture_pct') AS moisture,
       pg_temp.num(raw->>'open_min') AS open_min, pg_temp.num(raw->>'wait_min') AS wait_min, t.raw
FROM trace t JOIN seed_spec USING (batch) WHERE t.record_type IN ('container_feed', 'tableting')
ORDER BY t.batch, raw->>'container_id', t.record_type, (raw->>'sample_seq')::integer;

-- ── CSV 검증 ─────────────────────────────────────────────────────────────────
DO $$
DECLARE bad record;
BEGIN
    WITH ordered AS (
        SELECT s.*, p.batch IS NULL AS no_production, e.code AS expected_code,
               row_number() OVER seq AS expected_seq, lag(s.observed_at) OVER seq AS previous_at,
               max(produced) OVER prior AS prior_produced, max(waste) OVER prior AS prior_waste
        FROM sample s JOIN seed_spec e ON e.batch = s.batch
        LEFT JOIN trace p ON (p.batch, p.code, p.campaign, p.record_type) = (s.batch, s.code, s.campaign, 'production')
        WINDOW seq AS (PARTITION BY s.batch ORDER BY sample_seq),
               prior AS (seq ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    ), checked AS (
        SELECT batch, sample_seq, expected_seq, CASE
            WHEN code <> expected_code THEN '제품 코드가 다릅니다'
            WHEN no_production THEN '제품 코드·캠페인이 같은 생산 행이 없습니다'
            WHEN sample_seq <> expected_seq THEN '타정 순번이 연속되지 않습니다'
            WHEN observed_at IS NULL OR observed_at < previous_at THEN '관측 시각이 없거나 이전 순번보다 이릅니다'
            WHEN rejected IS NULL OR rejected < 0 THEN '구간 선별 불량 수량이 없거나 음수입니다'
            WHEN produced IS NULL OR produced < coalesce(prior_produced, 0) THEN '누적 생산량이 없거나 줄었습니다'
            WHEN waste IS NULL OR waste < coalesce(prior_waste, 0) THEN '누적 폐기량이 없거나 줄었습니다'
            WHEN ARRAY[tbl_speed, fom, main_comp, pre_comp, tbl_fill, main_cyl_height, pre_cyl_height,
                       stiffness, ejection, srel] && ARRAY['NaN']::numeric[] THEN '측정값에 NaN이 있습니다'
        END AS reason
        FROM ordered
    )
    SELECT * INTO bad FROM checked WHERE reason IS NOT NULL ORDER BY batch, expected_seq LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %, 타정 순번 %: %', bad.batch, bad.sample_seq, bad.reason;
    END IF;

    SELECT e.batch, e.last_seq, max(s.sample_seq) AS actual INTO bad
    FROM seed_spec e LEFT JOIN sample s USING (batch)
    GROUP BY e.batch, e.last_seq HAVING max(s.sample_seq) IS DISTINCT FROM e.last_seq LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %: 타정 마지막 순번 불일치 (기대 %, 입력 %)', bad.batch, bad.last_seq, bad.actual;
    END IF;

    SELECT e.batch, e.containers,
           string_agg(c.container_id, ',' ORDER BY c.container_id COLLATE "C") AS actual INTO bad
    FROM seed_spec e LEFT JOIN container c USING (batch) GROUP BY e.batch, e.containers
    HAVING string_agg(c.container_id, ',' ORDER BY c.container_id COLLATE "C") IS DISTINCT FROM e.containers LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %: 용기 목록 불일치 (기대 %, 입력 %)', bad.batch, bad.containers, bad.actual;
    END IF;

    SELECT * INTO bad FROM container
    WHERE tested_at IS NULL OR open_min IS NULL OR wait_min IS NULL OR (moisture BETWEEN 0 AND 100) IS NOT TRUE LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '배치 %, 용기 %: 수분·측정 시각·개방·대기 시간을 확인하세요', bad.batch, bad.container_id;
    END IF;
END $$;

-- ── CSV에서 계산하는 값 ───────────────────────────────────────────────────────
-- 구간별 선별 불량은 더하고, 생산·폐기는 누적값이라 마지막 관측을 쓴다.
-- 수율 하한은 제품 13만 CSV에 있다. 제품 17은 717 보고서의 95.0%다.
CREATE TEMP TABLE batch ON COMMIT DROP AS
SELECT s.*, round(100.0 * s.good_qty / s.batch_size, 3) AS yield_pct,
       coalesce(pg_temp.num(p.raw->>'approved_yield_lower_pct'), 95.0) AS lower_limit,
       p.raw->>'source_type' AS source_type, NULL::integer AS order_id
FROM (
    SELECT batch, code, campaign, min(observed_at) AS first_at, max(observed_at) AS last_at,
           sum(rejected) AS rejected, max(waste) AS waste,
           max(produced) + max(waste) AS batch_size, max(produced) - sum(rejected) AS good_qty
    FROM sample GROUP BY batch, code, campaign
) s JOIN trace p USING (batch) WHERE p.record_type = 'production';
ALTER TABLE batch ADD PRIMARY KEY (batch);

-- 가동(타정 속도 > 0)·정지가 이어지는 구간. 60행(10분) 이상 이어진 첫 가동 구간부터 본생산이고, 그 전이 셋업이다.
CREATE TEMP TABLE segment ON COMMIT DROP AS
SELECT *, lead(start_at) OVER (PARTITION BY batch ORDER BY start_seq) - start_at AS until_next
FROM (
    SELECT batch, running, min(sample_seq) AS start_seq, min(observed_at) AS start_at, count(*) AS samples
    FROM (
        SELECT batch, sample_seq, observed_at, tbl_speed > 0 AS running,
               sample_seq - row_number() OVER (PARTITION BY batch, tbl_speed > 0 ORDER BY sample_seq) AS island
        FROM sample
    ) s GROUP BY batch, running, island
) g;
CREATE TEMP TABLE main_run ON COMMIT DROP AS
SELECT DISTINCT ON (batch) batch, start_seq, start_at
FROM segment WHERE running AND samples >= 60 ORDER BY batch, start_seq;
CREATE TEMP TABLE setup ON COMMIT DROP AS
SELECT m.batch, (extract(epoch FROM m.start_at - b.first_at) / 60)::integer AS setup_duration_min,
       g.setup_stop_min, g.production_stop_min, g.trial_run_count,
       l.startup_waste_count, l.fom_change, l.srel_startup_mean, l.startup_main_comp_force_mean,
       l.startup_tbl_fill_mean, l.startup_tbl_fill_range
FROM main_run m JOIN batch b USING (batch)
CROSS JOIN LATERAL (
    SELECT coalesce(sum(extract(epoch FROM until_next) / 60)
                    FILTER (WHERE NOT running AND start_seq < m.start_seq), 0)::integer AS setup_stop_min,
           coalesce(sum(extract(epoch FROM until_next) / 60)
                    FILTER (WHERE NOT running AND start_seq > m.start_seq), 0)::integer AS production_stop_min,
           count(*) FILTER (WHERE running AND start_seq < m.start_seq) AS trial_run_count
    FROM segment s WHERE s.batch = m.batch
) g
CROSS JOIN LATERAL (
    SELECT max(waste) AS startup_waste_count,
           count(*) FILTER (WHERE fom <> previous_fom) AS fom_change,
           round(avg(srel) FILTER (WHERE tbl_speed > 0), 4) AS srel_startup_mean,
           round(avg(main_comp) FILTER (WHERE tbl_speed > 0), 4) AS startup_main_comp_force_mean,
           round(avg(tbl_fill) FILTER (WHERE tbl_speed > 0), 4) AS startup_tbl_fill_mean,
           max(tbl_fill) FILTER (WHERE tbl_speed > 0) - min(tbl_fill) FILTER (WHERE tbl_speed > 0)
               AS startup_tbl_fill_range
    FROM (
        SELECT s.*, CASE WHEN fom > 0 THEN lag(fom) OVER (PARTITION BY fom > 0 ORDER BY sample_seq) END AS previous_fom
        FROM sample s WHERE s.batch = m.batch AND s.sample_seq < m.start_seq
    ) x
) l;

-- ── 기준 정보 ─────────────────────────────────────────────────────────────────
INSERT INTO people (person_id, role, person_name, login_id, pwd_hash, department)
VALUES (:engineer_id, '공정 엔지니어', '김민준', 'pro', :'engineer_hash', '타정 공정팀'),
       (:qa_id, '품질 담당자', '이서연', 'qa', :'qa_hash', '품질보증팀');
-- 공정 순서(step_no)는 칭량 → 혼합 → 타정 → 코팅 → 포장이다. CSV에 있는 공정은 타정(step_no 3)뿐이라
-- 나머지 공정의 작업 시각과 수율 하한·상한은 시연용 합성값이고, 수율은 기록하지 않는다(NULL).
CREATE TEMP TABLE seed_process ON COMMIT DROP AS
SELECT * FROM (VALUES (1,2,'칭량'), (2,3,'혼합'), (3,1,'타정'), (4,4,'코팅'), (5,5,'포장'))
    v(step_no,process_id,process_name);
INSERT INTO process (process_id, process_name) SELECT process_id, process_name FROM seed_process ORDER BY process_id;
INSERT INTO equipment (equipment_name) VALUES ('TP-01 회전식 타정기') RETURNING equipment_id \gset
INSERT INTO product (product_code, product_name, dosage_form, description)
SELECT code, '테스트 제품 ' || code, '정제', '적재 검증용' FROM (SELECT DISTINCT code FROM batch) c ORDER BY code DESC;
INSERT INTO product_standard (product_id, indications, dosage_admin, standard_batch_size, batch_size_unit, written_date)
SELECT DISTINCT p.product_id, '테스트', '테스트', b.batch_size, '정', DATE '2026-01-01'
FROM batch b JOIN product p ON p.product_code = b.code ORDER BY p.product_id;
-- CSV의 캠페인(144·920013)과 과거 배치(704~715·838~849)가 속한 바로 앞 캠페인(143·920012).
-- 앞 캠페인과 제품 17의 144는 끝났고, 제품 13의 920013만 운영 중이다 (수율 대시보드는 운영 중만 보여 준다).
INSERT INTO campaign (campaign_no, status)
SELECT campaign_no, status FROM (
    SELECT DISTINCT campaign AS campaign_no, CASE campaign WHEN '144' THEN '종료' ELSE '운영 중' END AS status
    FROM batch
    UNION ALL
    SELECT DISTINCT (campaign::bigint - 1)::text, '종료' FROM batch WHERE batch IN ('850','716')
) c ORDER BY campaign_no;
INSERT INTO ipc_item (item_code, item_name, unit, process_id)
VALUES ('powder_tableting_raw','타정 관측 원본',NULL,1),
       ('powder_container_moisture','용기 투입 시 수분','%',1),
       ('powder_container_open','용기 개방 시간','분',1),
       ('powder_container_wait','용기 대기 시간','분',1),
       ('powder_room_temp','작업실 온도','°C',1),
       ('powder_room_rh','작업실 상대습도','%',1),
       ('powder_outdoor_rh','외기 상대습도','%',1),
       ('powder_production','타정 생산 조건 기록',NULL,1),
       ('powder_trial_open_moisture','시험 개방 대기 수분','%',1),
       ('powder_trial_open_peak_ejection','시험 개방 대기 최대 배출력','N',1),
       ('powder_trial_closed_moisture','시험 밀폐 대기 수분','%',1),
       ('powder_trial_closed_peak_ejection','시험 밀폐 대기 최대 배출력','N',1);

-- ── 배치 716·717·718·850 ─────────────────────────────────────────────────────
WITH orders AS (
    INSERT INTO manufacturing_order
        (batch_no, campaign_id, ps_id, batch_size, batch_size_unit, source_type, instructor_id, instructed_date,
         engineer_id, qa_id)
    SELECT b.batch, c.campaign_id, ps.ps_id, b.batch_size, '정', b.source_type, :engineer_id, b.first_at::date - 1,
           :engineer_id, :qa_id
    FROM batch b JOIN product p ON p.product_code = b.code
    JOIN product_standard ps ON ps.product_id = p.product_id AND ps.standard_batch_size = b.batch_size
    JOIN campaign c ON c.campaign_no = b.campaign
    ORDER BY b.batch
    RETURNING batch_no, order_id
)
UPDATE batch b SET order_id = o.order_id FROM orders o WHERE b.batch = o.batch_no;
INSERT INTO mo_step (order_id, step_no, process_id, yield_lower_limit, yield_upper_limit)
SELECT order_id, step_no, process_id, lower_limit, 100 FROM batch CROSS JOIN seed_process;
INSERT INTO batch_record (order_id, recorder_id, mfg_date, batch_yield)
SELECT order_id, :engineer_id, last_at::date, yield_pct FROM batch ORDER BY order_id;
INSERT INTO br_step (order_id, step_no, operator_id, verifier_id, work_desc, actual_output, yield_pct,
                     work_start, work_end, yield_basis_qty, yield_basis_unit, yield_basis_type, yield_out_reason,
                     startup_waste_count, startup_waste_source, reject_count)
SELECT b.order_id, 3, :engineer_id, :qa_id, '타정 및 외관 선별', b.good_qty, b.yield_pct,
       b.first_at, b.last_at, b.batch_size, '정', '제조지시 수량',
       CASE WHEN b.yield_pct < b.lower_limit THEN '선별 불량 폐기 후 수율 하한 미달' END,
       u.startup_waste_count, format('data/csv/%s_powder_trace.csv · waste', b.code), b.rejected
FROM batch b JOIN setup u USING (batch);
-- 칭량·혼합은 타정 전, 코팅·포장은 타정 뒤에 했다. 717은 출하를 승인해 종결한 뒤다.
INSERT INTO br_step (order_id, step_no, operator_id, verifier_id, work_desc, work_start, work_end)
SELECT b.order_id, p.step_no, :engineer_id, :qa_id, p.process_name,
       t.at + make_interval(hours => w.from_hour), t.at + make_interval(hours => w.to_hour)
FROM batch b
CROSS JOIN seed_process p
JOIN (VALUES (1,-6,-5), (2,-4,-1), (4,2,6), (5,8,12)) w(step_no,from_hour,to_hour) USING (step_no)
CROSS JOIN LATERAL (
    SELECT CASE WHEN p.step_no < 3 THEN b.first_at
                WHEN b.batch = '717' THEN timestamp '2026-09-08 11:00'
                ELSE b.last_at END AS at
) t;
INSERT INTO br_step_equipment (order_id, step_no, equipment_id) SELECT order_id, 3, :equipment_id FROM batch;

INSERT INTO br_tableting_log (
    order_id, step_no, equipment_id, sample_seq, observed_at, observed_at_precision,
    tbl_speed, fom, main_comp, pre_comp, tbl_fill, main_cyl_height, pre_cyl_height,
    stiffness, ejection, srel, produced, waste
)
SELECT b.order_id, 3, :equipment_id, s.sample_seq, s.observed_at, 'minute',
       s.tbl_speed, s.fom, s.main_comp, s.pre_comp, s.tbl_fill, s.main_cyl_height, s.pre_cyl_height,
       s.stiffness, s.ejection, s.srel, s.produced, s.waste
FROM sample s JOIN batch b USING (batch);
INSERT INTO br_step_loss (loss_seq, step_no, order_id, loss_type, loss_qty, loss_unit, scope_type, source_ref)
SELECT v.loss_seq, 3, b.order_id, v.loss_type, v.qty, '정', 'STEP_TOTAL',
       format('data/csv/%s_powder_trace.csv · %s', b.code, v.csv_column)
FROM batch b CROSS JOIN LATERAL (VALUES
    (1, '선별 불량', b.rejected, 'reject_qty_interval'),
    (2, '기타 폐기', b.waste, 'waste')
) v(loss_seq, loss_type, qty, csv_column);

-- 같은 제품의 배치는 같은 주성분 로트를 쓴다 (원료 로트 차이 가설을 기각하는 근거).
INSERT INTO material (material_name, is_active_ingredient)
SELECT format('주성분 (제품 %s)', code), true FROM (SELECT DISTINCT code FROM batch) c ORDER BY code DESC;
-- 로트 번호: AP(주성분) + 제품 코드 + 입고 연월(제품의 첫 배치 한 달 전) + 일련번호. 예: AP13-2611-001
CREATE TEMP TABLE seed_lot ON COMMIT DROP AS
SELECT code, format('AP%s-%s-001', code, to_char(min(first_at) - interval '1 month', 'YYMM')) AS material_lot_no
FROM batch GROUP BY code;
INSERT INTO material_lot (material_lot_no, material_id)
SELECT l.material_lot_no, m.material_id
FROM seed_lot l JOIN material m ON m.material_name = format('주성분 (제품 %s)', l.code);
INSERT INTO br_material_usage (record_id, material_lot_no, material_id)
SELECT r.record_id, l.material_lot_no, m.material_id
FROM batch b JOIN batch_record r USING (order_id)
JOIN seed_lot l USING (code) JOIN material_lot m USING (material_lot_no);

-- 타정 요약. 본생산 값은 타정 속도가 0보다 큰 기록에서, 셋업·정지 값은 위 setup에서 온다. 소수 넷째 자리까지.
-- CSV로 알 수 없는 열(정규화 값, 정지 사유)은 NULL이다.
INSERT INTO br_tableting_summary (
    order_id, step_no, tbl_speed_mean, fom_mean, main_comp_force_mean, main_comp_force_sd,
    main_comp_force_median, pre_comp_force_mean, tbl_fill_mean, tbl_fill_sd, cyl_height_mean, stiffness_mean,
    stiffness_max, stiffness_min, ejection_mean, ejection_max, ejection_min,
    srel_production_mean, srel_production_max, weekend_run,
    setup_duration_min, setup_stop_min, production_stop_min, trial_run_count, fom_change, srel_startup_mean,
    startup_main_comp_force_mean, startup_tbl_fill_mean, startup_tbl_fill_range
)
SELECT b.order_id, 3, l.*,
       -- 작업 기간에 토·일요일이 걸치면 주말 운전
       EXISTS (SELECT FROM generate_series(b.first_at::date, b.last_at::date, interval '1 day') d
               WHERE extract(isodow FROM d) IN (6,7)),
       u.setup_duration_min, u.setup_stop_min, u.production_stop_min, u.trial_run_count, u.fom_change, u.srel_startup_mean,
       u.startup_main_comp_force_mean, u.startup_tbl_fill_mean, u.startup_tbl_fill_range
FROM batch b JOIN setup u USING (batch)
CROSS JOIN LATERAL (
    SELECT round(avg(tbl_speed),4), round(avg(fom),4), round(avg(main_comp),4), round(stddev_samp(main_comp),4),
           round((percentile_cont(0.5) WITHIN GROUP (ORDER BY main_comp))::numeric,4), round(avg(pre_comp),4),
           round(avg(tbl_fill),4), round(stddev_samp(tbl_fill),4), round(avg(main_cyl_height),4), round(avg(stiffness),4),
           max(stiffness), min(stiffness), round(avg(ejection),4), max(ejection), min(ejection),
           round(avg(srel),4), max(srel)
    FROM sample s WHERE s.batch = b.batch AND s.tbl_speed > 0
) l;

INSERT INTO br_ipc_result (order_id, step_no, test_seq, ipc_item_id, measured_value, tested_at, result_text)
SELECT b.order_id, 3, r.test_seq, i.ipc_item_id, r.measured_value, r.tested_at, r.detail::text
FROM (
    -- 타정 관측 원본 (관측마다 1건). 측정값 없이 상세에 CSV 행 전체가 들어간다.
    -- 선별 불량 수량은 수율·손실 계산에만 쓰고 분석 변수(IPC 측정값)로 넣지 않는다.
    SELECT batch, sample_seq AS test_seq, 'powder_tableting_raw' AS item_code,
           NULL::numeric AS measured_value, observed_at AS tested_at, raw AS detail
    FROM sample
    UNION ALL
    -- 생산 행. 측정값이 아니라 조건 기록이라 상세만 남긴다.
    SELECT batch, 1, 'powder_production', NULL, observed_at, raw FROM trace WHERE record_type = 'production'
    UNION ALL
    -- 용기별 투입 수분·개방 시간·대기 시간 (측정 시각 순)
    SELECT c.batch, row_number() OVER (PARTITION BY c.batch, v.item_code ORDER BY c.tested_at, c.container_id)::integer,
           v.item_code, v.measured_value, c.tested_at, c.raw
    FROM container c CROSS JOIN LATERAL (VALUES
        ('powder_container_moisture', c.moisture),
        ('powder_container_open', c.open_min),
        ('powder_container_wait', c.wait_min)
    ) v(item_code, measured_value)
    UNION ALL
    -- 작업실 온·습도와 외기 습도는 같은 분의 첫 관측 하나만 분석할 수 있는 숫자 항목으로 적재한다.
    SELECT m.batch, row_number() OVER (PARTITION BY m.batch, v.item_code ORDER BY m.observed_at)::integer,
           v.item_code, v.measured_value, m.observed_at,
           jsonb_build_object('temp_c', m.raw->'temp_c', 'rh_pct', m.raw->'rh_pct',
                              'outdoor_rh_pct', m.raw->'outdoor_rh_pct')
    FROM (SELECT DISTINCT ON (batch, observed_at) batch, observed_at, raw
          FROM sample ORDER BY batch, observed_at, sample_seq) m
    CROSS JOIN LATERAL (VALUES
        ('powder_room_temp', pg_temp.num(m.raw->>'temp_c')),
        ('powder_room_rh', pg_temp.num(m.raw->>'rh_pct')),
        ('powder_outdoor_rh', pg_temp.num(m.raw->>'outdoor_rh_pct'))
    ) v(item_code, measured_value)
    WHERE v.measured_value IS NOT NULL
    UNION ALL
    -- 같은 분말을 개방/밀폐로 대기시킨 비교시험(CSV trial 행)은 제조지시가 없는 별도 번호다.
    -- 일탈 조사에서 한 시험이라 같은 제품의 일탈 배치 717의 IPC로 적재한다 (제품 13은 시연 API가 851에).
    SELECT '717', 1, 'powder_trial_' || t.handling || '_' || v.metric, v.measured_value, t.observed_at, t.raw
    FROM trace t CROSS JOIN LATERAL (VALUES
        ('moisture', pg_temp.num(raw->>'feed_moisture_pct')),
        ('peak_ejection', pg_temp.num(raw->>'trial_peak_ejection_n'))
    ) v(metric, measured_value)
    WHERE t.record_type = 'trial' AND t.code = '17' AND v.measured_value IS NOT NULL
) r JOIN batch b USING (batch) JOIN ipc_item i USING (item_code);

-- ── 717 수율 일탈 — 발생부터 종결까지 ─────────────────────────────────────────
-- 서술과 결론은 717 보고서 4종(발생·RCA·CAPA·완료)을 따르고, 수치는 data/csv/17_powder_trace.csv에서 계산한 값을 쓴다.
-- 보고서에 기록이 없던 일정·담당자·최종 처분은 시연용 값이다. RCA Agent가 분석한 사건이 아니라 rca_agent_run은 만들지 않는다.
DO $closed$
DECLARE
    inc incident_report;
    followup_order integer := (SELECT order_id FROM manufacturing_order WHERE batch_no = '718');
    rca integer;
    capa integer;
    h1 integer;
BEGIN
    -- 1. 수율 일탈 알림과 발생보고서
    INSERT INTO notification (notification_type, title, summary, recipient_id, order_id, step_no, yield_pct,
                              yield_lower_limit, created_at, read_at)
    SELECT '수율 일탈', '수율 일탈, Batch 717', format('타정 수율 %s, 하한 %s 아래', s.yield_pct, m.yield_lower_limit),
           r.recipient_id, o.order_id, s.step_no, s.yield_pct, m.yield_lower_limit, s.work_end, '2026-08-26 17:15'
    FROM manufacturing_order o JOIN br_step s USING (order_id) JOIN mo_step m USING (order_id, step_no)
    CROSS JOIN LATERAL (VALUES (o.engineer_id), (o.qa_id)) r(recipient_id)
    WHERE o.batch_no = '717' AND s.step_no = 3;
    INSERT INTO incident_report (
        incident_no, incident_type, status, order_id, step_no, equipment_id, engineer_id, qa_id, reporter_id,
        department, occurred_from, occurred_to, discovered_at, reported_at, compare_batch_count, compare_avg_yield,
        yield_calc_basis, yield_lower_limit, yield_upper_limit, process_boundary, occurrence_detail,
        field_check_result, initial_assessment, initial_action, initial_action_from, initial_action_to,
        initial_action_done, initial_action_person_id, disposition, approver_id, approved_at, updated_at
    )
    SELECT 'INC-SIM-17-717', '수율 일탈', '완료', o.order_id, s.step_no, e.equipment_id, o.engineer_id, o.qa_id, o.engineer_id,
        '타정 공정팀', s.work_start, s.work_end, s.work_end, '2026-08-26 17:30', 1,
        (SELECT p.yield_pct FROM br_step p JOIN manufacturing_order q USING (order_id)
         WHERE q.batch_no = '716' AND p.step_no = 3),
        'COUNT', m.yield_lower_limit, m.yield_upper_limit,
        '타정 투입부터 외관 선별 완료까지. 양품 94,217정 + 선별 불량 폐기 4,783정 + 기타 폐기 1,000정 = 투입 기준 100,000정',
        '선별 전 생산량 99,000정 중 4,783정을 외관 선별에서 불량으로 폐기해 타정 수율이 94.217%로 하한 95.000%에 0.783%p 미달했다. 11:20~12:50 구간에 선별 불량 폐기 4,300정이 집중됐고 이 구간의 최대 배출력은 295.7 N이었다.',
        '금형 배출 직후, 이송부 접촉 전에 정제 외관 불량이 관찰됐다.',
        '외관 불량 선별에 따른 양품 감소를 확인했다. 원인은 RCA에서 조사한다.',
        '배치 717 출하 보류. 후속 배치 718에 밀폐 대기·이송을 적용해 개방 노출을 3분으로 줄였다.',
        '2026-08-26 17:15', '2026-08-26 17:30', true, o.engineer_id, '출하 보류 및 격리',
        o.engineer_id, '2026-08-26 17:40', '2026-09-08 11:00'
    FROM manufacturing_order o JOIN br_step s USING (order_id) JOIN mo_step m USING (order_id, step_no)
    JOIN br_step_equipment e USING (order_id, step_no)
    WHERE o.batch_no = '717' AND s.step_no = 3
    RETURNING * INTO STRICT inc;

    -- 2. RCA 보고서
    INSERT INTO rca_report (
        rca_no, department, started_at, ended_at, investigation_scope, observed_problem,
        other_hypotheses, evidence_ref, five_why, limitations, incident_id, investigator_id, updated_at
    ) VALUES (
        'RCA-SIM-17-717', '타정 공정팀', '2026-08-27 09:00', '2026-08-28 15:00',
        '캠페인 144에서 직전 배치 716을 기준으로 사건 배치 717(2026-08-26 10:08~17:12)을 조사했다. 배치 718은 밀폐 대기 적용 후 효과 확인에 사용했다.',
        '금형에서 정제가 배출된 직후, 이송부에 닿기 전에 정제 외관 불량이 관찰됐다. 11:20~12:50 구간에서 최대 배출력 295.7 N과 선별 불량 폐기 4,300정이 기록됐고 구간 밖 선별 불량 폐기는 483정이었다.',
        '배출력 상승은 금형 배출 시점의 공정 신호였다. 금형 결함과 작업자 설정 변경을 확인할 기록은 없었다. 주성분 로트는 배치 716과 같았고, 선별 수량의 합은 투입 기준 수량과 일치했다. 배치 717과 718의 상대습도는 모두 58%로 습도 자체의 독립 효과는 평가하지 않았다.',
        E'타정 기록: 배치 716·717·718\n용기 투입 시 수분: 717-A~717-E\n개방·밀폐 비교시험 P17-OPEN-CLOSED-01\n발생보고서 INC-SIM-17-717',
        E'① 수율 하한 미달: 외관 선별에서 4,783정을 불량으로 폐기해 양품이 94,217정으로 줄었다.\n② 손실 집중: 배출력이 상승한 11:20~12:50 구간에 선별 불량 폐기 4,300정이 집중됐다.\n③ 배출 조건: 비교시험에서 투입 수분이 높은 개방 조건의 최대 배출력이 높았다.\n④ 수분 증가: 개방 대기한 용기 B·C의 수분이 3.0%에서 3.60%·4.06%로 높아졌다. 밀폐 용기는 3.09~3.12%였다.\n⑤ 작업 절차: 대기 절차가 개방을 허용해 분말이 최대 64분간 노출됐다.',
        '비교시험은 조건별 한 회이며 조치 효과는 후속 배치 한 건에서 확인했다.',
        inc.incident_id, inc.engineer_id, '2026-08-28 15:00'
    ) RETURNING rca_id INTO rca;

    INSERT INTO rca_hypothesis (rca_id, hypothesis_code, category_6m, title, hypothesis_text, key_value, review_status, priority, rationale)
    VALUES (rca, 'H1', '방법', '혼합분말 개방 대기', '개방 대기 중 혼합분말이 흡습해 배출력과 선별 불량이 증가했다.', '64분', '채택', 1,
            '대기 방식만 달리한 비교시험에서 개방 조건의 수분이 0.5%p, 최대 배출력이 75 N 높았고, 밀폐 대기를 적용한 718에서 수율이 회복됐다.')
    RETURNING hypothesis_id INTO h1;
    INSERT INTO rca_hypothesis (rca_id, hypothesis_code, category_6m, title, hypothesis_text, key_value, review_status, priority, rationale)
    VALUES
        (rca, 'H2', '환경', '작업실 습도 상승', '작업실 상대습도가 높아 선별 불량이 증가했다.', '58%', '보류', 2,
         '717과 718의 상대습도가 모두 58%인데 718은 정상이었다. 습도 자체의 독립 효과는 평가하지 않았다.'),
        (rca, 'H3', '설비', '금형 결함', '금형 결함으로 배출력이 상승했다.', '295.7N', '보류', 3,
         '배출력 상승은 확인했으나 금형 결함을 확인할 기록이 없다.'),
        (rca, 'H4', '인력', '작업자 설정 변경', '작업자가 타정 설정을 바꿔 선별 불량이 증가했다.', NULL, '미확인', 4,
         '설정 변경을 확인할 기록이 없다.'),
        (rca, 'H5', '자재', '원료 로트 차이', '원료 로트가 달라 선별 불량이 증가했다.', NULL, '기각', 5,
         '배치 716과 같은 주성분 로트를 사용했다.'),
        (rca, 'H6', '측정', '선별 수량 집계 오류', '선별 수량을 잘못 집계해 수율이 낮게 계산됐다.', NULL, '기각', 6,
         '양품·선별 불량 폐기·기타 폐기의 합이 투입 기준 100,000정과 일치한다.');

    INSERT INTO rca_five_why (hypothesis_id, rca_id, why_seq, question, answer, confirmation, evidence) VALUES
        (h1, rca, 1, '왜 수율이 하한에 미달했나', '외관 선별에서 4,783정을 불량으로 폐기해 양품이 94,217정으로 줄었다.', '확인',
         '[{"kind":"record","summary":"717 타정 수율 94.217%, 하한 95.000%, 선별 불량 폐기 4,783정","batches":["717"],"variables":["yield_pct"]}]'),
        (h1, rca, 2, '왜 선별 불량이 늘었나', '배출력이 상승한 11:20~12:50 구간에 선별 불량 폐기 4,300정이 집중됐다.', '확인',
         '[{"kind":"record","summary":"717 최대 배출력 295.7 N, 716 최대 155 N","batches":["717","716"],"variables":["ejection_max"]}]'),
        (h1, rca, 3, '왜 배출력이 상승했나', '투입 수분이 높은 분말에서 최대 배출력이 높았다.', '확인',
         '[{"kind":"record","summary":"비교시험 개방/밀폐: 수분 3.6%/3.1%, 최대 배출력 228/153 N","batches":["717"]}]'),
        (h1, rca, 4, '왜 분말 수분이 높아졌나', '용기 B는 25분, C는 64분 개방 대기해 수분이 3.60%, 4.06%로 높아졌다.', '확인',
         '[{"kind":"record","summary":"개방 용기 B 3.60%, C 4.06%, 밀폐 용기 A·D·E 3.09~3.12%","batches":["717"],"variables":["ipc_powder_container_moisture"]}]'),
        (h1, rca, 5, '왜 분말을 개방해 두었나', '대기 절차가 개방을 허용했다.', '추정',
         '[{"kind":"domain","summary":"대기 절차 문서는 시스템에 등록되어 있지 않음"}]');

    INSERT INTO rca_root_cause (cause_no, rca_id, category_6m, cause_desc, adoption_evidence, hypothesis_id)
    VALUES (1, rca, '방법',
        '개방 대기 중 혼합분말이 흡습해 타정 시 배출력이 상승하고 선별 불량이 증가하여 수율이 낮아졌다.',
        '대기 방식만 달리한 비교에서 개방 조건의 투입 수분은 3.6%로 밀폐 조건 3.1%보다 높았고 최대 배출력은 228 N으로 153 N보다 높았다. 같은 온습도와 전체 대기시간에서 개방 노출을 3분으로 줄인 배치 718은 최대 배출력 155 N, 선별 불량 폐기 700정, 타정 수율 98.300%였다.',
        h1);

    INSERT INTO rca_data_source (rca_id, source_system, data_item, data_detail, category_6m, current_value, usual_value, factor_order, related_causes, variable_name)
    VALUES
        (rca, 'MES', '최대 배출력', '배치 717과 직전 배치 716의 타정 기록', '설비', '295.7N', '155N', 1, 'R1', 'ejection_max'),
        (rca, 'LIMS', '용기 투입 시 수분', '용기 A~E 평균. 개방 용기 B 3.60%, C 4.06%. 평소 값은 배치 716의 투입 전 수분', '방법', '3.39%', '3.1%', 2, 'R1', 'ipc_powder_container_moisture'),
        (rca, 'LIMS', '작업실 상대습도', '배치 717과 직전 배치 716의 작업실 기록', '환경', '58%', '45%', 3, '보류', 'ipc_powder_room_rh'),
        (rca, 'LIMS', '개방 대기 투입 수분', '비교시험 P17-OPEN-CLOSED-01. 이번 값은 개방, 평소 값은 밀폐 조건', '방법', '3.6%', '3.1%', NULL, 'R1', NULL),
        (rca, 'MES', '선별 불량 폐기', '배치 717과 직전 배치 716의 선별 기록', '측정', '4783정', '600정', NULL, 'R1', NULL),
        (rca, 'MES', '주성분 로트', '배치 716·717이 같은 로트 사용', '자재', 'AP17-2607-001', 'AP17-2607-001', NULL, '기각', NULL),
        (rca, 'MES', '타정 설정 변경', '설정 변경을 확인할 기록 없음', '인력', '기록 없음', NULL, NULL, '미확인', NULL);

    INSERT INTO notification (notification_type, title, summary, created_at, read_at, recipient_id, order_id, step_no)
    VALUES ('RCA 보고서', 'RCA 보고서 작성 완료, Batch 717', '타정 RCA-SIM-17-717 작성이 끝났습니다. 검토·승인해 주세요',
            '2026-08-28 15:00', '2026-08-28 16:00', inc.qa_id, inc.order_id, inc.step_no);

    -- 3. CAPA 보고서와 조치 이행
    INSERT INTO capa_plan (capa_no, plan_version, written_date, approved_date, rca_id, owner_id, approver_id, updated_at,
                           report_approver_id, report_approved_at)
    VALUES ('CAPA-SIM-17-717', 'v1.0', '2026-08-31', '2026-08-31', rca, inc.qa_id, inc.qa_id, '2026-09-07 16:00',
            inc.qa_id, '2026-09-07 16:00')
    RETURNING capa_id INTO capa;

    INSERT INTO capa_action (
        action_type, cause_no, rca_id, risk_desc, action_desc, scope, department, due_date,
        eval_metric, eval_scope, eval_period, acceptance_criteria, status, status_updated_date, actual_done_date,
        execution_evidence, remark, evaluated_at, eval_result, effectiveness, judgment_basis, assignee_id
    ) VALUES
        ('시정조치', 1, rca,
         '개방 대기 중 혼합분말이 흡습하면 타정 시 선별 불량이 늘어 수율이 하한에 미달한다.',
         '혼합분말을 밀폐 상태로 대기·이송하고 투입 직전에만 개방한다.',
         '제품 17의 혼합분말 대기·이송부터 타정 투입까지', '타정 공정팀', '2026-09-04',
         '배치 717과 718의 최대 배출력, 선별 불량 폐기량, 타정 수율 비교', '조치 적용 후 첫 배치 718',
         '조치 적용 후 첫 생산 배치', '타정 수율 95.0% 이상', '완료', '2026-08-31', '2026-08-27',
         E'배치 718 타정 기록\n배치 718 분말 대기 기록 (개방 노출 3분)',
         '초기 조치로 배치 718에 먼저 적용하고 CAPA 계획에 반영했다.', '2026-09-07 14:00',
         '개방 노출은 최대 64분에서 3분, 최대 배출력은 295.7 N에서 155 N, 선별 불량 폐기는 4,783정에서 700정으로 줄었다. 타정 수율은 94.217%에서 98.300%로 4.083%p 회복됐다.',
         '유효', '배치 718의 타정 수율이 하한 95.0%를 충족했다. 후속 배치 한 건에 근거한 평가다.', inc.engineer_id),
        ('예방조치', 1, rca,
         '개방 노출시간과 투입 직전 수분을 기록하지 않으면 같은 흡습을 미리 찾지 못한다.',
         '제조기록에 개방 노출시간과 타정 투입 직전 분말 수분을 기록하는 항목을 두고, 이후 배치의 선별 불량 폐기량과 타정 수율을 추적한다.',
         '제품 17 제조기록', '타정 공정팀', '2026-09-11',
         '개방 노출시간·투입 직전 수분 기록 항목 반영 여부', '제품 17 제조기록 양식', '이후 제품 17 생산 시 배치별 확인',
         '두 항목이 제조기록에 반영됨', '완료', '2026-09-04', '2026-09-04',
         '제품 17 제조기록 개정판 (2026-09-04 시행)', NULL, '2026-09-07 14:00',
         '제조기록에 두 항목을 반영한 것을 확인했다.', '유효',
         '예방조치 이행을 확인했다. 장기 재발 여부는 이후 배치의 선별 불량 폐기량과 수율로 추적한다.', inc.engineer_id);
    INSERT INTO capa_eval_batch (action_type, cause_no, rca_id, step_no, order_id)
    VALUES ('시정조치', 1, rca, 1, followup_order);
    -- CAPA 초안 검토 이력: 안의 내용(도출 이유 포함)은 검토 대기 행, 승인 행은 그 버전만 가리킨다.
    -- CAPA 분석 화면의 '유사 사례'가 조치 내용·적용 범위·도출 이유를 여기서 읽는다.
    INSERT INTO capa_action_revision (
        action_type, cause_no, rca_id, stage, seq, revision, status,
        risk_desc, action_desc, scope, rationale, reviewer_id, recorded_at
    )
    SELECT a.action_type, a.cause_no, a.rca_id, '초안', 1, 1, '검토 대기',
           a.risk_desc, a.action_desc, a.scope, r.rationale, NULL, timestamp '2026-08-31 09:00'
    FROM capa_action a
    JOIN (VALUES
        ('시정조치', '대기 방식만 달리한 비교시험에서 개방 조건의 투입 수분은 3.6%, 최대 배출력은 228 N으로 밀폐 조건(3.1%, 153 N)보다 높았다. 분말이 개방된 채 대기하는 시간을 없애야 흡습과 선별 불량을 막을 수 있다.'),
        ('예방조치', '개방 노출시간과 투입 직전 수분을 기록하지 않아 개방 대기한 용기 B·C의 흡습(3.60%·4.06%)을 타정 전에 알아차리지 못했다. 두 값을 제조기록에 남겨 이후 배치에서 같은 흡습을 미리 확인한다.')
    ) AS r(action_type, rationale) ON r.action_type = a.action_type
    WHERE a.rca_id = rca
    UNION ALL
    SELECT a.action_type, a.cause_no, a.rca_id, '초안', 2, 1, '승인',
           NULL, NULL, NULL, NULL, inc.qa_id, timestamp '2026-08-31 10:00'
    FROM capa_action a
    WHERE a.rca_id = rca;

    -- 4. 유효성 평가
    INSERT INTO capa_effectiveness_review (capa_id, evidence_summary, review_opinion, overall_judgment, reviewer_id, approved_at, updated_at)
    VALUES (capa,
        '배치 717과 718을 같은 온도(22 °C), 상대습도(58%), 전체 대기시간(25분)에서 비교했다. 최대 배출력 295.7 N → 155 N, 선별 불량 폐기 4,783정 → 700정, 타정 수율 94.217% → 98.300%.',
        '배치 718에서 수율 하한 충족과 선별 불량 감소를 확인했다. 후속 배치 한 건의 결과이므로 이후 배치를 계속 추적한다.',
        '효과적', inc.qa_id, '2026-09-07 14:00', '2026-09-07 14:00');

    -- 5. 완료보고서
    INSERT INTO completion_report (completion_no, written_at, final_disposition, qa_review_comment, qa_approved_at, incident_id, writer_id, qa_approver_id)
    VALUES ('CR-SIM-17-717', '2026-09-08 10:00', '출하 승인',
        '개방 대기 중 혼합분말의 흡습을 근본원인으로 확인했다. 시정·예방조치 이행과 배치 718의 수율 회복을 확인했으며, 불량을 선별한 양품의 출하와 사건 종결을 승인한다.',
        '2026-09-08 11:00', inc.incident_id, inc.qa_id, inc.qa_id);
END
$closed$;

-- ── 통계 비교용 과거 배치 ─────────────────────────────────────────────────────
-- 정상 배치 850·716마다 앞선 배치 12개(838~849, 704~715)를 기준 배치 값에 작은 편차를 더해 만든다.
-- 과거 배치는 기준 배치의 바로 앞 캠페인(920012, 143)에 속한다.
-- 편차는 배치 번호로 정해지는 -1~1 값이라 다시 만들어도 같다. 작업 내용에 '(합성 이력)'을 붙여 구별한다.
-- 타정 기록·손실·로트·사건은 만들지 않고 수율, 타정 요약, IPC 평균만 넣는다.
-- 배치마다 흡습 노출 정도 h(0~1)를 둔다. h가 클수록 작업실·외기 습도, 용기 개방·대기 시간, 투입 수분이
-- 높고 타정 수율이 낮다 (모두 하한 95% 이상). h = 0이면 기준 배치(850·716)와 같은 수율이라 기준 배치도
-- 이 경향 위에 놓인다. 그 밖의 값은 서로 관계없는 작은 편차다.
CREATE FUNCTION pg_temp.noise(text) RETURNS numeric LANGUAGE sql IMMUTABLE AS
$$ SELECT (hashtextextended($1, 0) % 2001) / 2000.0 $$;

CREATE TEMP TABLE history ON COMMIT DROP AS
SELECT (b.batch::integer - g)::text AS batch_no, b.order_id AS base_order, (b.campaign::bigint - 1)::text AS campaign_no,
       b.first_at AS base_start, b.batch_size,
       x.start_at, x.start_at + (b.last_at - b.first_at) AS end_at,
       round(b.yield_pct - 1.0 * x.h + 0.1 * pg_temp.noise((b.batch::integer - g)::text || 'yield'), 3) AS yield_pct,
       x.h, NULL::integer AS order_id
FROM batch b CROSS JOIN generate_series(1, 12) g
CROSS JOIN LATERAL (
    SELECT b.first_at - make_interval(days => g)
           + make_interval(mins => round(pg_temp.noise((b.batch::integer - g)::text || 'start') * 120)::integer) AS start_at,
           (pg_temp.noise((b.batch::integer - g)::text || 'humid') + 1) / 2 AS h
) x
WHERE b.batch IN ('850','716');

WITH inserted AS (
    INSERT INTO manufacturing_order
        (batch_no, campaign_id, ps_id, batch_size, batch_size_unit, source_type, instructor_id, instructed_date,
         engineer_id, qa_id)
    SELECT h.batch_no, c.campaign_id, o.ps_id, o.batch_size, o.batch_size_unit, o.source_type, o.instructor_id,
           h.start_at::date - 1, o.engineer_id, o.qa_id
    FROM history h JOIN manufacturing_order o ON o.order_id = h.base_order
    JOIN campaign c ON c.campaign_no = h.campaign_no
    ORDER BY h.batch_no
    RETURNING batch_no, order_id
)
UPDATE history h SET order_id = i.order_id FROM inserted i WHERE h.batch_no = i.batch_no;

INSERT INTO mo_step (order_id, step_no, process_id, yield_lower_limit, yield_upper_limit)
SELECT h.order_id, m.step_no, m.process_id, m.yield_lower_limit, m.yield_upper_limit
FROM history h JOIN mo_step m ON m.order_id = h.base_order;
INSERT INTO batch_record (order_id, recorder_id, mfg_date, batch_yield)
SELECT order_id, :engineer_id, end_at::date, round(yield_pct, 2) FROM history ORDER BY order_id;
-- 과거 배치도 기준 배치와 같은 주성분 로트를 쓴다 (배치 카드의 원료 번호·같은 로트 평균)
INSERT INTO br_material_usage (record_id, material_lot_no, material_id)
SELECT r.record_id, u.material_lot_no, u.material_id
FROM history h JOIN batch_record r ON r.order_id = h.order_id
JOIN batch_record base ON base.order_id = h.base_order
JOIN br_material_usage u ON u.record_id = base.record_id
ORDER BY r.record_id;
INSERT INTO br_step (order_id, step_no, operator_id, verifier_id, work_desc, actual_output, yield_pct,
                     work_start, work_end, yield_basis_qty, yield_basis_unit, yield_basis_type)
SELECT order_id, 3, :engineer_id, :qa_id, '타정 및 외관 선별 (합성 이력)', round(batch_size * yield_pct / 100),
       yield_pct, start_at, end_at, batch_size, '정', '제조지시 수량'
FROM history;
INSERT INTO br_step (order_id, step_no, operator_id, verifier_id, work_desc, work_start, work_end)
SELECT h.order_id, s.step_no, s.operator_id, s.verifier_id, s.work_desc || ' (합성 이력)',
       h.start_at + (s.work_start - h.base_start), h.start_at + (s.work_end - h.base_start)
FROM history h JOIN br_step s ON s.order_id = h.base_order AND s.step_no <> 3;
INSERT INTO br_step_equipment (order_id, step_no, equipment_id) SELECT order_id, 3, :equipment_id FROM history;

-- 셋업·정지 값은 만들지 않는다(NULL). 나머지 요약 값은 기준 배치 ±2%다.
INSERT INTO br_tableting_summary (
    order_id, step_no, tbl_speed_mean, fom_mean, main_comp_force_mean, main_comp_force_sd,
    main_comp_force_median, pre_comp_force_mean, tbl_fill_mean, tbl_fill_sd, stiffness_mean,
    stiffness_max, stiffness_min, ejection_mean, ejection_max, ejection_min,
    srel_production_mean, srel_production_max, weekend_run
)
SELECT h.order_id, 3,
       round(s.tbl_speed_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'tbl_speed_mean')), 4),
       round(s.fom_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'fom_mean')), 4),
       round(s.main_comp_force_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'main_comp_force_mean')), 4),
       round(s.main_comp_force_sd * (1 + 0.02 * pg_temp.noise(h.batch_no || 'main_comp_force_sd')), 4),
       round(s.main_comp_force_median * (1 + 0.02 * pg_temp.noise(h.batch_no || 'main_comp_force_median')), 4),
       round(s.pre_comp_force_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'pre_comp_force_mean')), 4),
       round(s.tbl_fill_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'tbl_fill_mean')), 4),
       round(s.tbl_fill_sd * (1 + 0.02 * pg_temp.noise(h.batch_no || 'tbl_fill_sd')), 4),
       round(s.stiffness_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'stiffness_mean')), 4),
       round(s.stiffness_max * (1 + 0.02 * pg_temp.noise(h.batch_no || 'stiffness_max')), 4),
       round(s.stiffness_min * (1 + 0.02 * pg_temp.noise(h.batch_no || 'stiffness_min')), 4),
       round(s.ejection_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'ejection_mean')), 4),
       round(s.ejection_max * (1 + 0.02 * pg_temp.noise(h.batch_no || 'ejection_max')), 4),
       round(s.ejection_min * (1 + 0.02 * pg_temp.noise(h.batch_no || 'ejection_min')), 4),
       round(s.srel_production_mean * (1 + 0.02 * pg_temp.noise(h.batch_no || 'srel_production_mean')), 4),
       round(s.srel_production_max * (1 + 0.02 * pg_temp.noise(h.batch_no || 'srel_production_max')), 4),
       EXISTS (SELECT FROM generate_series(h.start_at::date, h.end_at::date, interval '1 day') d
               WHERE extract(isodow FROM d) IN (6,7))
FROM history h JOIN br_tableting_summary s ON s.order_id = h.base_order AND s.step_no = 3;

-- IPC는 기준 배치의 항목별 평균에 흡습 노출(h) 연동분 + 작은 편차, 그 밖의 항목은 평균 ±3%다.
INSERT INTO br_ipc_result (order_id, step_no, test_seq, ipc_item_id, measured_value, tested_at)
SELECT h.order_id, 3, 1, a.ipc_item_id,
       round(CASE i.item_code
           WHEN 'powder_room_rh' THEN a.avg_value + 6 * h.h + 0.3 * n.v
           WHEN 'powder_outdoor_rh' THEN a.avg_value + 5 * h.h + 0.5 * n.v
           WHEN 'powder_container_wait' THEN a.avg_value + 4 * h.h + 0.2 * n.v
           WHEN 'powder_container_open' THEN a.avg_value + round(6 * h.h)
           WHEN 'powder_container_moisture' THEN a.avg_value + 0.15 * h.h + 0.01 * n.v
           ELSE a.avg_value * (1 + 0.03 * n.v)
       END, 4), h.start_at
FROM history h
JOIN (SELECT order_id, ipc_item_id, avg(measured_value) AS avg_value
      FROM br_ipc_result WHERE measured_value IS NOT NULL GROUP BY order_id, ipc_item_id) a
  ON a.order_id = h.base_order
JOIN ipc_item i ON i.ipc_item_id = a.ipc_item_id
CROSS JOIN LATERAL (SELECT pg_temp.noise(h.batch_no || i.item_code) AS v) n;

-- ── 운영 중 캠페인 920013의 예정 배치 851~861 ─────────────────────────────────
-- 캠페인은 850~861 12배치다. 예정 배치는 제조지시와 공정 기준만 있고 작업 기록이 없다 (수율 대시보드 '예정').
-- 851·852는 시연 API가 같은 CSV로 기록을 채우므로 배치 크기·하한을 API와 같은 규칙으로 CSV에서 계산한다.
-- 853~861은 850의 배치 크기·하한을 따른다. 지시일은 모두 850 지시일 + (번호 − 850)일이다 (시연 API는 바꾸지 않는다).
CREATE TEMP TABLE planned ON COMMIT DROP AS
WITH demo AS (
    SELECT DISTINCT ON (batch) batch, (raw->>'produced')::numeric::integer + (raw->>'waste')::numeric::integer AS batch_size
    FROM trace WHERE code = '13' AND batch IN ('851','852') AND record_type = 'tableting'
    ORDER BY batch, (raw->>'sample_seq')::integer DESC
), sized AS (
    SELECT d.batch AS batch_no, d.batch_size, pg_temp.num(p.raw->>'approved_yield_lower_pct') AS lower_limit
    FROM demo d JOIN trace p ON p.batch = d.batch AND p.record_type = 'production'
    UNION ALL
    SELECT g::text, b.batch_size, b.lower_limit
    FROM batch b CROSS JOIN generate_series(853, 861) g WHERE b.batch = '850'
)
SELECT s.batch_no, s.batch_size, b.first_at::date - 1 + (s.batch_no::integer - 850) AS instructed_date, s.lower_limit
FROM sized s CROSS JOIN batch b WHERE b.batch = '850';

WITH orders AS (
    INSERT INTO manufacturing_order
        (batch_no, campaign_id, ps_id, batch_size, batch_size_unit, source_type, instructor_id, instructed_date,
         engineer_id, qa_id)
    SELECT p.batch_no, o.campaign_id, o.ps_id, p.batch_size, o.batch_size_unit, o.source_type, o.instructor_id,
           p.instructed_date, o.engineer_id, o.qa_id
    FROM planned p CROSS JOIN manufacturing_order o
    WHERE o.batch_no = '850'
    ORDER BY p.batch_no::integer
    RETURNING batch_no, order_id
)
INSERT INTO mo_step (order_id, step_no, process_id, yield_lower_limit, yield_upper_limit)
SELECT o.order_id, m.step_no, m.process_id, p.lower_limit, m.yield_upper_limit
FROM orders o JOIN planned p USING (batch_no)
CROSS JOIN mo_step m
WHERE m.order_id = (SELECT order_id FROM manufacturing_order WHERE batch_no = '850');

COMMIT;

SELECT o.batch_no, s.yield_pct, m.yield_lower_limit, i.incident_no, i.status
FROM manufacturing_order o JOIN br_step s USING (order_id) JOIN mo_step m USING (order_id, step_no)
LEFT JOIN incident_report i USING (order_id, step_no)
WHERE s.step_no = 3 ORDER BY o.batch_no::integer;
