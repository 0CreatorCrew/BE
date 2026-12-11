"""비슷한 사건 질문 (intent similar, 이슈 #75) — '비슷한 배치가 이전에 있었나?'

- understand가 다른 의도로 읽어도 '비슷한·유사한' + '배치·사건'이면 similar로 바로잡는다.
- 질문의 배치는 찾을 사건이 아니라 기준 배치다. 없으면 보던 배치, 그것도 없으면 지목한 원인 지표.
- 보던 배치는 바꾸지 않는다. 없었으면 기준 배치가 보던 배치가 된다.
"""

import json

import pytest

from app.agents.chat.prompts import INTENT_ANSWER_RULES
from app.agents.chat.targets import apply_history_hint, apply_similar_hint, resolve_targets
from app.schemas.chat import ChatFocus, ChatSessionMemory, InterestBatch
from app.schemas.chat_agent import ChatPlan
from app.schemas.investigation import BatchContextSet
from tests.agents.chat.conftest import (
    ChatConversation,
    as_data,
    make_chat_context,
    run_chat,
    with_powder_moisture,
)
from tests.agents.chat.fake_model import ScriptedChatModel, call, one_call, tool_results

pytestmark = pytest.mark.anyio

MOISTURE = "ipc_powder_container_moisture"
Q1 = "851 배치 분말 수분 상승했다고 보이는데 비슷한 배치 이전에 있었나?"
Q2 = "717 배치 유사한 분말 수분 상승 보였었나?"
Q3 = "851 배치 투입 수분 상승했다고 보이는데 비슷한 배치 이전에 있었나?"
Q4 = "수율 하한 미달인 경우에 투입 시 분말 수분 상승이 영향을 미친 비슷한 배치가 있나?"

ON_851 = ChatSessionMemory(
    turn=1,
    focus=ChatFocus(batch_nos=["851"], process_name="타정", metrics=["yield_pct"], intent="lookup"),
    interest=[InterestBatch(batch_no="851", product_code="13", process_name="타정", last_turn=1)],
)


def _case(batch: str, product: str, *, approved: bool, value: str, category_6m: str) -> dict:
    return {
        "incident_no": f"INC-{batch}",
        "batch_no": batch,
        "product_code": product,
        "occurred_at": "2026-08-26" if approved else "2026-12-10",
        "yield_pct": 94.2,
        "yield_lower_limit": 95.0,
        "display_status": "완료" if approved else "RCA 보고서 검토 중",
        "closed": approved,
        "rca_approved": approved,
        "rca_result": "확정" if approved else "초안(승인 전)",
        "root_causes": [
            {"cause": "R1", "category_6m": category_6m, "cause_desc": "개방 대기 흡습"}
        ],
        "factors": [
            {
                "causes": ["R1"],
                "variable": MOISTURE,
                "label": "용기 투입 시 수분",
                "current_value": value,
                "usual_value": "3.1%",
            }
        ],
        "capa_actions": [],
    }


CASES = [
    _case("851", "13", approved=False, value="3.382%", category_6m="자재"),
    _case("717", "17", approved=True, value="3.39%", category_6m="방법"),
]


def _context():
    return with_powder_moisture(make_chat_context(("851",)))


# ── 의도 바로잡기 (결정적) ──────────────────────────────────────────────────────


@pytest.mark.parametrize("question", [Q1, Q2, Q3, Q4, "유사 사례 있어?", "비슷한 적 있어?"])
@pytest.mark.parametrize("intent", ["lookup", "analysis", "cause", "history"])
def test_similar_words_fix_the_intent(question: str, intent: str) -> None:
    assert apply_similar_hint(ChatPlan(intent=intent), question).intent == "similar"


@pytest.mark.parametrize(
    ("intent", "question"),
    [
        ("history", "저번에 수율이 떨어졌을 때 원인이 뭐였어?"),
        ("analysis", "851 분말 수분은 평소 수준이야?"),
        ("lookup", "851 배치 수율은?"),
        ("lookup", "850이랑 수율이 비슷해?"),
        ("knowledge", "SOP에 유사 사례가 있어?"),
        ("report", "717 조치랑 비슷한 조치인지, 이번 사건 진행 상황 알려 줘"),
    ],
)
def test_other_questions_keep_their_intent(intent: str, question: str) -> None:
    plan = ChatPlan(intent=intent)
    assert apply_history_hint(apply_similar_hint(plan, question), question).intent == intent


def test_comparing_two_batches_stays_compare() -> None:
    plan = ChatPlan(intent="compare", batch_nos=["850", "851"], base_batch_no="850")
    assert apply_similar_hint(plan, "850이랑 851이 비슷한 배치야?").intent == "compare"


# ── 기준 배치 (결정적) ──────────────────────────────────────────────────────────


def test_batch_in_question_is_the_base() -> None:
    plan = ChatPlan(intent="similar", batch_nos=["851번"], factors=["분말 수분"])

    resolution = resolve_targets(plan, ChatSessionMemory(), as_data(_context()))

    assert resolution.route == "agent"
    assert resolution.case_exclude == ["851"]  # 사건 툴의 기준
    assert resolution.targets.batch_nos == ["851"]
    assert resolution.targets.factors == [MOISTURE]
    assert resolution.active is not None  # 배치 값 툴도 함께 쓴다
    assert resolution.issues == []


def test_focus_is_the_base_when_question_names_no_batch() -> None:
    resolution = resolve_targets(ChatPlan(intent="similar"), ON_851, as_data(_context()))

    assert resolution.case_exclude == ["851"]
    assert resolution.targets.carried_over is True


def test_past_batch_is_compared_with_focus() -> None:
    """851을 보다가 717을 물으면 717이 기준이고 851도 함께 넘긴다.
    717이 분석 범위 밖이어도 '다룰 수 없는 배치'로 알리지 않는다 (사건 기록은 있다)."""
    data = BatchContextSet(contexts=[_context()], excluded_batches={"717": "다른 제품"})
    plan = ChatPlan(intent="similar", batch_nos=["717"], factors=["분말 수분"])

    resolution = resolve_targets(plan, ON_851, data)

    assert resolution.case_exclude == ["717"]
    assert resolution.targets.batch_nos == ["717", "851"]
    assert resolution.issues == []


def test_metric_alone_does_not_ask_back() -> None:
    """대화의 첫 질문에 배치가 없어도 지목한 원인으로 찾는다."""
    plan = ChatPlan(
        intent="similar", factors=["투입 시 분말 수분"], clarification="어느 배치를 볼까요?"
    )

    resolution = resolve_targets(plan, ChatSessionMemory(), as_data(None))

    assert (resolution.route, resolution.needs_clarification) == ("agent", False)
    assert resolution.active is None
    assert resolution.case_exclude == []
    assert resolution.targets.factors == ["투입 시 분말 수분"]  # 사건 툴이 해석한다
    assert resolution.issues == []


def test_nothing_to_compare_falls_back_to_history() -> None:
    resolution = resolve_targets(ChatPlan(intent="similar"), ChatSessionMemory(), as_data(None))
    assert (resolution.route, resolution.targets.intent) == ("agent", "history")


def test_unknown_base_batch_is_reported() -> None:
    data = BatchContextSet(missing_batch_nos=["999"])
    resolution = resolve_targets(
        ChatPlan(intent="similar", batch_nos=["999"]), ChatSessionMemory(), data
    )
    assert [i.kind for i in resolution.issues] == ["batch_not_found"]


# ── 그래프 ─────────────────────────────────────────────────────────────────────


def _similar_call(targets: dict):
    return call("find_similar_cases", {"variables": targets["factors"] or None})


def _recording(seen: list[dict]):
    """툴을 한 번 부르고 결과를 모으는 대본."""
    turn = one_call(_similar_call)

    def recorded(messages):
        seen.extend(json.loads(m.content) for m in tool_results(messages))
        return turn(messages)

    return recorded


async def test_similar_question_finds_past_case_of_another_product() -> None:
    """LLM이 analysis로 읽어도 717을 찾고, 851을 기준으로 견준다."""
    seen: list[dict] = []
    plan = ChatPlan(intent="analysis", batch_nos=["851"], metrics=["분말 수분"])
    model = ScriptedChatModel(plan, _recording(seen))

    run = await run_chat(model, _context(), Q1, past_cases=CASES)

    assert run.result.intent == "similar"
    assert "get_batch_values" in model.bound_tools
    [body] = seen
    assert body["base_batch_no"] == "851"  # LLM이 생략해도 서버가 넣는다
    [case] = body["cases"]
    assert (case["batch_no"], case["same_product"]) == ("717", False)
    assert body["base_case"]["rca_result"] == "초안(승인 전)"
    assert run.result.issues == []
    assert run.result.session.focus.batch_nos == ["851"]  # 보던 배치가 없었으니 기준 배치


async def test_follow_up_about_past_batch_keeps_focus() -> None:
    """질문 1 → 질문 2: 717을 물어도 보던 배치는 851 그대로이고 851과 견준다."""
    seen: list[dict] = []
    chat = ChatConversation()
    first = ChatPlan(intent="similar", batch_nos=["851"], factors=["분말 수분"])
    await chat.ask(ScriptedChatModel(first, one_call(_similar_call)), Q1, _context(), CASES)

    second = ChatPlan(intent="lookup", batch_nos=["717"], factors=["분말 수분"])
    run = await chat.ask(ScriptedChatModel(second, _recording(seen)), Q2, _context(), CASES)

    [body] = seen
    assert body["base_case"]["batch_no"] == "717"
    assert [c["batch_no"] for c in body["draft_cases"]] == ["851"]
    assert run.result.session.focus.batch_nos == ["851"]
    assert [b.batch_no for b in run.result.session.interest_batches] == ["851"]


async def test_first_question_without_batch_uses_case_tools() -> None:
    seen: list[dict] = []
    plan = ChatPlan(intent="cause", factors=["투입 시 분말 수분"])
    model = ScriptedChatModel(plan, _recording(seen))

    run = await run_chat(model, None, Q4, past_cases=CASES)

    assert run.result.needs_clarification is False
    assert "find_similar_cases" in model.bound_tools
    assert [c["batch_no"] for c in seen[0]["cases"]] == ["717"]
    assert run.result.session.focus is None


async def test_no_similar_case_is_reported() -> None:
    plan = ChatPlan(intent="similar", batch_nos=["851"])
    model = ScriptedChatModel(plan, one_call(_similar_call))

    run = await run_chat(model, _context(), Q1, past_cases=CASES[:1])

    [issue] = run.result.issues
    assert (issue.kind, issue.tool) == ("no_cases", "find_similar_cases")
    assert issue.message == "원인이 비슷한 사건 기록이 없습니다."


async def test_answer_rules_are_only_for_similar_questions() -> None:
    similar = ScriptedChatModel(
        ChatPlan(intent="similar", batch_nos=["851"]), one_call(_similar_call)
    )
    await run_chat(similar, _context(), Q1, past_cases=CASES)
    lookup = ScriptedChatModel(ChatPlan(intent="lookup", batch_nos=["851"]))
    await run_chat(lookup, _context(), "851 수율은?", past_cases=CASES)

    rules = INTENT_ANSWER_RULES["similar"]
    assert rules in similar.respond_prompts[0]
    assert rules not in lookup.respond_prompts[0]
