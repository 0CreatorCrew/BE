import json

import pytest
from httpx import AsyncClient

from app.agents import Agent, AgentRegistry, LazyLoadingAgent
from app.core.config import Settings, get_settings
from app.main import app

pytestmark = pytest.mark.anyio


@pytest.fixture
def settings_without_llm_key():
    app.dependency_overrides[get_settings] = lambda: Settings(OPENAI_API_KEY=None)
    yield
    app.dependency_overrides.pop(get_settings, None)


async def test_list_agents_is_empty_by_default(
    client: AsyncClient, settings_without_llm_key: None
) -> None:
    response = await client.get("/api/v1/agents")

    assert response.status_code == 200
    body = response.json()
    assert body["agents"] == []
    assert body["models"] == []
    assert body["default_model"] == "gpt-6-luna"


async def test_list_agents_includes_registered(
    client: AsyncClient, fake_registry: AgentRegistry
) -> None:
    response = await client.get("/api/v1/agents")

    assert response.json()["agents"] == [{"key": "echo", "description": "Echo agent for tests"}]


async def test_invoke_keeps_conversation_per_thread(
    client: AsyncClient, fake_registry: AgentRegistry
) -> None:
    first = await client.post("/api/v1/agents/echo/invoke", json={"message": "hi"})

    assert first.status_code == 200
    body = first.json()
    assert body["type"] == "ai"
    assert body["content"] == "echo: hi (1)"
    assert body["run_id"]
    thread_id = body["thread_id"]

    second = await client.post(
        "/api/v1/agents/echo/invoke", json={"message": "again", "thread_id": thread_id}
    )
    # 같은 thread에 human/ai/human 3개 메시지가 쌓여 있어야 한다.
    assert second.json()["content"] == "echo: again (3)"


async def test_invoke_unknown_agent_returns_404(
    client: AsyncClient, fake_registry: AgentRegistry
) -> None:
    response = await client.post("/api/v1/agents/nope/invoke", json={"message": "hi"})

    assert response.status_code == 404


async def test_invoke_with_unavailable_model_returns_400(
    client: AsyncClient, fake_registry: AgentRegistry, settings_without_llm_key: None
) -> None:
    response = await client.post(
        "/api/v1/agents/echo/invoke", json={"message": "hi", "model": "gpt-6-luna"}
    )

    assert response.status_code == 400


async def test_invoke_with_reserved_config_key_returns_422(
    client: AsyncClient, fake_registry: AgentRegistry
) -> None:
    response = await client.post(
        "/api/v1/agents/echo/invoke",
        json={"message": "hi", "agent_config": {"thread_id": "x"}},
    )

    assert response.status_code == 422


async def test_stream_emits_message_and_done(
    client: AsyncClient, fake_registry: AgentRegistry
) -> None:
    response = await client.post("/api/v1/agents/echo/stream", json={"message": "hi"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = [line.removeprefix("data: ") for line in response.text.split("\n\n") if line]
    assert lines[-1] == "[DONE]"
    events = [json.loads(line) for line in lines[:-1]]
    assert [e["type"] for e in events] == ["message"]
    assert events[0]["content"]["content"] == "echo: hi (1)"


async def test_stream_unknown_agent_returns_404_before_streaming(
    client: AsyncClient, fake_registry: AgentRegistry
) -> None:
    response = await client.post("/api/v1/agents/nope/stream", json={"message": "hi"})

    assert response.status_code == 404


async def test_lifespan_loads_lazy_agents_and_attaches_memory(
    monkeypatch: pytest.MonkeyPatch, fake_registry: AgentRegistry
) -> None:
    echo_graph = fake_registry.get("echo")

    class LazyEcho(LazyLoadingAgent):
        async def load(self) -> None:
            self._graph = echo_graph
            self._loaded = True

    registry = AgentRegistry()
    lazy = LazyEcho()
    registry.register("lazy-echo", Agent(description="lazy", graph_like=lazy))
    monkeypatch.setattr("app.main.agent_registry", registry)
    # .env(Postgres 메모리·DB) 없이: 인메모리 checkpointer/store로만 검사한다.
    monkeypatch.setattr("app.main.get_settings", lambda: Settings(_env_file=None))
    original_checkpointer = echo_graph.checkpointer

    # ASGITransport는 lifespan을 실행하지 않으므로 직접 실행한다.
    async with app.router.lifespan_context(app):
        assert lazy.loaded
        assert registry.get("lazy-echo").checkpointer is not original_checkpointer
        assert registry.get("lazy-echo").store is not None
