"""서비스가 만든 입력 state로 도는 에이전트 (chat=False) — AgentService.run_state."""

import operator
from collections.abc import Iterator
from typing import Annotated, Any, TypedDict

import pytest
from httpx import AsyncClient
from langchain_core.runnables import RunnableConfig
from langgraph.graph import START, StateGraph

from app.agents import Agent, AgentRegistry
from app.agents.model_routing import MODELS_KEY
from app.agents.progress import emit_step
from app.api.deps import get_agent_registry
from app.core.config import Settings
from app.core.llm_models import ModelTask, OpenAIModelName
from app.main import app
from app.schemas.agent import EndUser
from app.services.agent_service import AgentService

pytestmark = pytest.mark.anyio


class _State(TypedDict, total=False):
    numbers: list[int]
    total: int
    steps: Annotated[list[Any], operator.add]


def _build_sum_graph():
    async def add(state: _State) -> dict:
        step = emit_step(1, "더하기", n=len(state["numbers"]))
        return {"total": sum(state["numbers"]), "steps": [step]}

    builder = StateGraph(_State)
    builder.add_node("add", add)
    builder.add_edge(START, "add")
    return builder.compile()


@pytest.fixture
def registry() -> Iterator[AgentRegistry]:
    registry = AgentRegistry()
    registry.register(
        "sum", Agent(description="state 입력 에이전트", graph_like=_build_sum_graph(), chat=False)
    )
    app.dependency_overrides[get_agent_registry] = lambda: registry
    yield registry
    app.dependency_overrides.pop(get_agent_registry, None)


async def test_run_state_returns_final_state_and_custom_events(registry: AgentRegistry) -> None:
    service = AgentService(registry, Settings(OPENAI_API_KEY=None))
    events: list[Any] = []

    async def on_custom(event: Any) -> None:
        events.append(event)

    state = await service.run_state(
        "sum",
        {"numbers": [1, 2, 3]},
        end_user=EndUser(id="tester", source="client"),
        on_custom=on_custom,
    )

    assert state["total"] == 6
    assert [s.text for s in state["steps"]] == ["더하기"]
    assert len(events) == 1
    assert events[0].role == "custom"
    assert events[0].content[0]["type"] == "agent_step"


async def test_non_chat_agent_is_hidden_from_chat_api(
    client: AsyncClient, registry: AgentRegistry
) -> None:
    listed = await client.get("/api/v1/agents")
    assert listed.json()["agents"] == []

    response = await client.post("/api/v1/agents/sum/invoke", json={"message": "hi"})
    assert response.status_code == 404


async def test_run_config_carries_task_model_routes() -> None:
    """작업별 모델 표는 서버 설정에서 오고, 서비스가 넘긴 agent_config로 바꿀 수 없다."""
    seen: dict[str, Any] = {}

    async def probe(state: _State, config: RunnableConfig) -> dict:
        seen.update(config["configurable"])
        seen["metadata"] = config["metadata"]
        return {"total": 0}

    builder = StateGraph(_State)
    builder.add_node("probe", probe)
    builder.add_edge(START, "probe")
    registry = AgentRegistry()
    registry.register("probe", Agent(description="probe", graph_like=builder.compile(), chat=False))
    settings = Settings(
        _env_file=None,
        MODEL_HEAVY="gpt-6.1-terra",
        MODEL_HEAVY_REASONING_EFFORT="high",
        MODEL_TASK_OVERRIDES={ModelTask.CHAT_RESPOND: OpenAIModelName.GPT_61_TERRA},
    )

    await AgentService(registry, settings).run_state(
        "probe",
        {"numbers": []},
        end_user=EndUser(id="tester", source="client"),
        agent_config={"models": {}},
    )

    models = seen[MODELS_KEY]
    assert set(models) == {str(t) for t in ModelTask}
    assert models["rca.draft"] == {"model": "gpt-6.1-terra", "reasoning_effort": "high"}
    assert models["chat.respond"] == {"model": "gpt-6.1-terra", "reasoning_effort": None}
    assert models["chat.understand"] == {"model": "gpt-6-luna", "reasoning_effort": None}
    assert seen["metadata"]["models"]["heavy"] == "gpt-6.1-terra/high"
    assert seen["metadata"]["model_overrides"] == {"chat.respond": "gpt-6.1-terra"}
