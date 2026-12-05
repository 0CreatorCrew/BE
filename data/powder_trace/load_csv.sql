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
\copy trace_17 FROM 'data/csv/17_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
\endif
\if :wf_load_13
\echo '제품 13 타정 원본 읽기'
\copy trace_13 FROM 'data/csv/13_powder_trace.csv' WITH (FORMAT csv, HEADER MATCH, DELIMITER ';', NULL 'N/A', ENCODING 'UTF8')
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
