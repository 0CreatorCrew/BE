-- 2단계 데이터: 851(수율 일탈 배치)의 배치 기록. 시연 API(POST /api/v1/demo/batches/851)가 요청을 받으면 실행한다.
-- 타정 기록(br_tableting_log)·IPC(br_ipc_result)는 API가 data/csv/13_powder_trace.csv에서 읽어 넣고,
-- 수율이 하한·상한을 벗어나면 발생보고서 초안과 담당자 알림도 API가 만든다.
-- 순수 SQL만 쓴다 (psql 명령 없음). ID는 넣지 않고 배치 번호로 찾는다. 기준정보 ID는 01_seed_initial.sql의 값이다.

-- manufacturing_order: 1행
INSERT INTO manufacturing_order (ps_id, qa_id, batch_no, batch_size, campaign_id, engineer_id, source_type, instructor_id, batch_size_unit, instructed_date) VALUES
    ('2', '8', '851', '100000', '1', '7', 'synthetic', '7', '정', '2026-11-24');

-- mo_step: 5행
INSERT INTO mo_step (step_no, order_id, process_id, yield_lower_limit, yield_upper_limit) VALUES
    ('1', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '2', '95.0', '100.0'),
    ('2', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '3', '95.0', '100.0'),
    ('3', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '1', '95.0', '100.0'),
    ('4', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '4', '95.0', '100.0'),
    ('5', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '5', '95.0', '100.0');

-- batch_record: 1행
INSERT INTO batch_record (mfg_date, order_id, batch_yield, recorder_id) VALUES
    ('2026-11-25', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '94.0', '7');

-- br_material_usage: 1행
INSERT INTO br_material_usage (qty_unit, record_id, material_id, production_qty, material_lot_no, deviation_reason, calculation_basis) VALUES
    (NULL, (SELECT record_id FROM batch_record WHERE order_id = (SELECT order_id FROM manufacturing_order WHERE batch_no = '851')), '2', NULL, 'DEMO-13-API-01', NULL, NULL);

-- br_step: 3행
INSERT INTO br_step (step_no, order_id, work_end, work_desc, yield_pct, work_start, operator_id, verifier_id, reject_count, actual_output, yield_basis_qty, yield_basis_type, yield_basis_unit, yield_out_reason, startup_waste_count, startup_waste_source) VALUES
    ('3', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '2026-11-25T15:26:00', '타정 및 깨짐 선별', '94.002', '2026-11-25T08:53:00', '7', '8', NULL, '94002', '100000', '제조지시 수량', '정', '깨짐 선별 후 수율 하한 미달', NULL, NULL),
    ('1', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '2026-11-25T03:53:00', '칭량', NULL, '2026-11-25T02:53:00', '7', '8', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    ('2', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '2026-11-25T07:53:00', '혼합', NULL, '2026-11-25T04:53:00', '7', '8', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL);

-- br_step_equipment: 1행
INSERT INTO br_step_equipment (step_no, order_id, equipment_id) VALUES
    ('3', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '1');

-- br_step_loss: 2행
INSERT INTO br_step_loss (step_no, loss_qty, loss_seq, order_id, loss_type, loss_unit, scope_type, source_ref, elapsed_to_min, detection_point, elapsed_from_min) VALUES
    ('3', '4998', '1', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '깨짐', '정', 'STEP_TOTAL', 'data/csv/13_powder_trace.csv · chipping_reject_qty_interval', NULL, NULL, NULL),
    ('3', '1000', '2', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), '기타 폐기', '정', 'STEP_TOTAL', 'data/csv/13_powder_trace.csv · waste', NULL, NULL, NULL);

-- br_tableting_summary: 1행
INSERT INTO br_tableting_summary (step_no, fom_mean, order_id, fom_change, stop_reason, tbl_fill_sd, weekend_run, ejection_max, ejection_min, ejection_mean, stiffness_max, stiffness_min, tbl_fill_mean, setup_stop_min, stiffness_mean, tbl_speed_mean, cyl_height_mean, trial_run_count, srel_startup_mean, main_comp_force_sd, setup_duration_min, pre_comp_force_mean, production_stop_min, srel_production_max, main_comp_force_mean, srel_production_mean, startup_tbl_fill_mean, main_comp_force_median, startup_tbl_fill_range, total_waste_normalized, tbl_speed_change_normalized, startup_main_comp_force_mean, tbl_speed_0_duration_normalized) VALUES
    ('3', '30.0', (SELECT order_id FROM manufacturing_order WHERE batch_no = '851'), NULL, NULL, '0.0248', 'false', '288.0', '130.1', '170.3254', '2.25', '1.95', '6.8306', NULL, '2.1062', '99.9995', NULL, NULL, NULL, '0.092', NULL, '1.2002', NULL, '1.45', '4.2016', '1.3503', NULL, '4.203', NULL, NULL, NULL, NULL, NULL);
