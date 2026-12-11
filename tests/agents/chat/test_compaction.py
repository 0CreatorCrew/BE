"""대화 압축(compact) — 긴 대화는 최근 턴만 남기고 요약으로 접는다.

- 요약에는 기존 요약 + 접을 대화가 들어가고, 접은 메시지는 세션에서 지워진다.
- 관심 배치·focus는 구조화 필드라 압축과 무관하게 남고, 후속 질문이 그대로 이어진다.
- 요약이 실패해도 답(result)은 나가고 대화는 그대로 남는다 (다음 턴에 다시 시도).
- 턴 출력(result)은 세션에 남지 않는다.
"""

from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.chat.graph import build_chat_graph
from app.agents.chat.nodes import messages_to_fold, turn_input
from app.core.llm_models import ModelTask
from app.schemas.chat_agent import ChatPlan
from tests.agents.chat.conftest import ChatConversation, as_data, make_chat_context
from tests.agents.chat.fake_model import ScriptedChatModel, call, one_call
from tests.agents.routing import RoutingProbe

pytestmark = pytest.mark.anyio

LONG_ANSWER = "851번 배치 타정 수율은 96.5%입니다. " * 20  # ~500자 ≈ 250토큰
# 한 턴(질문 + 긴 답) ≈ 260토큰 → 두 턴째부터 한도(300)를 넘는다
SMALL_MEMORY = {"chat_memory_max_tokens": 300, "chat_memory_keep_turns": 1}


def _compare_call(t: dict) -> object:
    others = [b for b in t["batch_nos"] if b != t["base_batch_no"]]
    return call(
        "compare_batches",
        {"base_batch_no": t["base_batch_no"], "batch_nos": others, "variables": t["metrics"]},
    )


def _compare_model(**kwargs) -> ScriptedChatModel:
    return ScriptedChatModel(
        ChatPlan(
            intent="compare", batch_nos=["850", "851"], base_batch_no="850", metrics=["yield_pct"]
        ),
        one_call(_compare_call),
        answer=lambda _p: LONG_ANSWER,
        **kwargs,
    )


def _follow_model(**kwargs) -> ScriptedChatModel:
    return ScriptedChatModel(
        ChatPlan(intent="lookup", metrics=["main_comp_force_mean"]),
        one_call(_compare_call),
        answer=lambda _p: LONG_ANSWER,
        **kwargs,
    )


def test_messages_to_fold_keeps_recent_turns() -> None:
    turns = [m for i in range(4) for m in (HumanMessage(f"q{i}"), AIMessage("a" * 400))]

    assert messages_to_fold(turns, max_tokens=10_000, keep_turns=1) == []
    assert messages_to_fold(turns, max_tokens=100, keep_turns=1) == turns[:6]
    assert messages_to_fold(turns, max_tokens=100, keep_turns=4) == []  # 남길 턴뿐


async def test_long_conversation_is_folded_into_summary() -> None:
    ctx = make_chat_context()
    chat = ChatConversation(**SMALL_MEMORY)
    await chat.ask(_compare_model(), "850번과 851번 타정 수율 비교해 줘", ctx)
    assert "summary" not in await chat.state()  # 한 턴은 한도 안

    second_model = _follow_model(summary=lambda _p: "850 대비 851 수율 비교함 (요약1)")
    second = await chat.ask(second_model, "그럼 평균 타정 압력은?", ctx)

    [summary_prompt] = second_model.summary_prompts
    assert "850번과 851번 타정 수율 비교해 줘" in summary_prompt  # 접힌 첫 턴
    assert "그럼 평균 타정 압력은?" not in summary_prompt  # 남긴 최근 턴은 요약하지 않음
    state = await chat.state()
    assert state["summary"] == "850 대비 851 수율 비교함 (요약1)"
    assert [m.content for m in state["messages"]] == ["그럼 평균 타정 압력은?", LONG_ANSWER]
    assert state["result"] is None  # 턴 출력은 세션에 남기지 않는다
    assert second.result is not None  # 답은 압축 전에 나왔다
    assert second.result.session.summarized is False  # 이번 턴 전까지는 요약이 없었다

    # 압축 뒤 후속 질문: 관심 배치·focus(850 기준 851)가 그대로, 요약은 프롬프트로 전달
    third_model = _follow_model(summary=lambda _p: "요약2")
    third = await chat.ask(third_model, "그럼 평균 타정 압력은 다시?", ctx)

    [row] = third.result.comparisons
    assert (row.base_batch, row.batch, row.variable) == ("850", "851", "main_comp_force_mean")
    assert "요약1" in third_model.understand_prompts[0]
    assert "기존 요약: 850 대비 851 수율 비교함 (요약1)" in third_model.summary_prompts[0]
    assert third.result.session.summarized is True
    assert [b.batch_no for b in third.result.session.interest_batches] == ["850", "851"]
    assert (await chat.state())["summary"] == "요약2"


async def test_short_conversation_is_not_summarized() -> None:
    chat = ChatConversation()  # 기본 한도 3000토큰
    model = _compare_model()

    await chat.ask(model, "850번과 851번 타정 수율 비교해 줘", make_chat_context())

    assert model.summary_prompts == []
    assert len((await chat.state())["messages"]) == 2


async def test_summary_failure_keeps_answer_and_conversation() -> None:
    ctx = make_chat_context()
    chat = ChatConversation(**SMALL_MEMORY)
    await chat.ask(_compare_model(), "850번과 851번 타정 수율 비교해 줘", ctx)

    def fail(_prompt: str) -> str:
        raise RuntimeError("summary model down")

    run = await chat.ask(_follow_model(summary=fail), "그럼 평균 타정 압력은?", ctx)

    assert run.result is not None and run.result.comparisons  # 답은 나갔다
    state = await chat.state()
    assert "summary" not in state
    assert len(state["messages"]) == 4  # 접지 못한 대화는 그대로 — 다음 턴에 다시 시도

    retry = _follow_model(summary=lambda _p: "요약")
    await chat.ask(retry, "그럼 평균 타정 압력은 다시?", ctx)
    assert len(retry.summary_prompts) == 1
    assert len((await chat.state())["messages"]) == 2


async def test_each_llm_call_uses_its_task_model() -> None:
    """understand·agent·respond·compact가 자기 작업의 모델을 요청하고 `task:` tag를 붙인다."""
    ctx = make_chat_context()
    probe = RoutingProbe(_compare_model())
    graph = build_chat_graph(probe.factory)
    graph.checkpointer = InMemorySaver()
    config = probe.config(thread_id=str(uuid4()), **SMALL_MEMORY)

    await graph.ainvoke(turn_input("850번과 851번 타정 수율 비교해 줘", as_data(ctx)), config)
    probe.model = _follow_model(summary=lambda _p: "요약")
    await graph.ainvoke(turn_input("그럼 평균 타정 압력은?", as_data(ctx)), config)

    expected = {
        ModelTask.CHAT_UNDERSTAND,
        ModelTask.CHAT_AGENT,
        ModelTask.CHAT_RESPOND,
        ModelTask.CHAT_COMPACT,
    }
    assert probe.requested == expected
    assert probe.tagged == {str(t) for t in expected}
