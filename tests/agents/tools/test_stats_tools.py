"""통계 툴층. ToolNode로 InjectedState 주입과 ToolException 처리를 확인한다."""

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from app.agents.tools import build_stats_tools
from app.schemas.investigation import InvestigationContext
from tests.agents.tools.conftest import FOCUS

pytestmark = pytest.mark.anyio


def _call(name: str, args: dict, call_id: str = "call-1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


class _State(MessagesState):
    """테스트 전용 최소 state. 실제 에이전트 state는 에이전트마다 정의한다."""

    rca_ctx: Any
    capa_ctx: Any


async def _run(state: dict, message: AIMessage, context_key: str = "rca_ctx") -> ToolMessage:
    builder = StateGraph(_State)
    builder.add_node("tools", ToolNode(build_stats_tools(context_key)))
    builder.add_edge(START, "tools")
    result = await builder.compile().ainvoke({**state, "messages": [message]})
    tool_message = result["messages"][-1]
    assert isinstance(tool_message, ToolMessage)
    return tool_message


def test_injected_context_is_hidden_from_llm() -> None:
    for t in build_stats_tools("rca_ctx"):
        assert "ctx" not in t.tool_call_schema.model_json_schema().get("properties", {})


async def test_tool_reads_context_from_state_key(ctx: InvestigationContext) -> None:
    message = await _run(
        {"rca_ctx": ctx}, _call("compare_to_usual", {"variables": ["setup_duration_min"]})
    )

    assert message.status == "success"
    body = json.loads(message.content)
    assert body["rows"][0]["batch"] == FOCUS
    assert body["rows"][0]["label"] == "셋업 시간"


async def test_serialized_context_in_state(ctx: InvestigationContext) -> None:
    # checkpointer 등을 거쳐 dict로 들어와도 동작
    message = await _run({"rca_ctx": ctx.model_dump()}, _call("list_variables", {}))

    assert message.status == "success"
    assert json.loads(message.content)["focus_batches"] == [FOCUS]


async def test_custom_context_key(ctx: InvestigationContext) -> None:
    message = await _run(
        {"capa_ctx": ctx}, _call("list_variables", {"category_6m": "자재"}), context_key="capa_ctx"
    )

    assert [v["variable"] for v in json.loads(message.content)["variables"]] == ["api_water"]


async def test_input_error_is_returned_to_llm(ctx: InvestigationContext) -> None:
    message = await _run({"rca_ctx": ctx}, _call("detect_outliers", {"variables": ["셋업시간"]}))

    assert message.status == "error"
    assert "비슷한 이름" in message.content


async def test_missing_context_is_a_graph_error() -> None:
    [list_variables] = [t for t in build_stats_tools("rca_ctx") if t.name == "list_variables"]

    with pytest.raises(RuntimeError, match="rca_ctx"):
        await list_variables.ainvoke({"ctx": None})
