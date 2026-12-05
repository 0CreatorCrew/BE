-- data/schema.sql이 적용된 빈 시연 DB에 배치와 담당자를 한 번 적재한다.
-- 저장소 루트에서 실행한다. -v batch_no=716처럼 지정하면 한 배치만 적재한다.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_temp, public;
SET LOCAL TIME ZONE 'UTC';
\if :{?batch_no}
    SET LOCAL powder_trace.batch TO :'batch_no';
\else
    SET LOCAL powder_trace.batch TO '';
\endif

\ir powder_trace/load_csv.sql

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

-- 타정 관측 구간의 깨짐 수량을 더해 공정 전체 손실로 기록한다.
INSERT INTO public.br_step_loss
    (loss_seq, step_no, order_id, loss_type, loss_qty, loss_unit, scope_type, source_ref)
SELECT 1, 1, b.order_id, '깨짐', sum(s.chipping_reject_qty_interval), '정', 'STEP_TOTAL',
       format('data/csv/%s_powder_trace.csv · chipping_reject_qty_interval', b.code)
FROM trace_source s JOIN import_batches b USING (code, campaign, batch)
WHERE s.record_type = 'tableting'
GROUP BY b.order_id, b.code
HAVING count(s.chipping_reject_qty_interval) = count(*);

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
