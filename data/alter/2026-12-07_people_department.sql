-- 사용자 부서(people.department) 추가. 2026-12-07 SCRUM-81
-- data/schema.sql은 빈 DB용이다. 이미 데이터가 있는 DB에는 이 스크립트를 적용한다.
--   psql "host=... dbname=... user=... sslmode=require" -v ON_ERROR_STOP=1 -f data/alter/2026-12-07_people_department.sql
-- 순서: 이 스크립트 → 새 서버 배포(없으면 로그인이 실패한다) → data/dump.sql
-- 다시 실행해도 안전하다. 기존 사용자의 부서는 NULL로 남는다.

BEGIN;

ALTER TABLE people ADD COLUMN IF NOT EXISTS department VARCHAR(50);
COMMENT ON COLUMN people.department IS '부서. 화면 사용자 칸에 표시. 모르면 NULL';

COMMIT;
