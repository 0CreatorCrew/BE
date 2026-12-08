"""CAPA 초안·평가 계획 검증 (결정적 부분). LLM·DB·벡터 저장소 없이 돈다."""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.capa.verify import (
    PROPOSAL_NOTE,
    DraftRejected,
    Sources,
    collect_sources,
    flag_unsupported_numbers,
    tool_data_texts,
    unsupported_numbers,
    verify_action,
    verify_evaluation,
    verify_plan,
)
from app.agents.capa.verify import _values as verify_values
from app.schemas.capa_agent import ActionDraft, CapaCause, CapaTask, EvalDraft, EvalFacts, PlanDraft

CAUSE = CapaCause(
    cause_no=1,
    category_6m="방법",
    cause_desc="투입 준비 중 용기를 개방한 채 59분 대기해 혼합분말이 흡습했다.",
    adoption_evidence="투입 직전 수분 4.03%, 최대 배출력 288 N, 치핑 4,998정.",
)


def _hit(chunk_id: str, *, warning: str | None = None, excerpt: str = "원문") -> dict:
    return {
        "document": "의약품 제조 및 품질관리에 관한 규정",
        "heading": "제10조",
        "location": "PDF 111쪽",
        "clause_path": ["제2장"],
        "excerpt": excerpt,
        "score": 0.8,
        "chunk_id": chunk_id,
        "warning": warning,
        "evidence": {"kind": "document", "label": "x", "ref": chunk_id, "location": "PDF 111쪽"},
    }


def _search(call_id: str, *hits: dict, status: str = "ok") -> list:
    body = {"source": "kgmp", "status": status, "results": list(hits)}
    return [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "search_regulation",
                    "args": {"query": "분말 대기"},
                    "id": call_id,
                    "type": "tool_call",
                }
            ],
        ),
        ToolMessage(content=json.dumps(body, ensure_ascii=False), tool_call_id=call_id),
    ]


def _sources(*hits: dict) -> Sources:
    return collect_sources([HumanMessage("시작"), *_search("c1", *hits)])


def _task(stage="초안", action_type="시정조치", **kw) -> CapaTask:
    return CapaTask(cause_no=1, action_type=action_type, stage=stage, **kw)


def _action(**kw) -> ActionDraft:
    base = {
        "cause_no": 1,
        "action_type": "시정조치",
        "rationale": "비교시험에서 밀폐 조건의 치핑이 적었다",
        "risk_desc": "혼합분말 흡습",
        "action_desc": "밀폐 상태로 대기·이송한다",
        "scope": "제품 13",
    }
    return ActionDraft(**base | kw)


def _plan(**kw) -> PlanDraft:
    base = {
        "cause_no": 1,
        "action_type": "시정조치",
        "rationale": "후속 배치로 확인",
        "eval_metric": "후속 배치의 치핑 폐기량",
        "eval_scope": "후속 배치 기록",
        "eval_period": "후속 배치",
        "acceptance_criteria": "치핑이 줄었는지 확인",
        "criteria_basis": "공정 변수",
    }
    return PlanDraft(**base | kw)


# ── 검색 결과 모으기 ──────────────────────────────────────────────────────────


def test_collect_sources_keeps_chunks_from_successful_searches() -> None:
    sources = _sources(_hit("k-1"), _hit("k-2"))
    assert set(sources.cited) == {"k-1", "k-2"}
    assert not sources.search_failed


def test_collect_sources_excludes_warning_chunks_with_reason() -> None:
    sources = _sources(_hit("k-1"), _hit("k-2", warning="개정 전 조문"))
    assert set(sources.cited) == {"k-1"}
    assert "개정 전 조문" in sources.excluded["k-2"]


def test_failed_search_is_not_a_source_but_is_remembered() -> None:
    messages = [
        AIMessage(
            content="",
            tool_calls=[{"name": "search_regulation", "args": {}, "id": "e1", "type": "tool_call"}],
        ),
        ToolMessage(
            content="[search_unavailable] 규정 검색을 할 수 없습니다",
            tool_call_id="e1",
            status="error",
        ),
    ]
    sources = collect_sources(messages)
    assert sources.cited == {} and sources.search_failed


def test_no_results_is_not_a_failure_and_has_no_sources() -> None:
    sources = collect_sources(_search("c1", status="no_results"))
    assert sources.cited == {} and not sources.search_failed


def test_other_tools_and_unparsable_content_are_ignored() -> None:
    messages = [
        AIMessage(
            content="",
            tool_calls=[{"name": "get_focus_batch", "args": {}, "id": "t1", "type": "tool_call"}],
        ),
        ToolMessage(content=json.dumps({"results": [_hit("fake")]}), tool_call_id="t1"),
        *_search("c2"),
        AIMessage(
            content="",
            tool_calls=[{"name": "search_regulation", "args": {}, "id": "t3", "type": "tool_call"}],
        ),
        ToolMessage(content="not json", tool_call_id="t3"),
    ]
    sources = collect_sources(messages)
    assert sources.cited == {} and sources.excluded == {}


# ── 문서 인용 ────────────────────────────────────────────────────────────────


def test_verified_citation_gets_label_and_location_from_search_result() -> None:
    content = verify_action(
        _action(chunk_ids=["k-1", "k-1"]), _task(), CAUSE, _sources(_hit("k-1"))
    )
    assert [(e.kind, e.ref, e.location) for e in content.evidence] == [
        ("document", "k-1", "PDF 111쪽")
    ]
    assert content.evidence[0].label == "의약품 제조 및 품질관리에 관한 규정"


def test_unknown_chunk_id_is_rejected_with_feedback() -> None:
    with pytest.raises(DraftRejected) as caught:
        verify_action(_action(chunk_ids=["made-up"]), _task(), CAUSE, _sources(_hit("k-1")))
    feedback = caught.value.feedback
    assert feedback["잘못 쓴 값"] == ["made-up"] and feedback["허용 값"] == ["k-1"]
    assert feedback["필드"] == "chunk_ids" and feedback["원인 번호"] == 1


def test_citing_without_any_search_is_rejected() -> None:
    with pytest.raises(DraftRejected):
        verify_action(_action(chunk_ids=["k-1"]), _task(), CAUSE, Sources())


def test_warning_chunk_cannot_be_cited_and_reason_is_reported() -> None:
    sources = _sources(_hit("k-2", warning="개정 전 조문"))
    with pytest.raises(DraftRejected, match="개정 전 조문"):
        verify_action(_action(chunk_ids=["k-2"]), _task(), CAUSE, sources)


def test_no_citation_is_allowed_and_leaves_evidence_empty() -> None:
    assert verify_action(_action(), _task(), CAUSE, Sources()).evidence == []


def test_reference_cases_are_preventive_only() -> None:
    sources = _sources(_hit("k-1"))
    with pytest.raises(DraftRejected, match="예방조치"):
        verify_action(_action(reference_chunk_ids=["k-1"]), _task(), CAUSE, sources)
    content = verify_action(
        _action(action_type="예방조치", chunk_ids=[], reference_chunk_ids=["k-1"]),
        _task(action_type="예방조치"),
        CAUSE,
        sources,
    )
    assert content.evidence[0].label.endswith("(참고 사례)")


def test_reference_already_cited_directly_is_not_duplicated() -> None:
    content = verify_action(
        _action(action_type="예방조치", chunk_ids=["k-1"], reference_chunk_ids=["k-1"]),
        _task(action_type="예방조치"),
        CAUSE,
        _sources(_hit("k-1")),
    )
    assert [e.ref for e in content.evidence] == ["k-1"]


@pytest.mark.parametrize(
    ("override", "field_name"),
    [({"cause_no": 2}, "cause_no"), ({"action_type": "예방조치"}, "action_type")],
)
def test_answer_for_a_different_task_is_rejected(override: dict, field_name: str) -> None:
    with pytest.raises(DraftRejected) as caught:
        verify_action(_action(**override), _task(), CAUSE, Sources())
    assert caught.value.feedback["필드"] == field_name


def test_stage_mismatch_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="초안 단계용"):
        verify_action(_action(), _task(stage="평가 계획"), CAUSE, Sources())
    with pytest.raises(ValueError, match="평가 계획 단계용"):
        verify_plan(_plan(), _task(stage="초안"), CAUSE, Sources())


# ── 즉시조치 ────────────────────────────────────────────────────────────────


def test_containment_is_kept_for_corrective_and_dropped_for_preventive() -> None:
    ca = verify_action(_action(containment_proposal=" 보류 범위 확인 "), _task(), CAUSE, Sources())
    assert ca.containment_proposal == "보류 범위 확인"
    pa = verify_action(
        _action(action_type="예방조치", containment_proposal="보류"),
        _task(action_type="예방조치"),
        CAUSE,
        Sources(),
    )
    assert pa.containment_proposal is None
    assert verify_action(_action(), _task(), CAUSE, Sources()).containment_proposal is None


# ── 수치 ────────────────────────────────────────────────────────────────────


def test_numbers_not_in_the_input_are_flagged_as_proposals() -> None:
    # 노트북 실행에서 입력에 없이 나온 값
    content = verify_action(
        _action(action_type="시정조치", action_desc="개방 시간을 10분 이내로 제한한다"),
        _task(),
        CAUSE,
        Sources(),
    )
    assert content.action_desc.startswith("개방 시간을 10분 이내로 제한한다")
    assert PROPOSAL_NOTE.format(numbers="10분") in content.action_desc


def test_numbers_from_the_cause_are_not_flagged() -> None:
    desc = "개방 59분, 수분 4.03%, 배출력 288 N, 치핑 4998정을 기준으로 한다"
    assert verify_action(_action(action_desc=desc), _task(), CAUSE, Sources()).action_desc == desc


def test_thousands_separator_and_trailing_zero_do_not_cause_false_flags() -> None:
    allowed = {4998.0, 95.0}
    assert unsupported_numbers("치핑 4,998정, 하한 95.0%", allowed) == []


def test_numbers_in_cited_text_and_context_are_allowed() -> None:
    sources = _sources(_hit("k-1", excerpt="대기 시간은 30분을 넘지 않아야 한다"))
    content = verify_action(
        _action(action_desc="대기 30분 이내, 후속 3배치 확인", chunk_ids=["k-1"]),
        _task(),
        CAUSE,
        sources,
        context=["후속 3배치의 기록"],
    )
    assert "Agent 제안 수치" not in content.action_desc


def test_numbers_in_uncited_chunks_do_not_launder_values() -> None:
    sources = _sources(_hit("k-1", excerpt="대기 시간은 30분을 넘지 않아야 한다"))
    content = verify_action(_action(action_desc="대기 30분 이내"), _task(), CAUSE, sources)
    assert "30분" in content.action_desc and "Agent 제안 수치" in content.action_desc


def test_identifiers_without_units_are_not_numbers() -> None:
    assert unsupported_numbers("R1, 제품 13, 배치 850, CA-R1-01, 제10조", set()) == []


def test_units_are_recognized() -> None:
    text = "95%, 1.5%p, 10분, 2시간, 3배치, 25°C, 120 N, 5mm, 7일, 3회 이하"
    assert unsupported_numbers(text, set()) == [
        "95%",
        "1.5%p",
        "10분",
        "2시간",
        "3배치",
        "25°C",
        "120N",
        "5mm",
        "7일",
        "3회",
    ]


def test_flag_adds_note_once_and_leaves_clean_text_alone() -> None:
    assert flag_unsupported_numbers("치핑을 줄인다", set()) == "치핑을 줄인다"
    flagged = flag_unsupported_numbers("10분, 10분, 20분", set())
    assert flagged.count("Agent 제안 수치") == 1 and "10분, 20분" in flagged


# ── 평가 계획 ────────────────────────────────────────────────────────────────


def test_plan_acceptance_criteria_with_new_number_is_flagged() -> None:
    # 노트북 실행에서 입력에 없이 나온 합격기준 값
    content = verify_plan(
        _plan(acceptance_criteria="대상 품목 100%에서 치핑 폐기 없음"),
        _task(stage="평가 계획"),
        CAUSE,
        Sources(),
    )
    assert (
        "100%" in content.acceptance_criteria and "Agent 제안 수치" in content.acceptance_criteria
    )


def test_yield_basis_needs_a_yield_criterion() -> None:
    # 수율 기준이면 유효성 판정을 수율로 한다. 기준 문장에 수율이 없으면 다시 쓰게 한다
    with pytest.raises(DraftRejected) as caught:
        verify_plan(_plan(criteria_basis="수율"), _task(stage="평가 계획"), CAUSE, Sources())
    assert caught.value.feedback["필드"] == "criteria_basis"
    for text in ("조치 후 수율이 하한 이상", "조치 후 배치가 하한 이상"):
        content = verify_plan(
            _plan(criteria_basis="수율", acceptance_criteria=text),
            _task(stage="평가 계획"),
            CAUSE,
            Sources(),
        )
        assert content.criteria_basis == "수율"


def test_eval_result_needs_both_headers() -> None:
    facts = EvalFacts(
        focus_batch_no="851",
        focus_yield_pct=94.0,
        yield_lower_limit=95.0,
        batches=[],
        mean_yield_pct=None,
        change_pct=None,
        effectiveness="판단 보류",
        reason="조치 후 배치 없음",
    )
    task = _task(stage="유효성 평가", evaluation=facts)

    def draft(text: str) -> EvalDraft:
        return EvalDraft(
            cause_no=1,
            action_type="시정조치",
            rationale="r",
            eval_result=text,
            judgment_basis="b",
        )

    with pytest.raises(DraftRejected) as caught:
        verify_evaluation(draft("재발 확인: 배치 없음"), task, CAUSE, Sources())
    assert caught.value.feedback["잘못 쓴 값"] == ["합격기준:"]
    content = verify_evaluation(
        draft("재발 확인: 배치 없음\n합격기준: 기록 확인 필요"), task, CAUSE, Sources()
    )
    assert content.effectiveness == "판단 보류"
    # 마크다운 강조·띄어쓰기가 달라도 머리말로 인정한다
    verify_evaluation(
        draft("**재발 확인**: 배치 없음\n## 합격기준 : 기록 확인 필요"), task, CAUSE, Sources()
    )


def test_plan_may_reuse_numbers_of_the_approved_action() -> None:
    task = _task(stage="평가 계획", approved_action={"action_desc": "대기 시간을 20분으로 제한"})
    content = verify_plan(_plan(eval_metric="대기 20분 준수 여부"), task, CAUSE, Sources())
    assert "Agent 제안 수치" not in content.eval_metric


def test_flagged_numbers_of_the_approved_action_stay_flagged_in_the_plan() -> None:
    approved = flag_unsupported_numbers("개방 시간 10분 이내, 대기 20분", {20.0})
    task = _task(stage="평가 계획", approved_action={"action_desc": approved})
    content = verify_plan(_plan(eval_metric="개방 10분·대기 20분 준수"), task, CAUSE, Sources())
    assert "Agent 제안 수치: 10분" in content.eval_metric
    assert "20분" not in content.eval_metric.split("Agent 제안 수치")[1]


def test_plan_citations_follow_the_same_rules() -> None:
    task = _task(stage="평가 계획")
    with pytest.raises(DraftRejected):
        verify_plan(_plan(chunk_ids=["nope"]), task, CAUSE, _sources(_hit("k-1")))
    content = verify_plan(_plan(chunk_ids=["k-1"]), task, CAUSE, _sources(_hit("k-1")))
    assert [e.ref for e in content.evidence] == ["k-1"]


def test_numbers_inside_identifiers_do_not_justify_a_value() -> None:
    allowed = verify_values(["배치 R10, CA-R1-01, v2.0"])
    assert unsupported_numbers("10분, 2배치", allowed) == ["10분", "2배치"]
    assert unsupported_numbers("제품 13의 2배치", verify_values(["제품 13, 2배치"])) == []


def test_marker_stays_true_after_approval() -> None:
    flagged = flag_unsupported_numbers("개방 10분 이내", set())
    assert "승인" not in flagged and "확정" not in flagged and "Agent 제안 수치: 10분" in flagged


def test_chunk_that_later_comes_back_with_a_warning_is_not_citable() -> None:
    messages = [*_search("c1", _hit("k-1")), *_search("c2", _hit("k-1", warning="개정 전 조문"))]
    sources = collect_sources(messages)
    assert "k-1" not in sources.cited and "개정 전 조문" in sources.excluded["k-1"]


def test_numbers_from_investigation_tools_are_inputs() -> None:
    messages = [
        AIMessage(content="", tool_calls=[{"id": "c1", "name": "compare_to_usual", "args": {}}]),
        ToolMessage(content='{"value": 92.3, "usual": 95.1}', tool_call_id="c1", name="x"),
    ]
    context = tool_data_texts(messages)
    content = verify_action(
        _action(action_desc="수율 92.3%를 95.1%까지 회복"), _task(), CAUSE, Sources(), context
    )
    assert "Agent 제안 수치" not in content.action_desc


def test_search_and_failed_tool_results_are_not_investigation_data() -> None:
    messages = [
        AIMessage(
            content="",
            tool_calls=[
                {"id": "c1", "name": "search_regulation", "args": {}},
                {"id": "c2", "name": "compare_to_usual", "args": {}},
            ],
        ),
        ToolMessage(
            content='{"status": "ok", "results": [{"excerpt": "77분"}]}', tool_call_id="c1"
        ),
        ToolMessage(content="[invalid_input] 88분", tool_call_id="c2", status="error"),
    ]
    assert tool_data_texts(messages) == []


def test_sample_counts_and_ids_in_tool_results_are_not_inputs() -> None:
    body = {"n_used": 30, "n_rows": 40, "batches": ["B-77"], "batch_no": 55, "median": 92.3}
    messages = [
        AIMessage(content="", tool_calls=[{"id": "c1", "name": "aggregate_values", "args": {}}]),
        ToolMessage(content=json.dumps(body), tool_call_id="c1"),
    ]
    content = verify_action(
        _action(action_desc="30분 이내 조치, 중앙값 92.3%"),
        _task(),
        CAUSE,
        Sources(),
        tool_data_texts(messages),
    )
    assert "Agent 제안 수치: 30분" in content.action_desc
    assert "92.3%" not in content.action_desc.split("(※")[-1]
