"""resolve_targets — 질문 이해 + 이전 맥락 → 확정 대상·경로 (결정적)."""

import pytest

from app.agents.chat.prompts import variable_catalog
from app.agents.chat.targets import NEEDS_COMPARE_PROMPT
from app.agents.chat.targets import resolve_targets as _resolve
from app.schemas.chat import ChatFocus, ChatSessionMemory
from app.schemas.chat_agent import ChatPlan
from tests.agents.chat.conftest import as_data, make_chat_context, with_powder_moisture

COMPARED = ChatSessionMemory(
    focus=ChatFocus(
        batch_nos=["850", "851"],
        base_batch_no="850",
        process_name="타정",
        metrics=["yield_pct"],
        intent="compare",
    )
)


def resolve_targets(plan, session, ctx):
    return _resolve(plan, session or ChatSessionMemory(), as_data(ctx))


def test_compare_question_sets_base_and_targets() -> None:
    plan = ChatPlan(
        intent="compare", batch_nos=["850", "Batch 851"], base_batch_no="850", metrics=["공정 수율"]
    )

    resolution = resolve_targets(plan, None, make_chat_context())

    t = resolution.targets
    assert (t.intent, t.batch_nos, t.base_batch_no) == ("compare", ["850", "851"], "850")
    assert t.metrics == ["yield_pct"]  # 화면 이름도 변수 이름으로
    assert t.process_name == "타정"
    assert resolution.route == "agent" and resolution.issues == []


def test_follow_up_keeps_batches_and_direction() -> None:
    """'850번과 851번의 타정 수율 비교' → '그럼 평균 타정 압력은?'"""
    plan = ChatPlan(intent="lookup", metrics=["main_comp_force_mean"])

    resolution = resolve_targets(plan, COMPARED, make_chat_context())

    t = resolution.targets
    assert t.batch_nos == ["850", "851"]
    assert t.base_batch_no == "850"  # 비교 방향 유지
    assert t.intent == "compare"  # 대상 없이 지표만 바꾼 후속 질문은 비교를 이어간다
    assert t.metrics == ["main_comp_force_mean"]
    assert t.carried_over is True


def test_follow_up_without_metric_keeps_previous_metric() -> None:
    plan = ChatPlan(intent="compare", batch_nos=["849", "851"], base_batch_no="849")

    t = resolve_targets(plan, COMPARED, make_chat_context(("849", "851"))).targets

    assert t.metrics == ["yield_pct"]


def test_explicit_target_wins_over_context() -> None:
    plan = ChatPlan(intent="lookup", batch_nos=["849번"])

    t = resolve_targets(plan, COMPARED, make_chat_context(("849",))).targets

    assert t.batch_nos == ["849"]
    assert t.base_batch_no is None  # 이전 기준(850)은 새 대상에 없다
    assert t.intent == "lookup"
    assert t.carried_over is False


def test_explicit_base_order() -> None:
    plan = ChatPlan(intent="compare", batch_nos=["851", "850"], base_batch_no="850")

    t = resolve_targets(plan, None, make_chat_context()).targets

    assert (t.batch_nos, t.base_batch_no) == (["851", "850"], "850")


def test_missing_and_out_of_scope_batches_are_distinguished() -> None:
    ctx = make_chat_context(("850",), missing=["999"], excluded={"X01": "다른 제품 (17 제품 17)"})
    plan = ChatPlan(intent="lookup", batch_nos=["850", "999", "X01", "700"])

    resolution = resolve_targets(plan, None, ctx)

    assert resolution.targets.batch_nos == ["850"]
    kinds = [(i.kind, i.batches) for i in resolution.issues]
    assert kinds == [
        ("batch_not_found", ["999"]),
        ("batch_out_of_scope", ["X01"]),
        (
            "batch_unchecked",
            ["700"],
        ),  # 서비스가 DB 확인을 못 한 번호 — '범위 밖'으로 단정하지 않는다
    ]
    assert "다른 제품" in resolution.issues[1].message
    assert resolution.route == "agent"  # 남은 배치(850)로 답한다


def test_only_missing_batches_answer_directly() -> None:
    ctx = make_chat_context((), missing=["999"])

    resolution = resolve_targets(ChatPlan(intent="lookup", batch_nos=["999"]), None, ctx)

    assert resolution.route == "direct"
    assert resolution.needs_clarification is False
    assert resolution.direct_answer.startswith("999번 배치는 제조 기록에 없습니다.")


def test_compare_needs_two_batches() -> None:
    one = resolve_targets(ChatPlan(intent="compare", batch_nos=["851"]), None, make_chat_context())
    none = resolve_targets(ChatPlan(intent="compare"), None, make_chat_context(()))

    assert (one.route, one.needs_clarification) == ("direct", True)
    assert one.direct_answer == "851번 배치를 어느 배치와 비교할까요?"
    assert none.direct_answer == NEEDS_COMPARE_PROMPT


def test_compare_with_a_missing_batch_says_why() -> None:
    ctx = make_chat_context(("851",), missing=["999"])

    resolution = resolve_targets(ChatPlan(intent="compare", batch_nos=["999", "851"]), None, ctx)

    assert resolution.needs_clarification is False
    assert "999번 배치는 제조 기록에 없습니다" in resolution.direct_answer


def test_cause_with_unknown_factor_cannot_be_confirmed() -> None:
    """'851번 수율이 습도 때문에 낮았어?' — 습도 기록이 분석 데이터에 없다."""
    plan = ChatPlan(intent="cause", batch_nos=["851"], factors=["습도"])

    resolution = resolve_targets(plan, None, make_chat_context(("851",)))

    assert resolution.route == "direct"
    assert "확정할 수 없습니다" in resolution.direct_answer
    assert "습도" in resolution.direct_answer
    [issue] = resolution.issues
    assert (issue.kind, issue.variables, issue.batches) == (
        "insufficient_evidence",
        ["습도"],
        ["851"],
    )


def test_cause_with_known_factor_goes_to_tools() -> None:
    plan = ChatPlan(intent="cause", batch_nos=["851"], factors=["셋업 시간", "습도"])

    resolution = resolve_targets(plan, None, make_chat_context(("851",)))

    assert resolution.route == "agent"
    assert resolution.targets.factors == ["setup_duration_min"]
    assert resolution.targets.unknown_factors == ["습도"]


def test_unknown_metric_is_reported() -> None:
    plan = ChatPlan(intent="lookup", batch_nos=["851"], metrics=["온도"])

    resolution = resolve_targets(plan, None, make_chat_context(("851",)))

    assert [(i.kind, i.variables) for i in resolution.issues] == [("unknown_metric", ["온도"])]
    assert resolution.targets.metrics == []


def test_batch_info_is_not_an_unknown_metric() -> None:
    """제조지시 수량·하한은 분석 변수가 아니라 배치 기본 정보다 — '기록 없음'으로 알리지 않는다."""
    plan = ChatPlan(
        intent="lookup", batch_nos=["851"], metrics=["제조지시 수량", "batch_size", "수율 하한"]
    )

    resolution = resolve_targets(plan, None, make_chat_context(("851",)))

    assert resolution.issues == []
    assert resolution.route == "agent"
    assert resolution.targets.batch_nos == ["851"]


def test_llm_clarification_is_returned() -> None:
    plan = ChatPlan(intent="other", clarification="어느 공정을 말씀하시나요?")

    resolution = resolve_targets(plan, None, make_chat_context(()))

    assert (resolution.route, resolution.needs_clarification) == ("direct", True)
    assert resolution.direct_answer == "어느 공정을 말씀하시나요?"


@pytest.mark.parametrize("name", ["분말 수분", "투입 수분", "투입 시 분말 수분", "혼합분말수분"])
def test_powder_moisture_names_are_one_metric(name: str) -> None:
    """RCA 화면의 '투입 시 분말 수분'은 '용기 투입 시 수분'과 같은 값이다 (이슈 #75)."""
    ctx = with_powder_moisture(make_chat_context())
    plan = ChatPlan(intent="lookup", batch_nos=["851"], metrics=[name])

    resolution = resolve_targets(plan, None, ctx)

    assert resolution.targets.metrics == ["ipc_powder_container_moisture"]
    assert resolution.issues == []


def test_api_water_is_not_powder_moisture() -> None:
    ctx = with_powder_moisture(make_chat_context())
    plan = ChatPlan(intent="lookup", batch_nos=["851"], metrics=["주성분 수분", "작업실 수분"])

    resolution = resolve_targets(plan, None, ctx)

    assert resolution.targets.metrics == ["api_water"]
    assert [i.variables for i in resolution.issues] == [["작업실 수분"]]  # 짐작해 바꾸지 않는다


def test_alias_without_that_column_is_unknown() -> None:
    plan = ChatPlan(intent="lookup", batch_nos=["851"], metrics=["분말 수분"])

    resolution = resolve_targets(plan, None, make_chat_context())

    assert [i.kind for i in resolution.issues] == ["unknown_metric"]


def test_understand_prompt_lists_aliases() -> None:
    catalog = variable_catalog([with_powder_moisture(make_chat_context())])

    [row] = [v for v in catalog if v["name"] == "ipc_powder_container_moisture"]
    assert "분말 수분" in row["aliases"]
    assert all("aliases" not in v for v in catalog if v is not row)
