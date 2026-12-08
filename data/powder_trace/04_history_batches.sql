-- [선택 기능] 시연 시나리오에는 필요 없고, 통계 분석을 보려 할 때만 실행한다.
-- 통계 분석용 합성 이력 배치: 제품 13은 838~849, 제품 17은 704~715(각 12개)를 만든다.
-- 1단계(docker compose run --rm seed) 뒤에 적재한다. 기준 배치(850·716)의 수율·타정 요약·IPC 평균에 작은 변동을 준 값이고,
-- 원본 타정 로그(br_tableting_log)는 만들지 않는다. 변동은 배치 번호와 열 이름으로 정해져 다시 실행해도 같다.
-- 이미 있는 배치 번호는 건너뛰므로 여러 번 실행해도 중복되지 않는다. 지우려면 05_remove_history_batches.sql을 실행한다.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = public;
SET LOCAL TIME ZONE 'Asia/Seoul';

-- -1 ~ 1 사이의 고정 값 (같은 입력은 항상 같은 값)
CREATE FUNCTION pg_temp.noise(text) RETURNS numeric LANGUAGE sql IMMUTABLE AS
$$ SELECT (hashtextextended($1, 0) % 2001) / 2000.0 $$;

CREATE TEMP TABLE history_base ON COMMIT DROP AS
SELECT o.order_id AS base_order, o.batch_no::integer AS base_no, o.ps_id, o.campaign_id, o.batch_size,
       o.instructor_id, o.engineer_id, o.qa_id, s.operator_id, s.verifier_id,
       s.yield_pct, s.work_start, s.work_end, m.yield_lower_limit,
       (SELECT equipment_id FROM br_step_equipment e WHERE e.order_id=o.order_id AND e.step_no=3 LIMIT 1) AS equipment_id
FROM manufacturing_order o
JOIN br_step s ON s.order_id=o.order_id AND s.step_no=3
JOIN mo_step m ON m.order_id=o.order_id AND m.step_no=3
JOIN br_tableting_summary t ON t.order_id=o.order_id AND t.step_no=3
WHERE o.batch_no IN ('850','716') AND o.source_type='synthetic';
DO $$ BEGIN
    IF (SELECT count(*) FROM history_base) <> 2 THEN
        RAISE EXCEPTION '기준 배치 716·850과 타정 요약이 필요합니다. docker compose run --rm seed를 먼저 실행하세요. 이전 버전으로 적재했다면 docker compose down -v 후 다시 적재하세요';
    END IF;
END $$;

CREATE TEMP TABLE history_batch ON COMMIT DROP AS
SELECT (b.base_no - g)::text AS batch_no, b.*, NULL::integer AS order_id,
       b.work_start - make_interval(days => g)
           + make_interval(mins => round(pg_temp.noise((b.base_no - g)::text || 'start') * 120)::integer) AS start_at
FROM history_base b CROSS JOIN generate_series(1, 12) g;
ALTER TABLE history_batch ADD COLUMN end_at timestamp;
UPDATE history_batch SET end_at = start_at + (work_end - work_start);
ALTER TABLE history_batch ADD COLUMN yield_new numeric;
UPDATE history_batch SET yield_new = round(yield_pct + pg_temp.noise(batch_no || 'yield') * 0.6, 3);

WITH inserted AS (
    INSERT INTO manufacturing_order
        (batch_no, campaign_id, ps_id, batch_size, batch_size_unit, source_type, instructor_id, instructed_date,
         engineer_id, qa_id)
    SELECT h.batch_no, h.campaign_id, h.ps_id, h.batch_size, '정', 'synthetic', h.instructor_id, h.start_at::date - 1,
           h.engineer_id, h.qa_id
    FROM history_batch h
    WHERE NOT EXISTS (SELECT FROM manufacturing_order o WHERE o.batch_no = h.batch_no)
    RETURNING batch_no, order_id
)
UPDATE history_batch h SET order_id = i.order_id FROM inserted i WHERE h.batch_no = i.batch_no;

INSERT INTO mo_step (order_id, step_no, process_id, yield_lower_limit, yield_upper_limit)
SELECT h.order_id, m.step_no, m.process_id, m.yield_lower_limit, m.yield_upper_limit
FROM history_batch h JOIN mo_step m ON m.order_id = h.base_order WHERE h.order_id IS NOT NULL;
INSERT INTO batch_record (order_id, recorder_id, mfg_date, batch_yield)
SELECT h.order_id, h.operator_id, h.end_at::date, round(h.yield_new, 2) FROM history_batch h WHERE h.order_id IS NOT NULL;
INSERT INTO br_step (order_id, step_no, operator_id, verifier_id, work_desc, actual_output, yield_pct,
                     work_start, work_end, yield_basis_qty, yield_basis_unit, yield_basis_type)
SELECT h.order_id, 3, h.operator_id, h.verifier_id, '타정 및 깨짐 선별 (합성 이력)', round(h.batch_size * h.yield_new / 100),
       h.yield_new, h.start_at, h.end_at, h.batch_size, '정', '제조지시 수량'
FROM history_batch h WHERE h.order_id IS NOT NULL;
-- 타정 외 공정은 기준 배치와 같은 간격으로 끝났다.
INSERT INTO br_step (order_id, step_no, operator_id, verifier_id, work_desc, work_start, work_end)
SELECT h.order_id, s.step_no, s.operator_id, s.verifier_id, s.work_desc || ' (합성 이력)',
       h.start_at + (s.work_start - h.work_start), h.start_at + (s.work_end - h.work_start)
FROM history_batch h JOIN br_step s ON s.order_id = h.base_order AND s.step_no <> 3
WHERE h.order_id IS NOT NULL;
INSERT INTO br_step_equipment (order_id, step_no, equipment_id)
SELECT h.order_id, 3, h.equipment_id FROM history_batch h WHERE h.order_id IS NOT NULL;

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
               WHERE extract(isodow FROM d) IN (6, 7))
FROM history_batch h
JOIN br_tableting_summary s ON s.order_id = h.base_order AND s.step_no = 3
WHERE h.order_id IS NOT NULL;

-- 기준 배치에 있는 IPC 항목(구간 깨짐, 용기 수분, 작업실 온습도, 외기 습도)만 배치당 평균값 하나로 만든다.
INSERT INTO br_ipc_result (order_id, step_no, test_seq, ipc_item_id, measured_value, tested_at)
SELECT h.order_id, 3, 1, a.ipc_item_id,
       round(a.avg_value * (1 + 0.03 * pg_temp.noise(h.batch_no || i.item_code)), 4), h.start_at
FROM history_batch h
JOIN (SELECT order_id, ipc_item_id, avg(measured_value) AS avg_value
      FROM br_ipc_result WHERE measured_value IS NOT NULL GROUP BY order_id, ipc_item_id) a
  ON a.order_id = h.base_order
JOIN ipc_item i ON i.ipc_item_id = a.ipc_item_id
WHERE h.order_id IS NOT NULL;

-- 용기 수분은 기준 배치에 없으므로(717·851만 용기를 측정) 닫힌 용기의 정상 수분(CSV 3.09~3.12%)을 기준으로 만든다.
-- 그래야 851의 수분(약 3.6%)을 평소 값과 비교할 수 있다.
INSERT INTO br_ipc_result (order_id, step_no, test_seq, ipc_item_id, measured_value, tested_at)
SELECT h.order_id, 3, 1, i.ipc_item_id,
       round(3.1 * (1 + 0.03 * pg_temp.noise(h.batch_no || 'powder_container_moisture')), 4), h.start_at
FROM history_batch h
JOIN ipc_item i ON i.item_code = 'powder_container_moisture'
WHERE h.order_id IS NOT NULL
ON CONFLICT (test_seq, step_no, order_id, ipc_item_id) DO NOTHING;

SELECT b.base_no AS base_batch, count(h.order_id) AS inserted, 12 - count(h.order_id) AS skipped
FROM history_base b JOIN history_batch h ON h.base_no = b.base_no GROUP BY b.base_no ORDER BY b.base_no;

COMMIT;
