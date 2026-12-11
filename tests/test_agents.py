import json

import pytest
from httpx import AsyncClient

from app.agents import Agent, AgentRegistry, LazyLoadingAgent
from app.api.deps import get_agent_registry
from app.core.config import Settings, get_settings
from app.main import app
from tests.conftest import build_model_probe, other_model

pytestmark = pytest.mark.anyio


async def test_list_agents_is_empty_by_default(client: AsyncClient) -> None:
    response = await client.get("/api/v1/agents")

    assert response.status_code == 200
    assert response.json() == {"agents": []}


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


async def test_requested_model_is_ignored(client: AsyncClient) -> None:
    seen: list[str] = []
    registry = AgentRegistry()
    registry.register("probe", Agent(description="probe", graph_like=build_model_probe(seen)))
    app.dependency_overrides[get_agent_registry] = lambda: registry
    try:
        response = await client.post(
            "/api/v1/agents/probe/stream", json={"message": "hi", "model": other_model()}
        )
    finally:
        app.dependency_overrides.pop(get_agent_registry, None)

    assert response.status_code == 200
    assert seen == [get_settings().DEFAULT_MODEL]


def test_no_request_body_accepts_model() -> None:
    """LLM 모델은 서버가 정한다. 요청 본문에 model 칸이 다시 생기면 실패한다."""
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    found: list[str] = []

    def visit(node: object, where: str, seen: frozenset[str] = frozenset()) -> None:
        if isinstance(node, list):
            for item in node:
                visit(item, where, seen)
        elif isinstance(node, dict):
            if "model" in (node.get("properties") or {}):
                found.append(where)
            name = str(node.get("$ref", "")).rpartition("/")[2]
            if name and name not in seen:
                visit(schemas[name], where, seen | {name})
            for value in node.values():
                visit(value, where, seen)

    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            visit(operation.get("requestBody"), f"{method} {path}")
            names = [p["name"] for p in operation.get("parameters", [])]
            if "model" in names:
                found.append(f"{method} {path}")
    assert found == []


@pytest.mark.parametrize("key", ["thread_id", "user_id", "model", "models"])
async def test_invoke_with_reserved_config_key_returns_422(
    client: AsyncClient, fake_registry: AgentRegistry, key: str
) -> None:
    response = await client.post(
        "/api/v1/agents/echo/invoke",
        json={"message": "hi", "agent_config": {key: "x"}},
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
