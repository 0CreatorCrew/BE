-- 알림 공통 모듈(수율 일탈·이상 추세 알림)을 위한 스키마 변경. 2026-12-04
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 RDS에는 이 스크립트를 적용한다.
-- psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-04_notification.sql
-- 트랜잭션 하나로 실행되므로 중간에 실패하면 전체 롤백된다.
-- 적용 전 확인: 같은 (recipient_id, order_id, notification_type) 알림이 2건 이상 있으면 3번 UNIQUE가 실패한다.

BEGIN;

-- 1. 감지 당시 값 스냅샷 (일탈 팝업: 공정, 실제 수율, 적용 하한)
ALTER TABLE notification
    ADD COLUMN step_no INTEGER,
    ADD COLUMN yield_pct NUMERIC(6,3),
    ADD COLUMN yield_lower_limit NUMERIC(6,3);
COMMENT ON COLUMN notification.step_no IS '공정 순서. 감지된 공정 (mo_step). 공정과 무관한 알림이면 NULL';
COMMENT ON COLUMN notification.yield_pct IS '감지 당시 실제 수율(%)';
COMMENT ON COLUMN notification.yield_lower_limit IS '감지 당시 적용 하한(%). 부족분 = 적용 하한 - 실제 수율 (%p)';

-- 2. 감지된 공정
ALTER TABLE notification ADD CONSTRAINT notification_step_no_fkey
    FOREIGN KEY (step_no, order_id) REFERENCES mo_step (step_no, order_id);

-- 3. 수신자·배치·공정·유형마다 1건 (감지 재전송·RCA 재실행에도 건수·읽음 상태 유지)
ALTER TABLE notification ADD CONSTRAINT notification_dedup_key
    UNIQUE NULLS NOT DISTINCT (recipient_id, order_id, step_no, notification_type);
COMMENT ON CONSTRAINT notification_dedup_key ON notification IS '수신자·배치·공정·유형마다 알림 1건. 같은 감지 결과를 다시 받거나 RCA를 다시 실행해도 늘지 않는다';

-- 4. 읽음 의미 정리: 배지 = 미읽음 건수, 나중에 보기·닫기는 상태를 바꾸지 않는다
COMMENT ON COLUMN notification.notification_type IS '알림 유형. incident_report.incident_type과 같은 값 (수율 이상 / 수율 일탈). 화면 이름은 수율 이상 → 이상 추세';
COMMENT ON COLUMN notification.read_at IS '읽은 일시. NULL이면 안 읽음 (빨간 점, 종 배지 건수). 지금 확인하기·수율 대시보드에서 보기로 배치를 열면 최초 한 번 채움';
COMMENT ON COLUMN notification.dismissed_at IS '사용하지 않음. 나중에 보기·알림 센터 닫기는 화면만 닫고 알림 상태를 바꾸지 않는다';

COMMIT;
