"""emit_step: custom 스트림으로 나가고, AgentService가 쓰는 메시지 변환을 통과한다."""

import pytest
from langgraph.graph import START, MessagesState, StateGraph

from app.agents.messages import langchain_to_chat_message
from app.agents.progress import CUSTOM_TYPE, emit_step

pytestmark = pytest.mark.anyio


async def _node(state: MessagesState) -> dict:
    emit_step(1, "과거 130배치와 비교: 24개 항목 중 8개가 평소와 달라요", compared=130)
    emit_step(2, "원인 가설 6개를 세웠어요")
    return {}


def _graph():
    builder = StateGraph(MessagesState)
    builder.add_node("node", _node)
    builder.add_edge(START, "node")
    return builder.compile()


async def test_emit_step_streams_custom_messages() -> None:
    events = [e async for e in _graph().astream({"messages": []}, stream_mode="custom")]

    chat_messages = [langchain_to_chat_message(e) for e in events]
    assert [m.type for m in chat_messages] == ["custom", "custom"]
    first = chat_messages[0].custom_data
    assert first["type"] == CUSTOM_TYPE
    assert first["stage"] == 1
    assert first["text"] == "과거 130배치와 비교: 24개 항목 중 8개가 평소와 달라요"
    assert first["data"] == {"compared": 130}
    assert first["at"]


async def test_emit_step_is_noop_without_custom_stream() -> None:
    assert await _graph().ainvoke({"messages": []}) == {"messages": []}
