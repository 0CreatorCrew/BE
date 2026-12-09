"""Chat 그래프 — 대본 모델 + 실제 툴·통계.

운영 조회 / 배치 비교 / 후속 질문 / 전문 지식 / 원인 질문,
그리고 없는 배치·측정값 누락·문헌 결과 없음·도구 실패를 구별하는지 확인한다.
"""

import json

import pytest

from app.agents.chat.targets import NEEDS_COMPARE_PROMPT
from app.agents.tools import lookup
from app.schemas.chat_agent import ChatPlan
from tests.agents.chat.conftest import (
    ChatConversation,
    make_chat_context,
    run_chat,
    use_kgmp,
    value,
)
from tests.agents.chat.fake_model import ScriptedChatModel, call, one_call

pytestmark = pytest.mark.anyio


def _compare_call(t: dict) -> object:
    others = [b for b in t["batch_nos"] if b != t["base_batch_no"]]
    return call(
        "compare_batches",
        {"base_batch_no": t["base_batch_no"], "batch_nos": others, "variables": t["metrics"]},
    )


# ── 운영 조회 ──────────────────────────────────────────────────────────────────


async def test_operations_lookup() -> None:
    ctx = make_chat_context(("851",))
    model = ScriptedChatModel(
        ChatPlan(intent="lookup", batch_nos=["851"], metrics=["yield_pct"]),
        one_call(
            lambda t: call(
                "get_batch_values", {"batch_nos": t["batch_nos"], "variables": t["metrics"]}
            )
        ),
        answer=lambda _p: "851번 타정 수율은 96.5% 입니다",
    )

    run = await run_chat(model, ctx, "851번 타정 수율 알려줘")

    result = run.result
    assert result.intent == "lookup"
    assert result.tools_used == ["get_batch_values"]
    assert result.issues == [] and result.sources == []
    # respond는 툴이 돌려준 값만 받는다 — 테스트 데이터 값과 같다
    digest = model.respond_prompts[0]
    assert json.dumps(round(value(ctx, "yield_pct", "851"), 3)) in digest
    # 진행 상태 → 답변 토큰
    assert [stage for stage, _ in run.statuses] == [1, 2, 3]
    assert run.statuses[1][1] == "배치 값을 조회하고 있어요"
    assert run.streamed_answer == result.answer == "851번 타정 수율은 96.5% 입니다"
    assert len([t for n, t in run.tokens if n == "respond"]) > 1  # 조각으로 나뉘어 나간다
    # 질문 이해·툴 루프의 LLM 토큰은 답변으로 나가지 않는다
    assert {n for n, _ in run.tokens} == {"respond"}


# ── 배치 비교 + 후속 질문 ───────────────────────────────────────────────────────


async def test_batch_comparison_values_match_data() -> None:
    ctx = make_chat_context()
    model = ScriptedChatModel(
        ChatPlan(
            intent="compare", batch_nos=["850", "851"], base_batch_no="850", metrics=["yield_pct"]
        ),
        one_call(_compare_call),
    )

    run = await run_chat(model, ctx, "850번과 851번의 타정 수율을 비교해 줘")

    result = run.result
    base, target = value(ctx, "yield_pct", "850"), value(ctx, "yield_pct", "851")
    [row] = result.comparisons
    assert (row.base_batch, row.batch, row.variable) == ("850", "851", "yield_pct")
    assert (row.base_value, row.value) == (round(base, 3), round(target, 3))
    assert row.diff == round(target - base, 3)
    assert result.session.focus.model_dump() == {
        "batch_nos": ["850", "851"],
        "base_batch_no": "850",
        "process_name": "타정",
        "metrics": ["yield_pct"],
        "intent": "compare",
    }


async def test_follow_up_question_keeps_batches_and_direction() -> None:
    """'850번과 851번의 타정 수율을 비교해 줘' → '그럼 평균 타정 압력은?'"""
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
        "850번과 851번의 타정 수율을 비교해 줘",
        ctx,
    )
    follow_model = ScriptedChatModel(
        ChatPlan(intent="lookup", metrics=["main_comp_force_mean"]), one_call(_compare_call)
    )

    second = await chat.ask(follow_model, "그럼 평균 타정 압력은?", ctx)

    [row] = second.result.comparisons
    assert (row.base_batch, row.batch) == ("850", "851")  # 같은 두 배치, 같은 방향
    assert row.variable == "main_comp_force_mean"
    assert row.diff == 1.5  # 13.5 − 12.0
    focus = second.result.session.focus
    assert (focus.batch_nos, focus.base_batch_no) == (["850", "851"], "850")
    assert focus.metrics == ["main_comp_force_mean"]
    # 질문 이해 단계는 서버 세션(focus)과 이전 대화를 받는다
    prompt = follow_model.understand_prompts[0]
    assert '"base_batch_no": "850"' in prompt
    assert "850번과 851번의 타정 수율을 비교해 줘" in prompt


# ── 원인 질문 ──────────────────────────────────────────────────────────────────


async def test_cause_without_evidence_is_not_confirmed() -> None:
    """'851번 수율이 습도 때문에 낮았어?' — 습도 기록이 없으면 확정하지 않는다."""
    model = ScriptedChatModel(ChatPlan(intent="cause", batch_nos=["851"], factors=["습도"]))

    run = await run_chat(model, make_chat_context(("851",)), "851번 수율이 습도 때문에 낮았어?")

    result = run.result
    assert "확정할 수 없습니다" in result.answer
    assert [i.kind for i in result.issues] == ["insufficient_evidence"]
    assert model.agent_calls == 0 and model.respond_prompts == []  # LLM이 원인을 지어낼 틈이 없다
    assert run.answer_deltas == [result.answer]  # 정해진 문장도 답변 조각으로 나간다
    assert result.session.focus.batch_nos == ["851"]


# ── 전문 지식 ──────────────────────────────────────────────────────────────────


def _knowledge_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        ChatPlan(intent="knowledge"),
        one_call(lambda _t: call("search_regulation", {"query": "수율 기준 일탈 조사"})),
    )


async def test_knowledge_sources_match_search_results(monkeypatch: pytest.MonkeyPatch) -> None:
    use_kgmp(monkeypatch, ["KGMP-p300-s1", "KGMP-p301-s2"])

    run = await run_chat(_knowledge_model(), make_chat_context(()), "수율 일탈은 어떻게 조사해?")

    result = run.result
    assert [s.chunk_id for s in result.sources] == ["KGMP-p300-s1", "KGMP-p301-s2"]
    assert result.sources[0].document == "의약품 제조 및 품질관리에 관한 규정"
    assert result.sources[0].location == "PDF 300쪽"
    assert result.issues == []


async def test_knowledge_no_results(monkeypatch: pytest.MonkeyPatch) -> None:
    use_kgmp(monkeypatch, [])

    run = await run_chat(_knowledge_model(), make_chat_context(()), "타정기 색깔 규정은?")

    assert run.result.sources == []
    assert [i.kind for i in run.result.issues] == ["no_documents"]


async def test_knowledge_search_unavailable_is_tool_failure() -> None:
    # 테스트에서는 vector store가 연결되지 않는다 → 도구 실패 (결과 없음과 다르다)
    run = await run_chat(_knowledge_model(), make_chat_context(()), "수율 일탈은 어떻게 조사해?")

    [issue] = run.result.issues
    assert (issue.kind, issue.tool) == ("tool_failed", "search_regulation")
    assert run.result.sources == []


def _sop_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        ChatPlan(intent="knowledge", batch_ref="none"),
        one_call(lambda _t: call("search_sop", {"query": "분말 용기 개방 시간 기준"})),
    )


async def test_sop_question_cites_sop_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    use_kgmp(monkeypatch, [], sop_ids=["SOP-SOP-4"])

    run = await run_chat(_sop_model(), make_chat_context(()), "SOP에서 용기 개방 시간 기준은?")

    [source] = run.result.sources
    assert source.chunk_id == "SOP-SOP-4"
    assert source.document == "타정 수율 일탈 대응 표준작업절차서"
    assert source.location == "3. 작업 절차 > 3.2 분말 대기·투입"
    assert run.result.issues == []


async def test_sop_no_results_is_no_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    use_kgmp(monkeypatch, [], sop_ids=[])

    run = await run_chat(_sop_model(), make_chat_context(()), "SOP에서 타정기 색깔 기준은?")

    [issue] = run.result.issues
    assert (issue.kind, issue.tool) == ("no_documents", "search_sop")
    assert "SOP" in issue.message
    assert run.result.sources == []


# ── 실패 유형 구별 ──────────────────────────────────────────────────────────────


async def test_nonexistent_batch() -> None:
    model = ScriptedChatModel(ChatPlan(intent="lookup", batch_nos=["999"]))

    run = await run_chat(model, make_chat_context((), missing=["999"]), "999번 수율은?")

    assert [i.kind for i in run.result.issues] == ["batch_not_found"]
    assert run.result.answer.startswith("999번 배치는 제조 기록에 없습니다.")
    assert model.agent_calls == 0


async def test_missing_measurement_is_not_zero() -> None:
    ctx = make_chat_context(("849", "850"))
    model = ScriptedChatModel(
        ChatPlan(
            intent="compare",
            batch_nos=["849", "850"],
            base_batch_no="849",
            metrics=["main_comp_force_mean"],
        ),
        one_call(_compare_call),
    )

    run = await run_chat(model, ctx, "849번과 850번 타정 압력 비교")

    [row] = run.result.comparisons
    assert row.base_value is None and row.value == 12.0
    assert row.diff is None and row.pct_change is None
    [issue] = run.result.issues
    assert (issue.kind, issue.batches, issue.variables) == (
        "missing_value",
        ["849"],
        ["main_comp_force_mean"],
    )
    assert "기록 없음" in model.respond_prompts[0]  # 툴 결과의 note가 respond까지 간다


async def test_tool_error_code_from_tool_is_kept() -> None:
    """LLM이 확인하지 않은 배치를 직접 부른 경우에도 툴 오류 코드로 '없는 배치'를 구별한다."""
    ctx = make_chat_context(("851",), missing=["999"])
    model = ScriptedChatModel(
        ChatPlan(intent="lookup", batch_nos=["851"]),
        one_call(lambda _t: call("get_batch_values", {"batch_nos": ["999"]})),
    )

    run = await run_chat(model, ctx, "851번 수율")

    [issue] = run.result.issues
    assert (issue.kind, issue.batches, issue.tool) == (
        "batch_not_found",
        ["999"],
        "get_batch_values",
    )


async def test_unexpected_tool_exception_is_tool_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*_args, **_kwargs):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(lookup, "get_batch_values", broken)
    model = ScriptedChatModel(
        ChatPlan(intent="lookup", batch_nos=["851"]),
        one_call(lambda t: call("get_batch_values", {"batch_nos": t["batch_nos"]})),
    )

    run = await run_chat(model, make_chat_context(("851",)), "851번 수율")

    [issue] = run.result.issues
    assert (issue.kind, issue.tool) == ("tool_failed", "get_batch_values")
    assert "db exploded" not in issue.message  # 내부 오류 내용은 내보내지 않는다
    assert run.result.answer  # 실패를 알리는 답은 나간다


# ── 확인 질문 · 툴 한도 ─────────────────────────────────────────────────────────


async def test_unclear_target_asks_back() -> None:
    model = ScriptedChatModel(ChatPlan(intent="compare"))

    run = await run_chat(model, make_chat_context(()), "비교해 줘")

    assert run.result.needs_clarification is True
    assert run.result.answer == NEEDS_COMPARE_PROMPT
    assert run.answer_deltas == [NEEDS_COMPARE_PROMPT]


async def test_tool_call_budget_stops_the_loop() -> None:
    def always_call(messages):
        n = sum(1 for m in messages if m.type == "tool")
        return call("get_batch_values", {"batch_nos": ["851"]}, call_id=f"c{n}")

    model = ScriptedChatModel(ChatPlan(intent="lookup", batch_nos=["851"]), always_call)

    run = await run_chat(model, make_chat_context(("851",)), "851번", max_tool_calls=2)

    assert model.agent_calls == 3  # 2번 실행 + 한도를 넘은 3번째는 실행하지 않고 답한다
    assert run.result.tools_used == ["get_batch_values"]
    assert run.result.answer
