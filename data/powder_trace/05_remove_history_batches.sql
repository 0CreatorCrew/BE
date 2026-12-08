-- [선택 기능] 04_history_batches.sql이 만든 합성 이력 배치(제품 13: 838~849, 제품 17: 704~715)를 지운다.
-- 배치 번호 범위와 작업 내용의 '(합성 이력)' 표시가 모두 맞는 배치만 지우므로, 시나리오 배치(716~718, 850~852)나
-- 같은 번호로 직접 만든 배치는 건드리지 않는다. 지울 것이 없으면 아무 일도 하지 않는다.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = public;

CREATE TEMP TABLE history_orders ON COMMIT DROP AS
SELECT o.order_id
FROM manufacturing_order o JOIN br_step s ON s.order_id = o.order_id AND s.step_no = 3
WHERE o.source_type = 'synthetic'
  AND o.batch_no ~ '^(8(3[89]|4[0-9])|70[4-9]|71[0-5])$'
  AND s.work_desc LIKE '%(합성 이력)';
-- 발생보고서나 알림이 가리키는 배치는 지우지 않는다.
DO $$ BEGIN
    IF EXISTS (SELECT FROM incident_report r JOIN history_orders h USING (order_id))
       OR EXISTS (SELECT FROM notification n JOIN history_orders h USING (order_id)) THEN
        RAISE EXCEPTION '이력 배치를 참조하는 발생보고서나 알림이 있어 지울 수 없습니다';
    END IF;
END $$;

DELETE FROM br_ipc_result WHERE order_id IN (SELECT order_id FROM history_orders);
DELETE FROM br_tableting_summary WHERE order_id IN (SELECT order_id FROM history_orders);
DELETE FROM br_step_equipment WHERE order_id IN (SELECT order_id FROM history_orders);
DELETE FROM br_step WHERE order_id IN (SELECT order_id FROM history_orders);
DELETE FROM batch_record WHERE order_id IN (SELECT order_id FROM history_orders);
DELETE FROM mo_step WHERE order_id IN (SELECT order_id FROM history_orders);
DELETE FROM manufacturing_order WHERE order_id IN (SELECT order_id FROM history_orders);

SELECT count(*) AS removed FROM history_orders;

COMMIT;
