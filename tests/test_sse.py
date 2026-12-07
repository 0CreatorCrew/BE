"""app/api/sse.py — SSE 직렬화·헤더 (api 레이어 공용)."""

import pytest
from httpx import AsyncClient
from pydantic import BaseModel

from app.agents import AgentRegistry
from app.api import sse


class _Event(BaseModel):
    type: str
    content: str


def test_data_line() -> None:
    assert sse.data(_Event(type="token", content="안녕")) == (
        'data: {"type":"token","content":"안녕"}\n\n'
    )


def test_named_event() -> None:
    assert sse.event("delta", _Event(type="delta", content="a")) == (
        'event: delta\ndata: {"type":"delta","content":"a"}\n\n'
    )


def test_multiline_text_gets_data_prefix_per_line() -> None:
    assert sse.data("첫 줄\n둘째 줄") == "data: 첫 줄\ndata: 둘째 줄\n\n"


def test_control_lines() -> None:
    assert sse.retry() == "retry: 3000\n\n"
    assert sse.PING == ": ping\n\n"
    assert sse.DONE == "data: [DONE]\n\n"


def test_response_doc() -> None:
    doc = sse.response_doc("설명")

    assert doc[200]["description"] == "설명"
    assert "text/event-stream" in doc[200]["content"]


@pytest.mark.anyio
async def test_agent_stream_uses_shared_headers(
    client: AsyncClient, fake_registry: AgentRegistry
) -> None:
    response = await client.post("/api/v1/agents/echo/stream", json={"message": "hi"})

    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.text.endswith(sse.DONE)
