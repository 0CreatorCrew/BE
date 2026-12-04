-- people_login.sql을 먼저 적용한 DB도 같은 계정과 대화 소유자 열을 사용한다.
BEGIN;
SET LOCAL search_path = public;

ALTER TABLE people ADD COLUMN IF NOT EXISTS login_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS pwd_hash TEXT;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_constraint WHERE conrelid = 'public.people'::regclass
          AND conname = 'people_login_id_key' AND pg_get_constraintdef(oid) = 'UNIQUE (login_id)'
    ) THEN
        ALTER TABLE people ADD CONSTRAINT people_login_id_key UNIQUE (login_id);
    END IF;
END $$;
ALTER TABLE chat_thread ADD COLUMN IF NOT EXISTS owner_person_id INTEGER
    REFERENCES people (person_id) ON DELETE SET NULL;

COMMIT;

-- 롤백 시 계정과 대화 소유자 연결을 먼저 백업한다.
-- BEGIN;
-- ALTER TABLE public.chat_thread DROP COLUMN owner_person_id;
-- ALTER TABLE public.people DROP COLUMN pwd_hash, DROP COLUMN login_id;
-- COMMIT;
