-- 시연 기준 데이터 적재: 공통 기준정보와 716·717·718·850 (제품 17: 716~718, 제품 13: 850).
-- docker compose up -d로 DB를 띄운 뒤 docker compose run --rm seed로 실행한다. 851·852는 시연 API(POST /api/v1/demo/batches/851·852)로 넣는다.
-- psql로 직접 실행할 때는 SEED_ENGINEER_PWD_HASH·SEED_QA_PWD_HASH를 환경변수로 주고 저장소 루트나 data 폴더에서 psql -f data/dump.sql로 실행한다.
-- 값의 출처: 기준정보·배치·공정 단계는 powder_trace/01_seed_initial.sql(스냅샷), 타정 기록·IPC는 csv/*_powder_trace.csv.
-- 빈 DB면 schema.sql을 먼저 적용한다. 이미 적재했으면 건너뛰므로 다시 실행해도 데이터가 늘지 않는다.
\set ON_ERROR_STOP on
-- 시연 계정: 공정 엔지니어(pro)와 품질 담당자(qa). 모든 시나리오 배치의 담당자다.
\set seed_engineer_id 7
\set seed_qa_id 8
\set seed_batches '716,717,718,850'

SELECT NOT EXISTS (
    SELECT FROM pg_catalog.pg_class
    WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','p','v','m','f','S')
) AS run_empty_schema \gset
\if :run_empty_schema
    \ir schema.sql
\endif
-- 예전 볼륨에는 schema.sql의 최근 변경이 없다. ALTER를 실행하지 않고 볼륨을 다시 만들게 한다.
SELECT count(*) < 7 AS outdated_schema FROM information_schema.columns
WHERE table_schema = 'public' AND (table_name, column_name) IN (
    ('manufacturing_order','engineer_id'), ('manufacturing_order','qa_id'), ('people','department'),
    ('incident_report','qa_id'), ('capa_effectiveness_review','overall_judgment'),
    ('campaign','status'), ('capa_action','criteria_basis'))
\gset
\if :outdated_schema
    DO $$ BEGIN RAISE EXCEPTION 'DB 스키마가 현재 data/schema.sql과 다릅니다. docker compose down -v 후 docker compose up -d로 DB를 다시 만들고 다시 실행하세요 (기존 데이터는 삭제됩니다)'; END $$;
\endif

BEGIN;
SET LOCAL search_path = public;
SET LOCAL TIME ZONE 'Asia/Seoul';
-- 시연 API(demo_repository)와 같은 잠금. 동시에 적재하지 않는다.
SELECT pg_advisory_xact_lock(hashtextextended('powder_trace.seed', 0)) AS seed_lock \gset
SELECT EXISTS (
    SELECT FROM manufacturing_order WHERE batch_no = ANY(string_to_array(:'seed_batches', ','))
) AS already_loaded \gset

\if :already_loaded
    SELECT format('시연 기준 데이터(배치 %s)는 이미 적재되어 있어 건너뜁니다', :'seed_batches') AS notice;
\else
    -- 인증 정보는 백엔드에서 사용하는 Argon2id 해시를 외부에서 받는다 (레포에 해시를 두지 않는다).
    \set engineer_hash ''
    \set qa_hash ''
    \getenv engineer_hash SEED_ENGINEER_PWD_HASH
    \getenv qa_hash SEED_QA_PWD_HASH
    SELECT NOT (:'engineer_hash' LIKE '$argon2id$%' AND :'qa_hash' LIKE '$argon2id$%') AS hash_missing \gset
    \if :hash_missing
        DO $$ BEGIN RAISE EXCEPTION '.env의 SEED_ENGINEER_PWD_HASH와 SEED_QA_PWD_HASH에 Argon2id 해시를 작은따옴표로 감싸 넣으세요'; END $$;
    \endif
    DO $$ BEGIN
        IF EXISTS (SELECT FROM people WHERE person_id IN (7, 8)) THEN
            RAISE EXCEPTION '시드 담당자 ID가 기존 계정과 충돌합니다';
        END IF;
    END $$;

    \ir powder_trace/01_seed_initial.sql
    UPDATE people SET pwd_hash = CASE person_id WHEN :seed_engineer_id THEN :'engineer_hash' ELSE :'qa_hash' END
    WHERE person_id IN (:seed_engineer_id, :seed_qa_id);

    -- 타정 원본 CSV. 두 파일 모두 첫 헤더에 UTF-8 BOM이 있고, HEADER MATCH로 열 이름과 순서를 검사한다.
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

    -- \copy는 psql의 작업 폴더에서 CSV를 읽는다. 저장소 루트에서 실행하면 data로 옮겨 읽는다.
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
    \copy trace_17 FROM 'csv/17_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
    \copy trace_13 FROM 'csv/13_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
    \if :at_repo_root
        \cd ..
    \endif

    -- 스냅샷에 들어간 배치(제조지시)와 타정 설비
    CREATE TEMP TABLE seed_orders ON COMMIT DROP AS
    SELECT o.batch_no AS batch, o.order_id, e.equipment_id
    FROM manufacturing_order o JOIN br_step_equipment e ON e.order_id = o.order_id AND e.step_no = 3
    WHERE o.batch_no = ANY(string_to_array(:'seed_batches', ','));

    CREATE TEMP TABLE tableting_samples ON COMMIT DROP AS
    SELECT batch, sample_seq, chipping_reject_qty_interval,
           to_timestamp(U&"\FEFFtimestamp", 'DDMMYYYY HH24:MI')::timestamp AS observed_at,
           jsonb_build_object('temp_c', temp_c, 'rh_pct', rh_pct, 'outdoor_rh_pct', outdoor_rh_pct,
                              'initial_moisture_pct', initial_moisture_pct, 'feed_moisture_pct', feed_moisture_pct) AS ipc_detail,
           nullif(nullif(produced, ''), 'NULL')::integer AS produced,
           nullif(nullif(waste, ''), 'NULL')::integer AS waste,
           array_replace(array_replace(
               ARRAY[tbl_speed, fom, main_comp, pre_comp, tbl_fill, cyl_main, cyl_pre, stiffness, ejection, "SREL"],
               'NULL', NULL), '', NULL)::numeric[] AS m
    FROM trace_common_fields
    WHERE record_type = 'tableting' AND batch IN (SELECT batch FROM seed_orders);

    INSERT INTO br_tableting_log (
        order_id, step_no, equipment_id, sample_seq, observed_at, observed_at_precision,
        tbl_speed, fom, main_comp, pre_comp, tbl_fill, main_cyl_height, pre_cyl_height,
        stiffness, ejection, srel, produced, waste, tbl_cyl_height
    )
    SELECT o.order_id, 3, o.equipment_id, s.sample_seq, s.observed_at, 'minute',
           s.m[1], s.m[2], s.m[3], s.m[4], s.m[5], s.m[6], s.m[7], s.m[8], s.m[9], s.m[10],
           s.produced, s.waste, NULL
    FROM tableting_samples s JOIN seed_orders o USING (batch);

    -- IPC: 구간 깨짐 수량, 용기 수분, 작업실 온·습도와 외기 습도(같은 분의 첫 관측 하나).
    CREATE TEMP TABLE seed_containers ON COMMIT DROP AS
    WITH containers AS (
        SELECT to_jsonb(t) AS fields FROM trace_17 t WHERE record_type = 'container_feed'
        UNION ALL
        SELECT to_jsonb(t) FROM trace_13 t WHERE record_type = 'container_feed'
    )
    SELECT fields->>'batch' AS batch, fields->>'container_id' AS container_id,
           to_timestamp(nullif(nullif(btrim(fields->>'moisture_sample_at'), ''), 'NULL'),
                        'FXDDMMYYYY HH24:MI')::timestamp AS tested_at,
           (fields->>'feed_moisture_pct')::numeric AS moisture, fields - U&'\FEFFtimestamp' AS detail
    FROM containers WHERE fields->>'batch' IN (SELECT batch FROM seed_orders);

    INSERT INTO br_ipc_result (order_id, step_no, test_seq, ipc_item_id, measured_value, tested_at, result_text)
    SELECT o.order_id, 3, r.test_seq, i.ipc_item_id, r.measured_value, r.tested_at, r.detail::text
    FROM (
        SELECT batch, sample_seq AS test_seq, 'powder_interval_chipped' AS item_code,
               chipping_reject_qty_interval::numeric AS measured_value, observed_at AS tested_at, ipc_detail AS detail
        FROM tableting_samples
        UNION ALL
        SELECT batch, row_number() OVER (PARTITION BY batch ORDER BY tested_at, container_id)::integer,
               'powder_container_moisture', moisture, tested_at, detail
        FROM seed_containers
        UNION ALL
        SELECT m.batch, row_number() OVER (PARTITION BY m.batch, v.item_code ORDER BY m.observed_at)::integer,
               v.item_code, v.measured_value, m.observed_at, m.ipc_detail
        FROM (SELECT DISTINCT ON (batch, observed_at) batch, observed_at, ipc_detail
              FROM tableting_samples ORDER BY batch, observed_at, sample_seq) m
        CROSS JOIN LATERAL (VALUES
            ('powder_room_temp', nullif(nullif(m.ipc_detail->>'temp_c', 'NULL'), '')::numeric),
            ('powder_room_rh', nullif(nullif(m.ipc_detail->>'rh_pct', 'NULL'), '')::numeric),
            ('powder_outdoor_rh', nullif(nullif(m.ipc_detail->>'outdoor_rh_pct', 'NULL'), '')::numeric)
        ) v(item_code, measured_value)
        WHERE v.measured_value IS NOT NULL
    ) r
    JOIN seed_orders o USING (batch) JOIN ipc_item i USING (item_code);

    -- CSV에 배치 기록이 빠져 있으면 반쪽짜리 배치가 생기므로 적재하지 않는다.
    DO $$
    DECLARE missing text;
    BEGIN
        SELECT string_agg(o.batch, ', ' ORDER BY o.batch) INTO missing FROM seed_orders o
        WHERE NOT EXISTS (SELECT FROM br_tableting_log l WHERE l.order_id = o.order_id);
        IF missing IS NOT NULL THEN
            RAISE EXCEPTION 'CSV(data/csv)에 배치 %의 타정 기록이 없습니다', missing;
        END IF;
    END $$;

    -- 스냅샷은 ID를 그대로 넣으므로 시퀀스를 적재된 최대 ID 다음으로 맞춘다.
    DO $$ DECLARE r record; BEGIN
        FOR r IN
            SELECT s.oid::regclass AS seq, t.oid::regclass AS tbl, a.attname AS col
            FROM pg_class s
            JOIN pg_depend d ON d.objid = s.oid AND d.classid = 'pg_class'::regclass AND d.deptype IN ('a','i')
            JOIN pg_class t ON t.oid = d.refobjid
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
            WHERE s.relkind = 'S' AND s.relnamespace = 'public'::regnamespace
        LOOP
            EXECUTE format('SELECT setval(%L, coalesce(max(%I), 0) + 1, false) FROM %s', r.seq, r.col, r.tbl);
        END LOOP;
    END $$;
\endif

-- 적재 결과: 배치별 타정 수율·하한과 CSV에서 읽은 기록 수.
SELECT o.batch_no, s.yield_pct, m.yield_lower_limit,
       CASE WHEN s.yield_pct < m.yield_lower_limit THEN '하한 미달' ELSE '범위 내' END AS judgment,
       (SELECT count(*) FROM br_tableting_log l WHERE l.order_id = o.order_id) AS tableting_rows,
       (SELECT count(*) FROM br_ipc_result r WHERE r.order_id = o.order_id) AS ipc_rows
FROM manufacturing_order o
JOIN br_step s ON s.order_id = o.order_id AND s.step_no = 3
JOIN mo_step m ON m.order_id = o.order_id AND m.step_no = 3
WHERE o.batch_no = ANY(string_to_array(:'seed_batches', ','))
ORDER BY o.batch_no;
COMMIT;

\unset run_empty_schema
\unset outdated_schema
\unset seed_lock
\unset already_loaded
\unset engineer_hash
\unset qa_hash
\unset hash_missing
\unset powder_os
\unset windows_client
\unset at_repo_root
\unset seed_engineer_id
\unset seed_qa_id
\unset seed_batches
