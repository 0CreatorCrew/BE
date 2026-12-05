-- 후속 정상 배치 718·852의 타정 기록 4,564행과 발생보고서 0건을 확인한다.
-- 두 배치의 CSV 역할은 follow_up이다. 718은 717, 852는 851의 CAPA 후속 평가 대상이다.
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
-- powder_psql -v action=setup -v person_id=-71602 -v login_id=reviewer -f data/powder_trace/03_normal_718_852.sql
-- powder_psql -v action=login -v login_id=reviewer -f data/powder_trace/03_normal_718_852.sql
-- powder_psql -v login_id=reviewer -f data/powder_trace/03_normal_718_852.sql

\set ON_ERROR_STOP on
\set powder_account_only true
\ir 01_normal_716_850.sql

\if :account_run_workflow
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
-- 기준값은 tests/csv/{13,17}_powder_trace.csv의 tableting 행에서 계산했다.
-- 각 배치의 관측 순번은 1부터 CSV 행 수까지 연속이다. 추가 행에는 중복 순번과 범위 밖 순번이 포함된다.
DECLARE normal_checks SCROLL CURSOR FOR
WITH expected (batch_no, product_code, campaign_no, csv_rows, csv_sha256) AS (
    VALUES
        ('718', '17', '144',    2437, '971bb84e06ed9cfb7e49cce259fa2f940872f0d387c397f16af5934949e012fd'),
        ('852', '13', '920013', 2127, 'a197f2e40ee7be55509e616bff12c2aa051297f38c6de75e2464a870641b1668')
),
observations AS (
    SELECT o.batch_no, l.sample_seq, x.csv_rows,
           (p.product_code = x.product_code AND c.campaign_no = x.campaign_no
            AND o.source_type = 'synthetic' AND br.record_id IS NOT NULL
            AND o.batch_size = 100000 AND o.batch_size_unit = '정'
            AND ps.standard_batch_size = 100000 AND ps.batch_size_unit = '정'
            AND s.step_no = 1 AND proc.process_name = '타정' AND s.yield_lower_limit = 95.0
            AND eq.equipment_name = '테스트 타정기'
            AND l.observed_at_precision = 'minute' AND l.tbl_cyl_height IS NULL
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
WHERE o.batch_no IN ('718', '852') AND l.tbl_speed > 0
ORDER BY o.batch_no, l.sample_seq, l.step_no, l.equipment_id;

COMMIT;
\endif
