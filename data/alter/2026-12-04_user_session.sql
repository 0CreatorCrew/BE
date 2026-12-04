BEGIN;
SET LOCAL search_path = public;

ALTER TABLE people ADD COLUMN login_id VARCHAR(100),
    ADD COLUMN pwd_hash TEXT,
    ADD CONSTRAINT people_login_id_key UNIQUE (login_id);
ALTER TABLE chat_thread ADD COLUMN owner_person_id INTEGER
    REFERENCES people (person_id) ON DELETE SET NULL;

COMMIT;

-- 롤백 시 계정과 대화 소유자 연결을 먼저 백업한다.
-- BEGIN;
-- ALTER TABLE public.chat_thread DROP COLUMN owner_person_id;
-- ALTER TABLE public.people DROP COLUMN pwd_hash, DROP COLUMN login_id;
-- COMMIT;
