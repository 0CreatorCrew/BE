"""하나의 LangSmith 키로 서비스 사용자(End-User)를 구분하는지 검증한다.

LangSmith 대신 캡처용 콜백을 tracing_callbacks에 넣어, 트레이서가 받는 루트 run의
name / run_id / tags / metadata를 그대로 확인한다.
"""

import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from langchain_core.callbacks import AsyncCallbackHandler

from app.agents import AgentRegistry
from app.api.deps import (
    get_agent_service,
    get_authenticated_user_id,
    get_settings,
)
from app.main import app
from app.schemas.agent import UserInput
from app.services.agent_service import AgentService

pytestmark = pytest.mark.anyio


class RootRunCapture(AsyncCallbackHandler):
    def __init__(self) -> None:
        self.roots: list[dict[str, Any]] = []

    async def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        if parent_run_id is None:
            self.roots.append(
                {
                    "name": kwargs.get("name"),
                    "run_id": str(run_id),
                    "tags": tags,
                    "metadata": metadata,
                }
            )


@pytest.fixture
def capture(fake_registry: AgentRegistry) -> Iterator[RootRunCapture]:
    capture = RootRunCapture()

    async def service_with_capture() -> AgentService:
        return AgentService(fake_registry, get_settings(), tracing_callbacks=lambda: [capture])

    app.dependency_overrides[get_agent_service] = service_with_capture
    yield capture
    app.dependency_overrides.pop(get_agent_service, None)


async def _invoke(client: AsyncClient, **body: Any) -> dict[str, Any]:
    response = await client.post("/api/v1/agents/echo/invoke", json={"message": "hi", **body})
    assert response.status_code == 200
    return response.json() | {"request_id": response.headers["X-Request-ID"]}


async def test_root_run_carries_ids_for_langsmith(
    client: AsyncClient, capture: RootRunCapture
) -> None:
    body = await _invoke(client, user_id="u-1")

    [root] = capture.roots
    assert root["name"] == "echo"
    assert root["run_id"] == body["run_id"]
    assert set(root["tags"]) >= {"agent:echo", "env:local"}
    assert root["metadata"]["thread_id"] == body["thread_id"]
    assert root["metadata"]["request_id"] == body["request_id"]


async def test_client_user_id_is_tracked(client: AsyncClient, capture: RootRunCapture) -> None:
    await _invoke(client, user_id="u-1")
    await _invoke(client, user_id="u-1")
    await _invoke(client, user_id="u-2")

    users = [(r["metadata"]["user_id"], r["metadata"]["user_id_source"]) for r in capture.roots]
    assert users == [("u-1", "client"), ("u-1", "client"), ("u-2", "client")]
    # 사용자 ID는 tag에 넣지 않는다
    assert all(not any("u-" in t for t in r["tags"]) for r in capture.roots)


async def test_missing_user_id_is_anonymous_with_isolated_memory(
    client: AsyncClient, capture: RootRunCapture, fake_registry: AgentRegistry
) -> None:
    await _invoke(client)
    await _invoke(client)

    # 트레이스에서는 anonymous 하나로 묶인다
    assert [r["metadata"]["user_id"] for r in capture.roots] == ["anonymous", "anonymous"]
    assert {r["metadata"]["user_id_source"] for r in capture.roots} == {"anonymous"}

    # 장기 메모리 네임스페이스는 실행마다 달라 익명 사용자끼리 섞이지 않는다
    service = AgentService(fake_registry, get_settings())
    end_user = AgentService.resolve_end_user(None, UserInput(message="m"))
    first = await service._prepare("echo", UserInput(message="m"), end_user)
    second = await service._prepare("echo", UserInput(message="m"), end_user)
    memory_ids = {r.config["configurable"]["user_id"] for r in (first, second)}
    assert len(memory_ids) == 2
    assert all(m.startswith("anonymous:") for m in memory_ids)


async def test_authenticated_user_overrides_client_user_id(
    client: AsyncClient, capture: RootRunCapture
) -> None:
    app.dependency_overrides[get_authenticated_user_id] = lambda: "auth-7"
    try:
        await _invoke(client, user_id="spoof")
    finally:
        app.dependency_overrides.pop(get_authenticated_user_id, None)

    [root] = capture.roots
    assert (root["metadata"]["user_id"], root["metadata"]["user_id_source"]) == ("auth-7", "auth")


async def test_user_id_is_in_our_logs(
    client: AsyncClient, capture: RootRunCapture, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    await _invoke(client, user_id="u-9")

    summary = next(r for r in caplog.records if r.getMessage() == "agent run finished")
    access = next(r for r in caplog.records if r.name == "app.access")
    assert summary.user_id == access.user_id == "u-9"


def test_resolve_end_user_priority() -> None:
    resolve = AgentService.resolve_end_user
    assert resolve("a", UserInput(message="m", user_id="c")).model_dump() == {
        "id": "a",
        "source": "auth",
    }
    assert resolve(None, UserInput(message="m", user_id="c")).source == "client"
    assert resolve(None, UserInput(message="m")).model_dump() == {
        "id": "anonymous",
        "source": "anonymous",
    }
