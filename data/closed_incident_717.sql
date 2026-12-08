-- 배치 717의 수율 일탈을 발생부터 종결까지 끝난 사건으로 만든다. dump.sql이 같은 트랜잭션에서 포함하므로 직접 실행하지 않는다.
-- 서술과 결론은 717 보고서 4종(발생·RCA·CAPA·완료)을 따르고, 수치는 data/csv/17_powder_trace.csv에서 계산한 값을 쓴다.
-- 보고서에 기록이 없던 일정·담당자·최종 처분은 시연용 값이다. RCA Agent가 분석한 사건이 아니라 rca_agent_run은 만들지 않는다.
-- 사건이 '발생보고서 확인 중'이고 RCA 보고서가 없을 때만 한 번 넣는다. 조치 후 평가 배치 718이 있어야 한다.
DO $closed$
DECLARE
    inc incident_report;
    followup_order integer;
    rca integer;
    capa integer;
    h1 integer;
BEGIN
    SELECT i.* INTO inc FROM incident_report i
    WHERE i.incident_no = 'INC-SIM-17-717' AND i.status = '발생보고서 확인 중'
      AND NOT EXISTS (SELECT FROM rca_report r WHERE r.incident_id = i.incident_id);
    SELECT o.order_id INTO followup_order
    FROM manufacturing_order o JOIN br_step s ON s.order_id = o.order_id AND s.step_no = 3
    WHERE o.batch_no = '718' AND o.source_type = 'synthetic';
    IF inc.incident_id IS NULL OR followup_order IS NULL THEN
        RETURN;
    END IF;

    -- 1. 발생보고서
    UPDATE incident_report SET
        status = '완료',
        reported_at = '2020-08-26 17:30',
        process_boundary = '타정 투입부터 외관 선별 완료까지. 양품 94,217정 + 치핑 폐기 4,783정 + 기타 폐기 1,000정 = 투입 기준 100,000정',
        occurrence_detail = '선별 전 생산량 99,000정 중 4,783정을 치핑으로 폐기해 타정 수율이 94.217%로 하한 95.000%에 0.783%p 미달했다. 11:20~12:50 구간에 치핑 폐기 4,300정이 집중됐고 이 구간의 최대 배출력은 295.7 N이었다.',
        field_check_result = '금형 배출 직후, 이송부 접촉 전에 정제 모서리 치핑이 관찰됐다.',
        initial_assessment = '모서리 치핑에 따른 양품 감소를 확인했다. 원인은 RCA에서 조사한다.',
        initial_action = '배치 717 출하 보류. 후속 배치 718에 밀폐 대기·이송을 적용해 개방 노출을 3분으로 줄였다.',
        initial_action_from = '2020-08-26 17:15',
        initial_action_to = '2020-08-26 17:30',
        initial_action_done = true,
        initial_action_person_id = inc.engineer_id,
        disposition = '출하 보류 및 격리',
        approver_id = inc.engineer_id,
        approved_at = '2020-08-26 17:40',
        updated_at = '2020-09-08 11:00'
    WHERE incident_id = inc.incident_id;
    UPDATE notification SET read_at = '2020-08-26 17:15'
    WHERE order_id = inc.order_id AND step_no = inc.step_no AND recipient_id IN (inc.engineer_id, inc.qa_id)
      AND notification_type = '수율 일탈' AND read_at IS NULL;

    -- 2. RCA 보고서
    INSERT INTO rca_report (
        rca_no, department, started_at, ended_at, investigation_scope, observed_problem,
        other_hypotheses, evidence_ref, five_why, limitations, incident_id, investigator_id, updated_at
    ) VALUES (
        'RCA-SIM-17-717', '타정 공정팀', '2020-08-27 09:00', '2020-08-28 15:00',
        '캠페인 144에서 직전 배치 716을 기준으로 사건 배치 717(2020-08-26 10:08~17:12)을 조사했다. 배치 718은 밀폐 대기 적용 후 효과 확인에 사용했다.',
        '금형에서 정제가 배출된 직후, 이송부에 닿기 전에 모서리 치핑이 관찰됐다. 11:20~12:50 구간에서 최대 배출력 295.7 N과 치핑 폐기 4,300정이 기록됐고 구간 밖 치핑 폐기는 483정이었다.',
        '배출력 상승은 금형 배출 시점의 공정 신호였다. 금형 결함과 작업자 설정 변경을 확인할 기록은 없었다. 주성분 로트는 배치 716과 같았고, 선별 수량의 합은 투입 기준 수량과 일치했다. 배치 717과 718의 상대습도는 모두 58%로 습도 자체의 독립 효과는 평가하지 않았다.',
        E'타정 기록: 배치 716·717·718\n용기 투입 시 수분: 717-A~717-E\n개방·밀폐 비교시험 P17-OPEN-CLOSED-01\n발생보고서 INC-SIM-17-717',
        E'① 수율 하한 미달: 치핑으로 4,783정을 선별 폐기해 양품이 94,217정으로 줄었다.\n② 손실 집중: 배출력이 상승한 11:20~12:50 구간에 치핑 폐기 4,300정이 집중됐다.\n③ 배출 조건: 비교시험에서 투입 수분이 높은 개방 조건의 배출력과 치핑률이 높았다.\n④ 수분 증가: 개방 대기한 용기 B·C의 수분이 3.0%에서 3.60%·4.06%로 높아졌다. 밀폐 용기는 3.09~3.12%였다.\n⑤ 작업 절차: 대기 절차가 개방을 허용해 분말이 최대 64분간 노출됐다.',
        '비교시험은 조건별 한 회이며 조치 효과는 후속 배치 한 건에서 확인했다.',
        inc.incident_id, inc.engineer_id, '2020-08-28 15:00'
    ) RETURNING rca_id INTO rca;

    INSERT INTO rca_hypothesis (rca_id, hypothesis_code, category_6m, title, hypothesis_text, key_value, review_status, priority, rationale)
    VALUES (rca, 'H1', '방법', '혼합분말 개방 대기', '개방 대기 중 혼합분말이 흡습해 배출력과 치핑이 증가했다.', '64분', '채택', 1,
            '대기 방식만 달리한 비교시험에서 개방 조건의 치핑률이 4.4%p 높았고, 밀폐 대기를 적용한 718에서 수율이 회복됐다.')
    RETURNING hypothesis_id INTO h1;
    INSERT INTO rca_hypothesis (rca_id, hypothesis_code, category_6m, title, hypothesis_text, key_value, review_status, priority, rationale)
    VALUES
        (rca, 'H2', '환경', '작업실 습도 상승', '작업실 상대습도가 높아 치핑이 증가했다.', '58%', '보류', 2,
         '717과 718의 상대습도가 모두 58%인데 718은 정상이었다. 습도 자체의 독립 효과는 평가하지 않았다.'),
        (rca, 'H3', '설비', '금형 결함', '금형 결함으로 배출력이 상승했다.', '295.7N', '보류', 3,
         '배출력 상승은 확인했으나 금형 결함을 확인할 기록이 없다.'),
        (rca, 'H4', '인력', '작업자 설정 변경', '작업자가 타정 설정을 바꿔 치핑이 증가했다.', NULL, '미확인', 4,
         '설정 변경을 확인할 기록이 없다.'),
        (rca, 'H5', '자재', '원료 로트 차이', '원료 로트가 달라 치핑이 증가했다.', NULL, '기각', 5,
         '배치 716과 같은 주성분 로트를 사용했다.'),
        (rca, 'H6', '측정', '선별 수량 집계 오류', '선별 수량을 잘못 집계해 수율이 낮게 계산됐다.', NULL, '기각', 6,
         '양품·치핑 폐기·기타 폐기의 합이 투입 기준 100,000정과 일치한다.');

    INSERT INTO rca_five_why (hypothesis_id, rca_id, why_seq, question, answer, confirmation, evidence) VALUES
        (h1, rca, 1, '왜 수율이 하한에 미달했나', '치핑으로 4,783정을 선별 폐기해 양품이 94,217정으로 줄었다.', '확인',
         '[{"kind":"record","summary":"717 타정 수율 94.217%, 하한 95.000%, 치핑 폐기 4,783정","batches":["717"],"variables":["yield_pct"]}]'),
        (h1, rca, 2, '왜 치핑이 늘었나', '배출력이 상승한 11:20~12:50 구간에 치핑 폐기 4,300정이 집중됐다.', '확인',
         '[{"kind":"record","summary":"717 최대 배출력 295.7 N, 716 최대 155 N","batches":["717","716"],"variables":["ejection_max"]}]'),
        (h1, rca, 3, '왜 배출력이 상승했나', '투입 수분이 높은 분말에서 배출력과 치핑률이 높았다.', '확인',
         '[{"kind":"record","summary":"비교시험 개방/밀폐: 수분 3.6%/3.1%, 최대 배출력 228/153 N, 치핑 50/6정(각 1,000정)","batches":["717"]}]'),
        (h1, rca, 4, '왜 분말 수분이 높아졌나', '용기 B는 25분, C는 64분 개방 대기해 수분이 3.60%, 4.06%로 높아졌다.', '확인',
         '[{"kind":"record","summary":"개방 용기 B 3.60%, C 4.06%, 밀폐 용기 A·D·E 3.09~3.12%","batches":["717"],"variables":["ipc_powder_container_moisture"]}]'),
        (h1, rca, 5, '왜 분말을 개방해 두었나', '대기 절차가 개방을 허용했다.', '추정',
         '[{"kind":"domain","summary":"대기 절차 문서는 시스템에 등록되어 있지 않음"}]');

    INSERT INTO rca_root_cause (cause_no, rca_id, category_6m, cause_desc, adoption_evidence, hypothesis_id)
    VALUES (1, rca, '방법',
        '개방 대기 중 혼합분말이 흡습해 타정 시 배출력이 상승하고 모서리 치핑이 증가하여 수율이 낮아졌다.',
        '대기 방식만 달리한 비교에서 개방 조건의 치핑률은 5.0%로 밀폐 조건 0.6%보다 4.4%p 높았다. 같은 온습도와 전체 대기시간에서 개방 노출을 3분으로 줄인 배치 718은 최대 배출력 155 N, 치핑 폐기 700정, 타정 수율 98.300%였다.',
        h1);

    INSERT INTO rca_data_source (rca_id, source_system, data_item, data_detail, category_6m, current_value, usual_value, factor_order, related_causes, variable_name)
    VALUES
        (rca, 'MES', '최대 배출력', '배치 717과 직전 배치 716의 타정 기록', '설비', '295.7N', '155N', 1, 'R1', 'ejection_max'),
        (rca, 'LIMS', '용기 투입 시 수분', '용기 A~E 평균. 개방 용기 B 3.60%, C 4.06%. 평소 값은 배치 716의 투입 전 수분', '방법', '3.39%', '3.1%', 2, 'R1', 'ipc_powder_container_moisture'),
        (rca, 'LIMS', '작업실 상대습도', '배치 717과 직전 배치 716의 작업실 기록', '환경', '58%', '45%', 3, '보류', 'ipc_powder_room_rh'),
        (rca, 'LIMS', '개방 대기 치핑률', '비교시험 P17-OPEN-CLOSED-01. 이번 값은 개방, 평소 값은 밀폐 조건', '방법', '5%', '0.6%', NULL, 'R1', NULL),
        (rca, 'MES', '치핑 폐기', '배치 717과 직전 배치 716의 선별 기록', '측정', '4783정', '600정', NULL, 'R1', NULL),
        (rca, 'MES', '주성분 로트', '배치 716·717이 같은 로트 사용', '자재', 'DEMO-17-API-01', 'DEMO-17-API-01', NULL, '기각', NULL),
        (rca, 'MES', '타정 설정 변경', '설정 변경을 확인할 기록 없음', '인력', '기록 없음', NULL, NULL, '미확인', NULL);

    INSERT INTO notification (notification_type, title, summary, created_at, read_at, recipient_id, order_id, step_no)
    VALUES ('RCA 보고서', 'RCA 보고서 작성 완료, Batch 717', '타정 RCA-SIM-17-717 작성이 끝났습니다. 검토·승인해 주세요',
            '2020-08-28 15:00', '2020-08-28 16:00', inc.qa_id, inc.order_id, inc.step_no)
    ON CONFLICT ON CONSTRAINT notification_dedup_key DO NOTHING;

    -- 3. CAPA 보고서와 조치 이행
    INSERT INTO capa_plan (capa_no, plan_version, written_date, approved_date, rca_id, owner_id, approver_id, updated_at,
                           report_approver_id, report_approved_at)
    VALUES ('CAPA-SIM-17-717', 'v1.0', '2020-08-31', '2020-08-31', rca, inc.qa_id, inc.qa_id, '2020-09-07 16:00',
            inc.qa_id, '2020-09-07 16:00')
    RETURNING capa_id INTO capa;

    INSERT INTO capa_action (
        action_type, cause_no, rca_id, risk_desc, action_desc, scope, department, due_date,
        eval_metric, eval_scope, eval_period, acceptance_criteria, status, status_updated_date, actual_done_date,
        execution_evidence, remark, evaluated_at, eval_result, effectiveness, judgment_basis, assignee_id
    ) VALUES
        ('시정조치', 1, rca,
         '개방 대기 중 혼합분말이 흡습하면 타정 시 모서리 치핑이 늘어 수율이 하한에 미달한다.',
         '혼합분말을 밀폐 상태로 대기·이송하고 투입 직전에만 개방한다.',
         '제품 17의 혼합분말 대기·이송부터 타정 투입까지', '타정 공정팀', '2020-09-04',
         '배치 717과 718의 최대 배출력, 치핑 폐기량, 타정 수율 비교', '조치 적용 후 첫 배치 718',
         '조치 적용 후 첫 생산 배치', '타정 수율 95.0% 이상', '완료', '2020-08-31', '2020-08-27',
         E'배치 718 타정 기록\n배치 718 분말 대기 기록 (개방 노출 3분)',
         '초기 조치로 배치 718에 먼저 적용하고 CAPA 계획에 반영했다.', '2020-09-07 14:00',
         '개방 노출은 최대 64분에서 3분, 최대 배출력은 295.7 N에서 155 N, 치핑 폐기는 4,783정에서 700정으로 줄었다. 타정 수율은 94.217%에서 98.300%로 4.083%p 회복됐다.',
         '유효', '배치 718의 타정 수율이 하한 95.0%를 충족했다. 후속 배치 한 건에 근거한 평가다.', inc.engineer_id),
        ('예방조치', 1, rca,
         '개방 노출시간과 투입 직전 수분을 기록하지 않으면 같은 흡습을 미리 찾지 못한다.',
         '제조기록에 개방 노출시간과 타정 투입 직전 분말 수분을 기록하는 항목을 두고, 이후 배치의 치핑 폐기량과 타정 수율을 추적한다.',
         '제품 17 제조기록', '타정 공정팀', '2020-09-11',
         '개방 노출시간·투입 직전 수분 기록 항목 반영 여부', '제품 17 제조기록 양식', '이후 제품 17 생산 시 배치별 확인',
         '두 항목이 제조기록에 반영됨', '완료', '2020-09-04', '2020-09-04',
         '제품 17 제조기록 개정 (시연)', NULL, '2020-09-07 14:00',
         '제조기록에 두 항목을 반영한 것을 확인했다.', '유효',
         '예방조치 이행을 확인했다. 장기 재발 여부는 이후 배치의 치핑 폐기량과 수율로 추적한다.', inc.engineer_id);
    INSERT INTO capa_eval_batch (action_type, cause_no, rca_id, step_no, order_id)
    VALUES ('시정조치', 1, rca, 1, followup_order);

    -- 4. 유효성 평가
    INSERT INTO capa_effectiveness_review (capa_id, evidence_summary, review_opinion, overall_judgment, reviewer_id, approved_at, updated_at)
    VALUES (capa,
        '배치 717과 718을 같은 온도(22 °C), 상대습도(58%), 전체 대기시간(25분)에서 비교했다. 최대 배출력 295.7 N → 155 N, 치핑 폐기 4,783정 → 700정, 타정 수율 94.217% → 98.300%.',
        '배치 718에서 수율 하한 충족과 치핑 감소를 확인했다. 후속 배치 한 건의 결과이므로 이후 배치를 계속 추적한다.',
        '효과적', inc.qa_id, '2020-09-07 14:00', '2020-09-07 14:00');

    -- 5. 완료보고서
    INSERT INTO completion_report (completion_no, written_at, final_disposition, qa_review_comment, qa_approved_at, incident_id, writer_id, qa_approver_id)
    VALUES ('CR-SIM-17-717', '2020-09-08 10:00', '출하 승인',
        '개방 대기 중 혼합분말의 흡습을 근본원인으로 확인했다. 시정·예방조치 이행과 배치 718의 수율 회복을 확인했으며, 치핑을 선별한 양품의 출하와 사건 종결을 승인한다.',
        '2020-09-08 11:00', inc.incident_id, inc.qa_id, inc.qa_id);
END
$closed$;
