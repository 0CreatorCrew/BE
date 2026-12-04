"""컨텍스트 조회 툴 계산층 + ToolNode 경유 1건."""

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from app.agents.tools import (
    build_context_tools,
    build_investigation_tools,
    lookup,
    parse_tool_error,
)
from app.core.exceptions import ContextLookupError, StatsInputError
from app.schemas.investigation import InvestigationContext
from tests.agents.tools.conftest import FOCUS, N_ROWS

pytestmark = pytest.mark.anyio


async def test_get_focus_batch(ctx: InvestigationContext) -> None:
    result = await lookup.get_focus_batch(ctx)

    assert result["focus"]["batch_no"] == FOCUS
    assert result["focus"]["equipment_name"] == "타정기 2"
    assert result["scope"] == {
        "product_code": "13",
        "process_name": "타정",
        "n_batches": N_ROWS,
        "n_reference_batches": N_ROWS - 1,
        "first_batch": "722",
        "last_batch": FOCUS,
    }


async def test_get_batch_values_side_by_side(ctx: InvestigationContext) -> None:
    result = await lookup.get_batch_values(
        ctx, batch_nos=["Batch 851", "850"], variables=["셋업 시간", "trial_run_count"]
    )

    assert result["batches"] == [FOCUS, "850"]
    assert result["focus_batches"] == [FOCUS]
    setup = result["rows"][0]
    assert setup["label"] == "셋업 시간"
    assert setup["values"][FOCUS] == 212.0
    assert 40 < setup["usual"] < 56  # 조사 배치를 뺀 중앙값
    assert [r["variable"] for r in result["rows"]] == ["setup_duration_min", "trial_run_count"]


async def test_get_batch_values_defaults_to_outcome_and_factors(ctx: InvestigationContext) -> None:
    result = await lookup.get_batch_values(ctx, batch_nos=[FOCUS])

    names = [r["variable"] for r in result["rows"]]
    assert names[0] == "yield_pct"
    assert set(names) == set(ctx.table.features)
    # 값이 없으면 null
    stop = next(r for r in result["rows"] if r["variable"] == "setup_stop_min")
    assert stop["values"][FOCUS] == 203.0
    assert stop["usual"] is None


async def test_unknown_batch_suggests_numbers(ctx: InvestigationContext) -> None:
    with pytest.raises(ContextLookupError, match="분석 표에 없는 배치 '852'"):
        await lookup.get_batch_values(ctx, batch_nos=["852"])


async def test_unknown_variable_in_lookup(ctx: InvestigationContext) -> None:
    with pytest.raises(StatsInputError, match="알 수 없는 변수"):
        await lookup.get_batch_values(ctx, batch_nos=[FOCUS], variables=["온습도"])


async def test_too_many_batches(ctx: InvestigationContext) -> None:
    with pytest.raises(ContextLookupError, match="10개"):
        await lookup.get_batch_records(ctx, batch_nos=ctx.table.row_ids[:11])


async def test_get_batch_records(ctx: InvestigationContext) -> None:
    result = await lookup.get_batch_records(ctx, batch_nos=[FOCUS, "849"])

    focus, other = result["records"]
    assert focus["is_focus"] is True
    assert focus["stop_reason"] is None  # 기록 없음
    assert focus["yield_out_reason"] == "셋업 장기화"
    assert focus["material_lots"] == ["205"]
    assert other["is_focus"] is False
    assert other["stop_reason"] == "점검"
    assert result["not_loaded"] == []


async def test_find_batches_by_lot(ctx: InvestigationContext) -> None:
    result = await lookup.find_batches(ctx, material_lot="205")

    assert [b["batch_no"] for b in result["batches"]] == ["850", FOCUS]
    assert result["batches"][1]["is_focus"] is True
    assert "yield_pct" in result["batches"][0]


async def test_find_batches_and_condition_and_limit(ctx: InvestigationContext) -> None:
    result = await lookup.find_batches(ctx, material_lot="204", equipment="타정기 1", limit=3)

    assert result["n_matches_total"] > 3
    assert len(result["batches"]) == 3
    assert all(b["equipment"] == ["타정기 1"] for b in result["batches"])
    # 최근 것부터 자른다 (표 순서 유지)
    assert result["batches"][-1]["batch_no"] == "848"


async def test_unknown_batch_errors_are_distinguished(ctx: InvestigationContext) -> None:
    ctx = ctx.model_copy(
        update={"missing_batch_nos": ["999"], "excluded_batches": {"X01": "다른 제품 (17 제품 17)"}}
    )

    with pytest.raises(ContextLookupError) as not_found:
        await lookup.get_batch_values(ctx, batch_nos=["999"])
    with pytest.raises(ContextLookupError) as excluded:
        await lookup.get_batch_values(ctx, batch_nos=["X01"])
    with pytest.raises(ContextLookupError) as outside:
        await lookup.get_batch_values(ctx, batch_nos=["700"])

    assert not_found.value.code == "batch_not_found"
    assert "존재하지 않는 배치" in str(not_found.value)
    assert excluded.value.code == "batch_out_of_scope"
    assert "다른 제품" in str(excluded.value)
    # 컨텍스트를 만들 때 확인하지 않은 번호는 '없다'고 단정하지 않는다
    assert outside.value.code == "batch_out_of_scope"


async def test_find_batches_needs_a_condition(ctx: InvestigationContext) -> None:
    with pytest.raises(ContextLookupError, match="material_lot"):
        await lookup.find_batches(ctx)


# ── 툴층 ──────────────────────────────────────────────────────────────────────


class _State(MessagesState):
    rca_ctx: Any


async def _run(ctx: InvestigationContext, name: str, args: dict) -> ToolMessage:
    builder = StateGraph(_State)
    builder.add_node("tools", ToolNode(build_context_tools("rca_ctx")))
    builder.add_edge(START, "tools")
    message = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "c1"}])
    result = await builder.compile().ainvoke({"messages": [message], "rca_ctx": ctx})
    return result["messages"][-1]


async def test_context_tool_via_tool_node(ctx: InvestigationContext) -> None:
    message = await _run(ctx, "get_focus_batch", {})

    assert message.status == "success"
    body = json.loads(message.content)
    # Decimal·datetime도 JSON으로
    assert body["focus"]["yield_pct"] == 96.506
    assert body["focus"]["work_start"] == "2021-01-21T12:01:00"


async def test_context_tool_error_goes_back_to_llm(ctx: InvestigationContext) -> None:
    message = await _run(ctx, "get_batch_records", {"batch_nos": ["999"]})

    assert message.status == "error"
    assert "분석 표에 없는 배치" in message.content


async def test_tool_error_carries_code(ctx: InvestigationContext) -> None:
    ctx = ctx.model_copy(update={"missing_batch_nos": ["999"]})

    message = await _run(ctx, "get_batch_records", {"batch_nos": ["999"]})

    assert message.status == "error"
    code, text = parse_tool_error(message.content)
    assert code == "batch_not_found"
    assert text.startswith("존재하지 않는 배치 '999'")


def test_parse_tool_error_plain_text() -> None:
    assert parse_tool_error("그냥 오류") == (None, "그냥 오류")


def test_build_investigation_tools_names() -> None:
    names = [t.name for t in build_investigation_tools("rca_ctx")]

    assert names == [
        "get_focus_batch",
        "get_batch_values",
        "get_batch_records",
        "find_batches",
        "list_variables",
        "compare_to_usual",
        "detect_outliers",
        "correlate_with_outcome",
        "compare_groups",
        "rank_factors",
    ]
