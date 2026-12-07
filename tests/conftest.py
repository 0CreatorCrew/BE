from collections.abc import AsyncIterator, Iterator

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph

from app.agents import Agent, AgentRegistry
from app.api.deps import get_agent_registry
from app.core.config import get_settings
from app.core.llm_models import OpenAIModelName
from app.main import app


@pytest.fixture
def anyio_backend() -> str:
    # @pytest.mark.anyio 테스트를 asyncio 백엔드로만 실행 (trio 미사용)
    return "asyncio"


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _build_echo_graph():
    """LLM 없이 마지막 사용자 메시지와 지금까지의 메시지 수를 돌려주는 테스트용 에이전트."""

    def echo(state: MessagesState) -> dict:
        last = state["messages"][-1]
        return {"messages": [AIMessage(content=f"echo: {last.content} ({len(state['messages'])})")]}

    builder = StateGraph(MessagesState)
    builder.add_node("echo", echo)
    builder.add_edge(START, "echo")
    return builder.compile(checkpointer=InMemorySaver())


def build_model_probe(seen: list[str]):
    """실행에 정해진 LLM 모델 이름을 `seen`에 남기고 멈추는 테스트용 그래프."""

    def probe(state: MessagesState, config: RunnableConfig) -> dict:
        seen.append(config["configurable"]["model"])
        raise RuntimeError("probe")

    builder = StateGraph(MessagesState)
    builder.add_node("probe", probe)
    builder.add_edge(START, "probe")
    return builder.compile()


def other_model() -> str:
    """서버 설정(DEFAULT_MODEL)과 다른 모델. 요청에 보내도 무시되는지 볼 때 쓴다."""
    return next(m for m in OpenAIModelName if m != get_settings().DEFAULT_MODEL)


@pytest.fixture
def fake_registry() -> Iterator[AgentRegistry]:
    registry = AgentRegistry()
    registry.register(
        "echo", Agent(description="Echo agent for tests", graph_like=_build_echo_graph())
    )
    app.dependency_overrides[get_agent_registry] = lambda: registry
    yield registry
    app.dependency_overrides.pop(get_agent_registry, None)
