-- 시연 기준 데이터: 공통 기준정보와 716·717·718·850. dump.sql이 트랜잭션 안에서 읽는다 (직접 실행하지 않는다).
-- 타정 기록(br_tableting_log)과 IPC(br_ipc_result)는 여기 두지 않고 dump.sql이 data/csv에서 읽는다.
-- 계정 비밀번호(people.pwd_hash)는 비워 두고 dump.sql이 .env의 해시로 채운다. 851·852는 시연 API로 넣는다.

-- campaign: 2행
COPY public.campaign (campaign_id, campaign_no, status) FROM stdin;
1	920013	운영 중
2	144	종료
\.

-- people: 2행
COPY public.people (person_id, role, person_name, login_id, pwd_hash, department) FROM stdin;
7	공정 엔지니어	김민준	pro	\N	타정 공정팀
8	품질 담당자	이서연	qa	\N	품질보증팀
\.

-- product: 2행
COPY public.product (product_id, product_name, dosage_form, description, product_code) FROM stdin;
1	테스트 제품 17	정제	적재 검증용	17
2	테스트 제품 13	정제	적재 검증용	13
\.

-- product_standard: 2행
COPY public.product_standard (ps_id, product_id, indications, dosage_admin, standard_batch_size, batch_size_unit, written_date) FROM stdin;
1	1	테스트	테스트	100000	정	2020-01-01
2	2	테스트	테스트	100000	정	2020-01-01
\.

-- manufacturing_order: 4행
COPY public.manufacturing_order (order_id, ps_id, instructor_id, batch_no, batch_size, batch_size_unit, instructed_date, campaign_id, source_type, engineer_id, qa_id) FROM stdin;
1	1	7	716	100000	정	2020-08-25	2	synthetic	7	8
2	1	7	717	100000	정	2020-08-25	2	synthetic	7	8
3	1	7	718	100000	정	2020-08-25	2	synthetic	7	8
4	2	7	850	100000	정	2026-11-23	1	synthetic	7	8
\.

-- batch_record: 4행
COPY public.batch_record (record_id, recorder_id, mfg_date, order_id, batch_yield) FROM stdin;
1	7	2020-08-26	1	98.40
2	7	2020-08-26	2	94.22
3	7	2020-08-27	3	98.30
4	7	2026-11-24	4	98.40
\.

-- process: 5행
COPY public.process (process_id, process_name) FROM stdin;
2	칭량
3	혼합
1	타정
4	코팅
5	포장
\.

-- mo_step: 20행
COPY public.mo_step (step_no, order_id, yield_lower_limit, process_id, yield_upper_limit) FROM stdin;
1	1	95.000	2	100.000
1	2	95.000	2	100.000
1	3	95.000	2	100.000
1	4	95.000	2	100.000
2	1	95.000	3	100.000
2	2	95.000	3	100.000
2	3	95.000	3	100.000
2	4	95.000	3	100.000
3	1	95.000	1	100.000
3	2	95.000	1	100.000
3	3	95.000	1	100.000
3	4	95.000	1	100.000
4	1	95.000	4	100.000
4	2	95.000	4	100.000
4	3	95.000	4	100.000
4	4	95.000	4	100.000
5	1	95.000	5	100.000
5	2	95.000	5	100.000
5	3	95.000	5	100.000
5	4	95.000	5	100.000
\.

-- br_step: 20행
COPY public.br_step (step_no, order_id, operator_id, verifier_id, work_desc, actual_output, yield_pct, yield_out_reason, work_start, work_end, startup_waste_count, startup_waste_source, reject_count, yield_basis_qty, yield_basis_unit, yield_basis_type) FROM stdin;
3	1	7	8	타정 및 깨짐 선별	98400	98.400	\N	2020-08-26 03:17:00	2020-08-26 10:05:00	3	data/csv/17_powder_trace.csv · waste	600	100000	정	제조지시 수량
3	2	7	8	타정 및 깨짐 선별	94217	94.217	깨짐 선별 후 수율 하한 미달	2020-08-26 10:08:00	2020-08-26 17:12:00	16	data/csv/17_powder_trace.csv · waste	4783	100000	정	제조지시 수량
3	3	7	8	타정 및 깨짐 선별	98300	98.300	\N	2020-08-26 17:21:00	2020-08-27 00:07:00	5	data/csv/17_powder_trace.csv · waste	700	100000	정	제조지시 수량
3	4	7	8	타정 및 깨짐 선별	98400	98.400	\N	2026-11-24 08:54:00	2026-11-24 14:50:00	0	data/csv/13_powder_trace.csv · waste	600	100000	정	제조지시 수량
1	1	7	8	칭량	\N	\N	\N	2020-08-25 21:17:00	2020-08-25 22:17:00	\N	\N	\N	\N	\N	\N
1	2	7	8	칭량	\N	\N	\N	2020-08-26 04:08:00	2020-08-26 05:08:00	\N	\N	\N	\N	\N	\N
1	3	7	8	칭량	\N	\N	\N	2020-08-26 11:21:00	2020-08-26 12:21:00	\N	\N	\N	\N	\N	\N
1	4	7	8	칭량	\N	\N	\N	2026-11-24 02:54:00	2026-11-24 03:54:00	\N	\N	\N	\N	\N	\N
2	1	7	8	혼합	\N	\N	\N	2020-08-25 23:17:00	2020-08-26 02:17:00	\N	\N	\N	\N	\N	\N
2	2	7	8	혼합	\N	\N	\N	2020-08-26 06:08:00	2020-08-26 09:08:00	\N	\N	\N	\N	\N	\N
2	3	7	8	혼합	\N	\N	\N	2020-08-26 13:21:00	2020-08-26 16:21:00	\N	\N	\N	\N	\N	\N
2	4	7	8	혼합	\N	\N	\N	2026-11-24 04:54:00	2026-11-24 07:54:00	\N	\N	\N	\N	\N	\N
4	1	7	8	코팅	\N	\N	\N	2020-08-26 12:05:00	2020-08-26 16:05:00	\N	\N	\N	\N	\N	\N
4	2	7	8	코팅	\N	\N	\N	2020-08-26 19:12:00	2020-08-26 23:12:00	\N	\N	\N	\N	\N	\N
4	3	7	8	코팅	\N	\N	\N	2020-08-27 02:07:00	2020-08-27 06:07:00	\N	\N	\N	\N	\N	\N
4	4	7	8	코팅	\N	\N	\N	2026-11-24 16:50:00	2026-11-24 20:50:00	\N	\N	\N	\N	\N	\N
5	1	7	8	포장	\N	\N	\N	2020-08-26 18:05:00	2020-08-26 22:05:00	\N	\N	\N	\N	\N	\N
5	2	7	8	포장	\N	\N	\N	2020-08-27 01:12:00	2020-08-27 05:12:00	\N	\N	\N	\N	\N	\N
5	3	7	8	포장	\N	\N	\N	2020-08-27 08:07:00	2020-08-27 12:07:00	\N	\N	\N	\N	\N	\N
5	4	7	8	포장	\N	\N	\N	2026-11-24 22:50:00	2026-11-25 02:50:00	\N	\N	\N	\N	\N	\N
\.

-- ipc_item: 15행
COPY public.ipc_item (ipc_item_id, item_name, unit, process_id, item_code) FROM stdin;
1	타정 구간별 깨짐 수량	정	1	powder_interval_chipped
2	용기 투입 시 수분	%	1	powder_container_moisture
3	작업실 온도	°C	1	powder_room_temp
4	작업실 상대습도	%	1	powder_room_rh
5	외기 상대습도	%	1	powder_outdoor_rh
6	시험 개방 대기 수분	%	1	powder_trial_open_moisture
7	시험 개방 대기 최대 배출력	N	1	powder_trial_open_peak_ejection
8	시험 개방 대기 치핑 수량	정	1	powder_trial_open_chipped
9	시험 개방 대기 검사 수량	정	1	powder_trial_open_examined
10	시험 개방 대기 치핑률	%	1	powder_trial_open_chip_rate
11	시험 밀폐 대기 수분	%	1	powder_trial_closed_moisture
12	시험 밀폐 대기 최대 배출력	N	1	powder_trial_closed_peak_ejection
13	시험 밀폐 대기 치핑 수량	정	1	powder_trial_closed_chipped
14	시험 밀폐 대기 검사 수량	정	1	powder_trial_closed_examined
15	시험 밀폐 대기 치핑률	%	1	powder_trial_closed_chip_rate
\.

-- material: 2행
COPY public.material (material_id, material_name, is_active_ingredient) FROM stdin;
1	시연 주성분 (제품 17)	t
2	시연 주성분 (제품 13)	t
\.

-- material_lot: 2행
COPY public.material_lot (material_lot_no, material_id) FROM stdin;
DEMO-13-API-01	2
DEMO-17-API-01	1
\.

-- br_material_usage: 4행
COPY public.br_material_usage (record_id, material_lot_no, material_id, production_qty, qty_unit, deviation_reason, calculation_basis) FROM stdin;
1	DEMO-17-API-01	1	\N	\N	\N	\N
2	DEMO-17-API-01	1	\N	\N	\N	\N
3	DEMO-17-API-01	1	\N	\N	\N	\N
4	DEMO-13-API-01	2	\N	\N	\N	\N
\.

-- equipment: 1행
COPY public.equipment (equipment_id, equipment_name) FROM stdin;
1	테스트 타정기
\.

-- br_step_equipment: 4행
COPY public.br_step_equipment (equipment_id, step_no, order_id) FROM stdin;
1	3	1
1	3	2
1	3	3
1	3	4
\.

-- br_step_loss: 8행
COPY public.br_step_loss (loss_seq, step_no, order_id, loss_type, loss_qty, loss_unit, scope_type, elapsed_from_min, elapsed_to_min, detection_point, source_ref) FROM stdin;
1	3	1	깨짐	600	정	STEP_TOTAL	\N	\N	\N	data/csv/17_powder_trace.csv · chipping_reject_qty_interval
1	3	2	깨짐	4783	정	STEP_TOTAL	\N	\N	\N	data/csv/17_powder_trace.csv · chipping_reject_qty_interval
1	3	3	깨짐	700	정	STEP_TOTAL	\N	\N	\N	data/csv/17_powder_trace.csv · chipping_reject_qty_interval
1	3	4	깨짐	600	정	STEP_TOTAL	\N	\N	\N	data/csv/13_powder_trace.csv · chipping_reject_qty_interval
2	3	1	기타 폐기	1000	정	STEP_TOTAL	\N	\N	\N	data/csv/17_powder_trace.csv · waste
2	3	2	기타 폐기	1000	정	STEP_TOTAL	\N	\N	\N	data/csv/17_powder_trace.csv · waste
2	3	3	기타 폐기	1000	정	STEP_TOTAL	\N	\N	\N	data/csv/17_powder_trace.csv · waste
2	3	4	기타 폐기	1000	정	STEP_TOTAL	\N	\N	\N	data/csv/13_powder_trace.csv · waste
\.

-- br_tableting_summary: 4행
COPY public.br_tableting_summary (step_no, order_id, tbl_speed_mean, tbl_speed_change_normalized, tbl_speed_0_duration_normalized, total_waste_normalized, weekend_run, fom_mean, fom_change, srel_startup_mean, srel_production_mean, srel_production_max, main_comp_force_mean, main_comp_force_sd, main_comp_force_median, pre_comp_force_mean, tbl_fill_mean, tbl_fill_sd, cyl_height_mean, stiffness_mean, stiffness_max, stiffness_min, ejection_mean, ejection_max, ejection_min, startup_tbl_fill_range, startup_main_comp_force_mean, startup_tbl_fill_mean, setup_duration_min, setup_stop_min, production_stop_min, trial_run_count, stop_reason) FROM stdin;
3	1	159.9895	\N	\N	\N	f	79.9618	1	24.9125	4.2588	138.6000	7.6531	0.1525	7.7000	0.1993	6.7364	0.0607	1.8159	217.2648	242.0000	137.0000	147.0196	155.0000	108.0000	0.0700	6.7000	6.7175	43	42	0	3	\N
3	2	160.0000	\N	\N	\N	f	79.9991	1	6.3139	4.8563	47.4000	7.7619	0.2229	7.8000	0.2000	6.8779	0.0572	1.8101	235.4906	248.0000	155.0000	174.6538	295.7000	138.7000	0.9000	7.9500	6.6572	61	56	9	5	\N
3	3	159.9824	\N	\N	\N	f	79.9967	2	7.0500	4.7853	24.9000	7.7650	0.1748	7.8000	0.2188	6.8295	0.0558	1.8190	227.2337	245.0000	25.0000	140.2663	155.0000	118.0000	0.3000	9.1583	6.5900	42	40	6	2	\N
3	4	100.0024	\N	\N	\N	f	30.0000	0	\N	1.3503	1.4500	4.2017	0.0920	4.2000	1.2002	6.8306	0.0248	1.8503	2.1062	2.2500	1.9500	141.1364	155.0000	130.1000	\N	\N	\N	6	6	0	0	\N
\.
