"""물어보기 세션 — 같은 thread_id로 여러 턴 (InMemorySaver) + 세션 규칙.

- R1: 배치와 무관한 지식 질문을 끼워도 focus·관심 배치가 남고, 배치 데이터가 없어도 답한다.
- R4: 여러 배치(관심 배치)를 누적하고, 다른 제품 배치와도 기록값으로 비교한다.
- 세션에는 대화·요약·세션 메모리만 남고 컨텍스트·툴 결과는 남지 않는다.
"""

import pytest

from app.agents.chat.targets import MAX_INTEREST_BATCHES, NEEDS_SCOPE_PROMPT, update_session
from app.schemas.chat import ChatSessionMemory
from app.schemas.chat_agent import ChatPlan, ChatTargets
from app.schemas.investigation import BatchContextSet, InvestigationContext
from tests.agents.chat.conftest import (
    ChatConversation,
    make_chat_context,
    run_chat,
    use_kgmp,
    value,
)
from tests.agents.chat.fake_model import (
    ScriptedChatModel,
    call,
    one_call,
    targets_from_task,
    tool_results,
)

pytestmark = pytest.mark.anyio


def _compare_call(t: dict) -> object:
    others = [b for b in t["batch_nos"] if b != t["base_batch_no"]]
    return call(
        "compare_batches",
        {"base_batch_no": t["base_batch_no"], "batch_nos": others, "variables": t["metrics"]},
    )


def _lookup_call(t: dict) -> object:
    return call("get_batch_values", {"batch_nos": t["batch_nos"], "variables": t["metrics"]})


def _other_product(focus: str = "X850") -> InvestigationContext:
    """제품 17의 표 (배치 번호 앞에 X). 값은 make_chat_context와 같다."""
    data = make_chat_context(()).model_dump()
    rename = {b: f"X{b}" for b in data["table"]["row_ids"]}
    data["table"]["row_ids"] = [rename[b] for b in data["table"]["row_ids"]]
    data["table"]["focus_row_ids"] = [focus]
    data["records"] = {rename.get(k, k): v for k, v in data["records"].items()}
    data["scope"]["product_code"] = "17"
    data["focus"]["batch_no"] = focus
    data["focus"]["product_code"] = "17"
    return InvestigationContext.model_validate(data)


# ── R1: 지식 질문을 끼워도 배치 맥락 유지 ────────────────────────────────────────


async def test_knowledge_question_in_the_middle_keeps_batch_focus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """850·851 비교 → 규정 질문 → '그럼 평균 타정 압력은?'이 다시 850 기준 851 비교로."""
    use_kgmp(monkeypatch, ["KGMP-p300-s1"])
    ctx = make_chat_context()
    chat = ChatConversation()
    await chat.ask(
        ScriptedChatModel(
            ChatPlan(
                intent="compare",
                batch_nos=["850", "851"],
                base_batch_no="850",
                metrics=["yield_pct"],
            ),
            one_call(_compare_call),
        ),
        "850번과 851번 타정 수율 비교해 줘",
        ctx,
    )
    knowledge_model = ScriptedChatModel(
        ChatPlan(intent="knowledge", batch_ref="none"),
        one_call(lambda _t: call("search_regulation", {"query": "수율 일탈 조사"})),
    )

    knowledge = await chat.ask(knowledge_model, "수율 일탈은 규정상 어떻게 조사해?", ctx)
    follow = await chat.ask(
        ScriptedChatModel(
            ChatPlan(intent="lookup", metrics=["main_comp_force_mean"]), one_call(_compare_call)
        ),
        "그럼 평균 타정 압력은?",
        ctx,
    )

    assert [s.chunk_id for s in knowledge.result.sources] == ["KGMP-p300-s1"]
    assert knowledge.result.comparisons == []
    # 지식 질문은 배치 없이 답하고, 세션의 focus는 그대로
    assert knowledge.result.session.focus.batch_nos == ["850", "851"]
    [row] = follow.result.comparisons
    assert (row.base_batch, row.batch, row.variable) == ("850", "851", "main_comp_force_mean")
    assert row.diff == 1.5
    state = await chat.state()
    assert state["session"]["recent_sources"][0]["chunk_id"] == "KGMP-p300-s1"


async def test_knowledge_question_without_any_batch_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """배치 데이터가 하나도 없어도(빈 DB, 배치 없는 질문) 규정 질문에 답한다."""
    use_kgmp(monkeypatch, ["KGMP-p310-s1"])
    model = ScriptedChatModel(
        ChatPlan(intent="knowledge", batch_ref="none"),
        one_call(lambda _t: call("search_regulation", {"query": "청소 밸리데이션"})),
    )

    run = await run_chat(model, None, "청소 밸리데이션 기준이 뭐야?")

    # 배치 툴은 붙이지 않는다 (문서 검색·사건만)
    assert model.bound_tools == [
        "get_past_cases",
        "get_incident_status",
        "find_similar_cases",
        "get_my_tasks",
        "search_regulation",
        "search_sop",
    ]
    assert [s.chunk_id for s in run.result.sources] == ["KGMP-p310-s1"]
    assert run.result.session.focus is None


async def test_data_question_without_scope_asks_for_a_batch() -> None:
    model = ScriptedChatModel(ChatPlan(intent="lookup", metrics=["yield_pct"]))

    run = await run_chat(model, None, "최근 10개 배치 평균 수율은?")

    assert run.result.needs_clarification is True
    assert run.result.answer == NEEDS_SCOPE_PROMPT
    assert model.agent_calls == 0


# ── R4: 여러 배치 ───────────────────────────────────────────────────────────────


async def test_interest_batches_accumulate_and_can_be_compared_together() -> None:
    """'851 수율?' → '849는?' → '지금까지 본 배치 모두 비교' — 851은 사라지지 않는다."""
    ctx = make_chat_context(("849", "851"))
    chat = ChatConversation()
    await chat.ask(
        ScriptedChatModel(
            ChatPlan(intent="lookup", batch_nos=["851"], metrics=["yield_pct"]),
            one_call(_lookup_call),
        ),
        "851번 수율은?",
        ctx,
    )
    second = await chat.ask(
        ScriptedChatModel(ChatPlan(intent="lookup", batch_nos=["849"]), one_call(_lookup_call)),
        "849는?",
        ctx,
    )
    all_model = ScriptedChatModel(
        ChatPlan(intent="compare", batch_ref="interest_all"), one_call(_compare_call)
    )

    third = await chat.ask(all_model, "지금까지 본 배치 모두 비교해 줘", ctx)

    assert [b.batch_no for b in second.result.session.interest_batches] == ["851", "849"]
    assert second.result.session.focus.batch_nos == ["849"]
    [row] = third.result.comparisons
    assert (row.base_batch, row.batch) == ("851", "849")
    assert row.diff == pytest.approx(
        value(ctx, "yield_pct", "849") - value(ctx, "yield_pct", "851"), abs=1e-3
    )
    assert third.result.session.focus.batch_nos == ["851", "849"]


async def test_batches_of_different_products_are_compared_by_recorded_values() -> None:
    ours, theirs = make_chat_context(("851",)), _other_product("X850")
    data = BatchContextSet(contexts=[ours, theirs])

    def cross(messages):
        if tool_results(messages):
            return ScriptedChatModel.done()
        t = targets_from_task(messages)
        assert t["cross_scope"] is True
        assert t["batch_scopes"] == {"851": "13 · 타정", "X850": "17 · 타정"}
        return call(
            "compare_across_products",
            {"base_batch_no": "851", "batch_nos": ["X850"], "variables": ["yield_pct"]},
        )

    model = ScriptedChatModel(
        ChatPlan(intent="compare", batch_nos=["851", "X850"], base_batch_no="851"), cross
    )

    run = await run_chat(model, data, "851과 X850 수율 비교")

    assert "compare_across_products" in model.bound_tools
    [row] = run.result.comparisons
    assert (row.base_batch, row.batch, row.same_scope) == ("851", "X850", False)
    assert (row.base_scope, row.scope) == ("13 · 타정", "17 · 타정")
    assert row.base_value == round(value(ours, "yield_pct", "851"), 3)
    assert row.value == round(value(theirs, "yield_pct", "X850"), 3)
    assert [b.product_code for b in run.result.session.interest_batches] == ["13", "17"]


# ── 세션에 남는 것 ──────────────────────────────────────────────────────────────


async def test_session_keeps_conversation_but_not_turn_data() -> None:
    chat = ChatConversation()
    await chat.ask(
        ScriptedChatModel(
            ChatPlan(intent="lookup", batch_nos=["851"]),
            one_call(_lookup_call),
            answer=lambda _p: "96.5%입니다",
        ),
        "851번 수율은?",
        make_chat_context(("851",)),
    )

    state = await chat.state()

    assert [(m.type, m.content) for m in state["messages"]] == [
        ("human", "851번 수율은?"),
        ("ai", "96.5%입니다"),
    ]
    assert state["work"] == []  # 툴 루프 메시지는 남지 않는다
    assert state["chat_contexts"] == [] and state["chat_context"] is None
    assert state["session"]["turn"] == 1


def test_interest_batches_are_capped_by_recency() -> None:
    session = ChatSessionMemory()
    ctx = make_chat_context(())
    data = BatchContextSet(contexts=[ctx])
    batches = ctx.table.row_ids[: MAX_INTEREST_BATCHES + 2]
    for batch in batches:
        session = update_session(
            session,
            targets=ChatTargets(intent="lookup", batch_nos=[batch]),
            needs_clarification=False,
            data=data,
            sources=[],
            comparisons=[],
        )

    kept = session.interest_batch_nos()
    assert len(kept) == MAX_INTEREST_BATCHES
    assert kept == batches[2:]  # 가장 오래 안 본 두 배치가 빠진다
    assert session.focus.batch_nos == [batches[-1]]


def test_chat_agent_gets_session_memory() -> None:
    from app.agents.registry import agent_registry

    [agent] = [a for agent_id, a in agent_registry.items() if agent_id == "chat"]
    assert agent.uses_memory is True and agent.chat is False
