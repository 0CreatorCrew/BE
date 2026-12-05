-- 기존 DB의 사람에게 로그인 정보를 등록할 수 있게 한다.
-- psql -X -v ON_ERROR_STOP=1 -d p8_3 -f data/alter/2026-12-04_people_login.sql
BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;

ALTER TABLE public.people
    ADD COLUMN IF NOT EXISTS login_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS pwd_hash TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_constraint WHERE conrelid = 'public.people'::regclass
          AND conname = 'people_login_id_key' AND pg_get_constraintdef(oid) = 'UNIQUE (login_id)'
    ) THEN
        ALTER TABLE public.people ADD CONSTRAINT people_login_id_key UNIQUE (login_id);
    END IF;
END $$;

COMMIT;
