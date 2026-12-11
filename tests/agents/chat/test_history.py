"""사건 질문 — 지난 사건(history, '저번에 수율이 떨어졌을 때 원인이 뭐였어?')과
이번 사건의 진행(report, 'RCA 결과는?').

- 배치 없이 사건 툴로 답하고, 되묻지 않는다.
- '저번'은 종결된 사건만. 진행 중인 사건(851)은 RCA가 승인됐어도 답에 쓰지 않는다.
- 보던 배치(focus)의 사건은 '저번'에서 빠지고, 세션의 focus·관심 배치는 그대로다.
- understand가 cause로 읽어도 '저번에·지난번' 표현이면 history로 바로잡는다.
"""

import json

import pytest

from app.agents.chat.targets import apply_history_hint, resolve_targets
from app.schemas.chat import ChatFocus, ChatSessionMemory, InterestBatch
from app.schemas.chat_agent import ChatPlan
from tests.agents.chat.conftest import ChatConversation, as_data, make_chat_context, run_chat
from tests.agents.chat.fake_model import ScriptedChatModel, call, one_call, tool_results

pytestmark = pytest.mark.anyio

ON_851 = ChatSessionMemory(
    turn=1,
    focus=ChatFocus(batch_nos=["851"], process_name="타정", metrics=["yield_pct"], intent="lookup"),
    interest=[InterestBatch(batch_no="851", product_code="13", process_name="타정", last_turn=1)],
)


def _case(batch: str, *, occurred: str, closed: bool, approved: bool) -> dict:
    return {
        "incident_no": f"INC-{batch}",
        "batch_no": batch,
        "product_code": "13",
        "occurred_at": occurred,
        "yield_pct": 94.2,
        "yield_lower_limit": 95.0,
        "status": "완료" if closed else "RCA 보고서 작성 중",
        "display_status": "완료" if closed else "RCA 보고서 검토 중",
        "closed": closed,
        "rca_approved": approved,
        "root_causes": [{"cause": "R1", "category_6m": "방법", "cause_desc": "개방 대기 흡습"}]
        if approved
        else [],
        "capa_actions": [],
    }


CASES = [
    _case("851", occurred="2026-12-10", closed=False, approved=False),
    _case("717", occurred="2026-08-26", closed=True, approved=True),
]


# ── 대상 결정 (결정적) ──────────────────────────────────────────────────────────


def test_history_needs_no_batch_and_excludes_focus() -> None:
    resolution = resolve_targets(ChatPlan(intent="history"), ON_851, as_data(make_chat_context()))

    assert resolution.route == "agent"
    assert not resolution.needs_clarification
    assert resolution.active is None  # 배치 툴 없이 사건 툴로
    assert resolution.case_exclude == ["851"]
    assert resolution.past_only is True


def test_history_never_asks_back() -> None:
    """'저번에…'는 종결된 최근 사건이라 LLM이 되물으려 해도 그대로 답한다."""
    plan = ChatPlan(intent="history", clarification="어느 배치를 말씀하시나요?")

    resolution = resolve_targets(plan, ChatSessionMemory(), as_data(None))

    assert (resolution.route, resolution.needs_clarification) == ("agent", False)


def test_named_past_batch_is_not_excluded() -> None:
    plan = ChatPlan(intent="history", batch_nos=["717"])

    resolution = resolve_targets(plan, ON_851, as_data(None))

    assert resolution.targets.batch_nos == ["717"]
    assert resolution.case_exclude == []
    assert resolution.past_only is False
    assert resolution.issues == []  # 717은 분석 데이터에 없어도 '없는 배치'가 아니다


@pytest.mark.parametrize(
    "question",
    [
        "저번에 수율이 떨어졌을 때 원인이 뭐였어?",
        "지난번 일탈 원인은?",
        "전에도 이런 적 있었어? 원인은?",
    ],
)
def test_past_words_turn_cause_into_history(question: str) -> None:
    assert apply_history_hint(ChatPlan(intent="cause"), question).intent == "history"


def test_cause_about_a_batch_stays_cause() -> None:
    plan = ChatPlan(intent="cause", batch_nos=["851"])
    assert apply_history_hint(plan, "851은 저번 배치보다 왜 낮아?").intent == "cause"
    assert apply_history_hint(ChatPlan(intent="cause"), "왜 수율이 낮아?").intent == "cause"


def test_batch_not_in_question_is_dropped() -> None:
    """LLM이 대화에서 옮겨 온 851은 버리고, 질문에 쓴 배치는 남긴다."""
    plan = ChatPlan(intent="history", batch_nos=["851"])
    assert apply_history_hint(plan, "저번에 수율이 떨어졌을 때 원인이 뭐였어?").batch_nos == []
    assert apply_history_hint(plan, "851 저번 일탈 원인은?").batch_nos == ["851"]


@pytest.mark.parametrize(
    ("question", "factors", "intent"),
    [
        ("전에도 수율 떨어진 적 있어? 그때 원인은?", ["yield_pct"], "history"),
        ("전에도 수율 떨어진 적 있어? 그때 원인은?", [], "history"),
        ("이 원인으로 전에도 떨어진 적 있어?", [], "similar"),
        ("전에도 분말 수분 때문에 떨어진 적 있어?", ["분말 수분"], "similar"),
        ("이전에 비슷한 배치가 있었나?", [], "similar"),
        ("851 같은 일이 이전에 있었나?", [], "similar"),
    ],
)
def test_past_yield_drop_is_history_not_similar(
    question: str, factors: list[str], intent: str
) -> None:
    batches = ["851"] if "851" in question else []
    plan = ChatPlan(intent="similar", factors=factors, batch_nos=batches)
    assert apply_history_hint(plan, question).intent == intent


# ── 그래프 ─────────────────────────────────────────────────────────────────────


def _past_cases_call(_t: dict) -> object:
    return call("get_past_cases", {})


OPEN_851 = _case("851", occurred="2026-12-10", closed=False, approved=True)  # CAPA 진행 중


@pytest.mark.parametrize("session", [ON_851, None])
@pytest.mark.parametrize("args", [{}, {"batch_nos": ["851"]}, {"product_code": "13"}])
async def test_last_deviation_question_answers_with_past_case(
    session: ChatSessionMemory | None, args: dict
) -> None:
    """'저번에…'를 cause로 읽어도 되묻지 않고 종결된 717만 받는다. 851은 RCA가 승인됐고 LLM이
    그 배치·제품을 넘겨도 나오지 않는다. focus는 그대로."""
    seen: list[dict] = []

    def turn(messages):
        if results := tool_results(messages):
            seen.append(json.loads(results[0].content))
            return one_call(_past_cases_call)(messages)
        return call("get_past_cases", args)

    model = ScriptedChatModel(ChatPlan(intent="cause"), turn)

    run = await run_chat(
        model,
        make_chat_context(("851",)),
        "저번에 수율이 떨어졌을 때 원인이 뭐였어?",
        session=session,
        past_cases=[OPEN_851, {**CASES[1], "product_code": "17"}],
    )

    assert run.result.intent == "history"
    assert run.result.needs_clarification is False
    # 진행 중인 사건을 돌려주는 툴은 주지 않는다
    assert set(model.bound_tools) == {"get_past_cases", "search_regulation", "search_sop"}
    [body] = seen
    assert [c["batch_no"] for c in body["cases"]] == ["717"]
    assert body["in_progress"] == []
    assert run.result.tools_used == ["get_past_cases"]
    # 지난 사건 질문은 대상을 바꾸지 않는다
    assert (run.result.session.focus and run.result.session.focus.batch_nos) == (
        ["851"] if session else None
    )


async def test_named_past_case_keeps_focus_for_follow_up() -> None:
    """'717 때 원인은?' 뒤에도 '그럼 수율은?'은 보던 851을 가리킨다."""
    chat = ChatConversation()
    ctx = make_chat_context(("851",))
    await chat.ask(
        ScriptedChatModel(
            ChatPlan(intent="lookup", batch_nos=["851"]),
            one_call(lambda t: call("get_batch_values", {"batch_nos": t["batch_nos"]})),
        ),
        "851 수율은?",
        ctx,
    )
    history = await chat.ask(
        ScriptedChatModel(
            ChatPlan(intent="history", batch_nos=["717"]),
            one_call(lambda _t: call("get_past_cases", {"batch_nos": ["717"]})),
        ),
        "717 때 원인은?",
        ctx,
        CASES,
    )
    follow = await chat.ask(
        ScriptedChatModel(
            ChatPlan(intent="lookup", metrics=["yield_pct"]),
            one_call(lambda t: call("get_batch_values", {"batch_nos": t["batch_nos"]})),
        ),
        "그럼 수율은?",
        ctx,
    )

    assert history.result.session.focus.batch_nos == ["851"]
    assert [b.batch_no for b in history.result.session.interest_batches] == ["851"]
    assert follow.result.session.focus.batch_nos == ["851"]


async def test_no_past_case_is_reported() -> None:
    model = ScriptedChatModel(ChatPlan(intent="history"), one_call(_past_cases_call))

    run = await run_chat(model, None, "저번 일탈 원인은?", past_cases=CASES[:1])

    assert [i.kind for i in run.result.issues] == ["no_cases"]


# ── 이번 사건 진행 (intent report) ──────────────────────────────────────────────


def test_report_follows_focus_without_batch_issues() -> None:
    resolution = resolve_targets(ChatPlan(intent="report"), ON_851, as_data(make_chat_context()))

    assert resolution.route == "agent"
    assert resolution.targets.batch_nos == ["851"]
    assert resolution.targets.carried_over is True
    assert resolution.active is not None  # 배치 값 툴도 함께 쓸 수 있다
    assert resolution.issues == []


def test_report_without_any_batch_still_answers() -> None:
    """'지금 진행 중인 사건 있어?' — 볼 배치가 없어도 되묻지 않는다 (진행 중인 사건 목록)."""
    resolution = resolve_targets(ChatPlan(intent="report"), ChatSessionMemory(), as_data(None))

    assert (resolution.route, resolution.targets.batch_nos) == ("agent", [])


async def test_rca_result_question_reads_draft_case() -> None:
    """851의 RCA가 승인 전이면 툴 결과가 초안이라고 알려 준다 (답이 확정처럼 말하지 않게)."""
    seen: list[dict] = []
    draft = {
        **CASES[0],
        "rca_result": "초안(승인 전)",
        "root_causes": [{"cause": "R1", "category_6m": "방법", "cause_desc": "개방 대기 흡습"}],
    }

    def turn(messages):
        if results := tool_results(messages):
            seen.append(json.loads(results[0].content))
            return one_call(_past_cases_call)(messages)
        return call("get_incident_status", {"batch_nos": ["851"]})

    model = ScriptedChatModel(ChatPlan(intent="report"), turn)

    run = await run_chat(
        model,
        make_chat_context(("851",)),
        "RCA에서 원인이 뭐로 나왔어?",
        session=ON_851,
        past_cases=[draft, CASES[1]],
    )

    [body] = seen
    [case] = body["cases"]
    assert (case["batch_no"], case["rca_result"]) == ("851", "초안(승인 전)")
    assert run.result.intent == "report"
    assert run.result.session.focus.batch_nos == ["851"]
