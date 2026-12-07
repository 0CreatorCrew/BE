\set ON_ERROR_STOP on

BEGIN;
SET LOCAL search_path = public;

ALTER TABLE people ADD COLUMN IF NOT EXISTS login_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS pwd_hash TEXT;
ALTER TABLE chat_thread ADD COLUMN IF NOT EXISTS owner_person_id INTEGER;

DO $$
DECLARE
    mismatch record;
    login_unique_matches boolean;
    owner_fk_matches boolean;
    owner_fk constant text := 'FOREIGN KEY (owner_person_id) REFERENCES people(person_id) ON DELETE SET NULL';
BEGIN
    SELECT spec.*, format_type(a.atttypid, a.atttypmod) AS actual_type INTO mismatch
    FROM (VALUES ('people'::regclass, 'login_id', 'character varying(100)'),
                 ('people'::regclass, 'pwd_hash', 'text'),
                 ('chat_thread'::regclass, 'owner_person_id', 'integer')) AS spec(tbl, col, expected_type)
    JOIN pg_attribute a ON a.attrelid=spec.tbl AND a.attname=spec.col
    WHERE format_type(a.atttypid, a.atttypmod) <> spec.expected_type
       OR a.attnotnull OR a.atthasdef OR a.attidentity <> ''
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '%.% 열 정의가 다릅니다 (현재 타입 %, 기대 타입 %, NULL 허용, 기본값 없음)',
            mismatch.tbl, mismatch.col, mismatch.actual_type, mismatch.expected_type;
    END IF;

    -- bool_and는 대상 제약이 없으면 NULL, 하나라도 정의가 다르면 false다.
    SELECT bool_and(pg_get_constraintdef(c.oid)='UNIQUE (login_id)') INTO login_unique_matches
    FROM pg_constraint c JOIN pg_attribute a ON a.attrelid=c.conrelid AND c.conkey=ARRAY[a.attnum]
    WHERE c.conrelid='people'::regclass AND c.contype='u' AND a.attname='login_id';
    IF login_unique_matches IS FALSE THEN
        RAISE EXCEPTION 'people.login_id 고유 제약 정의가 다릅니다 (기대값 UNIQUE (login_id))';
    ELSIF login_unique_matches IS NULL THEN
        ALTER TABLE people ADD CONSTRAINT people_login_id_key UNIQUE (login_id);
    END IF;

    SELECT bool_and(pg_get_constraintdef(c.oid)=owner_fk) INTO owner_fk_matches
    FROM pg_constraint c JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=ANY(c.conkey)
    WHERE c.conrelid='chat_thread'::regclass AND c.contype='f' AND a.attname='owner_person_id';
    IF owner_fk_matches IS FALSE THEN
        RAISE EXCEPTION 'chat_thread.owner_person_id 외래 키 정의가 다릅니다 (기대값 %)', owner_fk;
    ELSIF owner_fk_matches IS NULL THEN
        ALTER TABLE chat_thread ADD CONSTRAINT chat_thread_owner_person_id_fkey
            FOREIGN KEY (owner_person_id) REFERENCES people (person_id) ON DELETE SET NULL;
    END IF;
END $$;

COMMIT;

-- 아래는 세 열을 모두 신규 생성한 DB의 롤백이다. 기존 열이 있던 DB는 적용 전 정의를 복원한다.
-- 롤백 시 계정과 대화 소유자 연결을 먼저 백업한다.
-- BEGIN;
-- ALTER TABLE public.chat_thread DROP COLUMN owner_person_id;
-- ALTER TABLE public.people DROP COLUMN pwd_hash, DROP COLUMN login_id;
-- COMMIT;
