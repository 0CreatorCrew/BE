-- 선행 정상 배치 716·850의 타정 기록 4,586행과 발생보고서 0건을 확인한다.
-- 원본 CSV에서 716은 기준 배치(baseline), 850은 경고 배치(warning)다. 두 배치는 일탈의 비교 대상으로 쓰인다.
-- 새 DB에는 data/schema.sql, 기존 DB에는 data/alter/2026-12-04_user_session.sql을 먼저 적용한다.
-- 빈 시연 DB는 저장소 루트에서 uv sync 후 아래 명령으로 배치와 담당자를 1회 적재한다.
-- psql -X -h localhost -U p8_3 -d p8_3 -v action=import -f data/powder_trace/02_incident_717_851.sql
-- 같은 디렉터리에서 bash/zsh용 함수를 정의하면 비밀번호를 숨김 입력한다.
-- powder_psql() (
--     printf '계정 비밀번호: ' >&2
--     IFS= read -rs POWDER_TRACE_PASSWORD || return 1
--     printf '\n' >&2
--     export POWDER_TRACE_PASSWORD
--     psql -X -h localhost -U p8_3 -d p8_3 "$@"
-- )
-- 시연 데이터의 확인자 계정을 등록한 뒤 같은 비밀번호로 로그인하거나 배치 업무를 실행한다.
-- powder_psql -v action=setup -v person_id=-71602 -v login_id=reviewer -f data/powder_trace/01_normal_716_850.sql
-- powder_psql -v action=login -v login_id=reviewer -f data/powder_trace/01_normal_716_850.sql
-- powder_psql -v login_id=reviewer -f data/powder_trace/01_normal_716_850.sql

\set ON_ERROR_STOP on
\if :{?action}
    \set account_action :action
\else
    \set account_action records
\endif

-- 현재 연결에서 계정을 선택하고 클라이언트의 argon2-cffi로 비밀번호를 확인한다.
SELECT :'account_action' = 'setup' AS setup,
       :'account_action' NOT IN ('setup', 'login') AS run_workflow
\gset account_
\if :{?powder_account_only}
    \set account_check_baseline false
    \unset powder_account_only
\else
    \set account_check_baseline :account_run_workflow
\endif
\if :{?login_id}
\else
    \set login_id ''
\endif
\if :account_setup
    BEGIN ISOLATION LEVEL READ COMMITTED;
    \if :{?person_id}
    \else
        DO $$ BEGIN RAISE EXCEPTION '계정 등록에는 person_id가 필요합니다'; END $$;
    \endif
    \set expected_person :person_id
\else
    BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
    \set expected_person ''
\endif
\set account_has_password `test -n "${POWDER_TRACE_PASSWORD:+set}" && echo true || echo false`
SELECT btrim($1::text) <> '' AND char_length($1) <= 100 AND $2::boolean AS valid_input
\bind :login_id :account_has_password
\gset account_
\if :account_valid_input
\else
    DO $$ BEGIN RAISE EXCEPTION '로그인 실패 (로그인 ID와 비밀번호가 필요합니다)'; END $$;
\endif

\if :account_setup
    WITH incident_steps AS (
        SELECT s.operator_id, s.verifier_id, count(*) OVER (PARTITION BY o.batch_no) AS step_count
        FROM public.manufacturing_order o
        JOIN public.product_standard ps USING (ps_id)
        JOIN public.product p USING (product_id)
        JOIN public.campaign c USING (campaign_id)
        JOIN public.mo_step m USING (order_id)
        JOIN public.process pr USING (process_id)
        JOIN public.br_step s USING (order_id, step_no)
        JOIN public.br_step_equipment se USING (order_id, step_no)
        WHERE (o.batch_no,p.product_code,c.campaign_no) IN (('717','17','144'),('851','13','920013'))
          AND o.source_type = 'synthetic' AND pr.process_name = '타정'
    )
    SELECT EXISTS (
        SELECT FROM public.people p JOIN incident_steps s ON s.step_count = 1
        CROSS JOIN LATERAL (VALUES ('작업자', s.operator_id), ('확인자', s.verifier_id)) a(role, recorded_id)
        WHERE p.person_id = :'person_id'::integer AND p.role = a.role
          AND (p.person_id = a.recorded_id OR (a.recorded_id IS NULL AND NOT EXISTS (
              SELECT FROM public.people other WHERE other.role = a.role AND other.person_id <> p.person_id)))
        FOR UPDATE OF p
    ) AS eligible \gset account_
    \if :account_eligible
    \else
        DO $$ BEGIN RAISE EXCEPTION '717·851 타정 기록에서 등록할 담당자를 확정할 수 없습니다'; END $$;
    \endif
\endif

-- 없는 계정도 한 행을 반환해 이전 파일에서 사용한 psql 변수를 지운다.
SELECT p.person_id, p.person_id IS NOT NULL AND p.login_id IS NULL AND p.pwd_hash IS NULL AS unregistered,
       CASE WHEN p.login_id = $1 THEN p.pwd_hash END AS encoded,
       coalesce(p.login_id = $1 AND p.pwd_hash LIKE '$2a$%', false) AS legacy
FROM (VALUES (1)) AS one(n)
LEFT JOIN public.people p ON CASE WHEN $2::text = '' THEN p.login_id = $1
                                 ELSE p.person_id = nullif($2, '')::integer END
\bind :login_id :expected_person
\gset account_

\set account_valid false
\if :account_setup
    \set account_valid :account_unregistered
\endif
\if :account_legacy
    -- 이전 계정은 bcrypt 비밀번호를 확인한 뒤 setup에서만 Argon2id로 전환한다.
    \set powder_password ''
    \getenv powder_password POWDER_TRACE_PASSWORD
    SELECT n.nspname AS crypto_schema FROM pg_catalog.pg_extension e
    JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'pgcrypto' \gset account_
    SELECT CASE WHEN octet_length($1::text) BETWEEN 1 AND 72
                     AND $2::text ~ '^[$]2a[$](0[4-9]|[12][0-9]|3[01])[$][./A-Za-z0-9]{53}$'
                THEN :"account_crypto_schema".crypt($1, $2) = $2 ELSE false END AS valid
    \bind :powder_password :account_encoded
    \gset account_
    \unset powder_password
\elif :{?account_encoded}
    \setenv POWDER_TRACE_ENCODED :account_encoded
    \set account_result `uv run --no-sync python -c 'import os; from argon2 import PasswordHasher; PasswordHasher().verify(os.environ["POWDER_TRACE_ENCODED"], os.environ["POWDER_TRACE_PASSWORD"]); print("verified")' 2>/dev/null`
    \setenv POWDER_TRACE_ENCODED
    SELECT :'account_result' = 'verified' AS valid \gset account_
\endif
\unset account_encoded
\if :account_valid
\elif :account_setup
    DO $$ BEGIN RAISE EXCEPTION '로그인 실패 (기존 계정의 로그인 ID 또는 비밀번호가 다릅니다)'; END $$;
\else
    DO $$ BEGIN RAISE EXCEPTION '로그인 실패'; END $$;
\endif

SELECT :'account_setup'::boolean AND (:'account_unregistered'::boolean OR :'account_legacy'::boolean) AS write_hash
\gset account_
\if :account_write_hash
    \set account_hash `uv run --no-sync python -c 'import os; from argon2 import PasswordHasher; print(PasswordHasher().hash(os.environ["POWDER_TRACE_PASSWORD"]))'`
    SELECT $1::text LIKE '$argon2id$%' AS hash_ok
    \bind :account_hash
    \gset account_
    \if :account_hash_ok
        UPDATE public.people SET login_id = $1, pwd_hash = $2 WHERE person_id = $3::integer
        \bind :login_id :account_hash :account_person_id
        \g
    \else
        DO $$ BEGIN RAISE EXCEPTION '계정 등록 실패. 비밀번호 입력과 클라이언트의 uv sync를 확인하세요'; END $$;
    \endif
    \unset account_hash
\endif
\set powder_login_person_id :account_person_id
SELECT person_id, person_name, role FROM public.people WHERE person_id = :'powder_login_person_id'::integer;
COMMIT;

\if :account_check_baseline
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
-- 기준값은 tests/csv/{13,17}_powder_trace.csv의 tableting 행에서 계산했다.
-- 각 배치의 관측 순번은 1부터 CSV 행 수까지 연속이다. 추가 행에는 중복 순번과 범위 밖 순번이 포함된다.
DECLARE normal_checks SCROLL CURSOR FOR
WITH expected (batch_no, product_code, campaign_no, csv_rows, csv_sha256) AS (
    VALUES
        ('716', '17', '144',    2447, 'eebce5cb88bc73b610f9872daecc1be513cb21eb649efe846d3c50c87c014123'),
        ('850', '13', '920013', 2139, 'e3f5e8e41c230ae147613a7582c0a7fe9ed8c3e314e7b59fbfde3ba66583ac59')
),
observations AS (
    SELECT o.batch_no, l.sample_seq, x.csv_rows,
           (p.product_code = x.product_code AND c.campaign_no = x.campaign_no
            AND o.source_type = 'synthetic' AND br.record_id IS NOT NULL
            AND o.batch_size = 100000 AND o.batch_size_unit = '정'
            AND ps.standard_batch_size = 100000 AND ps.batch_size_unit = '정'
            AND s.step_no = 1 AND proc.process_name = '타정' AND s.yield_lower_limit = 95.0
            AND eq.equipment_name = '테스트 타정기'
            AND l.observed_at_precision = 'minute'
            -- 716은 원통부 높이와 제조지시·제조기록·공정 기준·공정 기록의 모든 필드를 확인한다.
            AND CASE WHEN o.batch_no = '716'
                     THEN l.tbl_cyl_height = 2 AND o IS NOT NULL AND br IS NOT NULL
                          AND s IS NOT NULL AND bs IS NOT NULL
                          -- 마지막 관측의 누적 양품으로 공정 생산량과 공정·배치 수율을 검산한다.
                          AND (l.sample_seq <> x.csv_rows OR (
                              bs.actual_output = l.produced
                              AND bs.yield_pct * o.batch_size = 100.0 * l.produced
                              AND br.batch_yield = bs.yield_pct
                          ))
                     ELSE l.tbl_cyl_height IS NULL END
           ) IS TRUE AS references_ok,
           -- 순번·시각·측정값·누적 수량을 아래 순서로 직렬화한다. NULL은 ~, 필드 구분은 |,
           -- 행 구분은 LF이며 마지막 개행은 없다. 숫자의 소수부 끝 0은 제거한다.
           array_to_string(ARRAY[
               l.sample_seq::text, to_char(l.observed_at, 'YYYY-MM-DD"T"HH24:MI:SS.US'),
               trim_scale(l.tbl_speed)::text,       trim_scale(l.fom)::text,
               trim_scale(l.main_comp)::text,       trim_scale(l.pre_comp)::text,
               trim_scale(l.tbl_fill)::text,        trim_scale(l.main_cyl_height)::text,
               trim_scale(l.pre_cyl_height)::text,  trim_scale(l.stiffness)::text,
               trim_scale(l.ejection)::text,        trim_scale(l.srel)::text,
               l.produced::text, l.waste::text
           ], '|', '~') AS sample_text
    FROM public.br_tableting_log l
    JOIN public.manufacturing_order o USING (order_id)
    JOIN expected x ON x.batch_no = o.batch_no
    LEFT JOIN public.campaign c ON c.campaign_id = o.campaign_id
    LEFT JOIN public.product_standard ps ON ps.ps_id = o.ps_id
    LEFT JOIN public.product p ON p.product_id = ps.product_id
    LEFT JOIN public.batch_record br ON br.order_id = o.order_id
    LEFT JOIN public.br_step_equipment se
        ON (se.order_id, se.step_no, se.equipment_id) = (l.order_id, l.step_no, l.equipment_id)
    LEFT JOIN public.equipment eq ON eq.equipment_id = se.equipment_id
    LEFT JOIN public.br_step bs ON (bs.order_id, bs.step_no) = (se.order_id, se.step_no)
    LEFT JOIN public.mo_step s ON (s.order_id, s.step_no) = (bs.order_id, bs.step_no)
    LEFT JOIN public.process proc ON proc.process_id = s.process_id
),
stored AS (
    SELECT batch_no, count(*) AS db_rows,
           count(DISTINCT sample_seq) FILTER (WHERE sample_seq BETWEEN 1 AND csv_rows) AS found_seq,
           count(*) FILTER (WHERE NOT references_ok) AS reference_errors,
           encode(sha256(convert_to(
               string_agg(sample_text, E'\n' ORDER BY sample_seq, sample_text), 'UTF8'
           )), 'hex') AS db_sha256
    FROM observations
    GROUP BY batch_no
),
checks AS (
    SELECT batch_no, x.csv_rows, coalesce(s.db_rows, 0) AS db_rows,
           x.csv_rows - coalesce(s.found_seq, 0) AS missing_seq,
           coalesce(s.db_rows, 0) - coalesce(s.found_seq, 0) AS extra_rows,
           coalesce(s.reference_errors, 0) AS reference_errors,
           (SELECT count(*) FROM public.incident_report i JOIN public.manufacturing_order m USING (order_id)
            WHERE m.batch_no = x.batch_no) AS incident_count,
           x.csv_sha256 IS NOT DISTINCT FROM s.db_sha256 AS values_match
    FROM expected x LEFT JOIN stored s USING (batch_no)
)
SELECT current_database() AS "DB",
       CASE WHEN grouping(batch_no) = 1 THEN '합계' ELSE batch_no END AS "배치",
       sum(csv_rows) AS "CSV 행", sum(db_rows) AS "DB 행",
       sum(missing_seq) AS "누락 순번", sum(extra_rows) AS "추가 행",
       sum(reference_errors) AS "기준정보 불일치 행",
       sum(incident_count) AS "발생보고서 수",
       CASE WHEN bool_and(values_match) THEN '일치' ELSE '불일치' END AS "원본값 대조",
       CASE WHEN bool_and(missing_seq = 0 AND extra_rows = 0 AND reference_errors = 0
                          AND values_match AND incident_count = 0) THEN 'PASS' ELSE 'FAIL' END AS "판정"
FROM checks
GROUP BY GROUPING SETS ((batch_no), ())
ORDER BY grouping(batch_no), batch_no;
FETCH ALL FROM normal_checks;
MOVE ABSOLUTE 0 IN normal_checks;
DO $$
DECLARE
    checks refcursor := 'normal_checks';
    result record;
BEGIN
    LOOP
        FETCH checks INTO result;
        EXIT WHEN NOT FOUND;
        IF result."판정" IS DISTINCT FROM 'PASS' THEN
            RAISE EXCEPTION '정상 배치 % 검증 실패', result."배치";
        END IF;
    END LOOP;
END $$;
CLOSE normal_checks;

-- 각 배치에서 타정 속도가 처음 양수가 된 관측과 연결된 제조지시서·설비를 표시한다.
-- 제품 13의 수율 하한은 CSV의 승인값이고 제품 17의 수율 하한은 검증용 설정값이다.
SELECT DISTINCT ON (o.batch_no)
       o.batch_no AS "배치", o.batch_size AS "지시 수량(정)", s.yield_lower_limit AS "수율 하한(%)",
       eq.equipment_name AS "설비", l.sample_seq AS "관측 순번", l.observed_at AS "관측 시각",
       l.tbl_speed AS "타정 속도(정/h)", l.main_comp AS "본압축력(kN)",
       l.produced AS "누적 양품(정)", l.waste AS "누적 폐기(정)"
FROM public.br_tableting_log l
JOIN public.manufacturing_order o USING (order_id)
JOIN public.mo_step s USING (order_id, step_no)
JOIN public.equipment eq USING (equipment_id)
WHERE o.batch_no IN ('716', '850') AND l.tbl_speed > 0
ORDER BY o.batch_no, l.sample_seq, l.step_no, l.equipment_id;

COMMIT;
\endif
