"""AGENT_MEMORY_BACKEND=postgres — 실제 PostgreSQL 18 (testcontainers)."""

import operator
from typing import Annotated, TypedDict
from uuid import uuid4

import pytest
from langgraph.graph import START, StateGraph
from sqlalchemy import URL, text

from app.agents import Agent, AgentRegistry
from app.agents.memory import conninfo, open_memory, open_postgres_memory
from app.core.config import Settings
from app.core.exceptions import DatabaseNotConfiguredError
from app.db import Database

pytestmark = pytest.mark.anyio


class _State(TypedDict):
    turns: Annotated[list[str], operator.add]


def _graph():
    async def remember(state: _State) -> dict:
        return {}

    builder = StateGraph(_State)
    builder.add_node("remember", remember)
    builder.add_edge(START, "remember")
    return builder.compile()


async def test_thread_state_survives_new_pool(postgres_url: URL, database: Database) -> None:
    """같은 thread_id면 풀·그래프를 새로 만들어도(재시작 가정) 이전 state에 이어진다."""
    config = {"configurable": {"thread_id": f"t-{uuid4()}"}}

    async with open_postgres_memory(conninfo(postgres_url)) as memory:
        graph = _graph()
        graph.checkpointer = memory.checkpointer
        await graph.ainvoke({"turns": ["첫 질문"]}, config)

    async with open_postgres_memory(conninfo(postgres_url)) as memory:
        graph = _graph()
        graph.checkpointer = memory.checkpointer
        result = await graph.ainvoke({"turns": ["두 번째 질문"]}, config)
        other = await graph.ainvoke(
            {"turns": ["다른 대화"]}, {"configurable": {"thread_id": f"t-{uuid4()}"}}
        )

    assert result["turns"] == ["첫 질문", "두 번째 질문"]
    assert other["turns"] == ["다른 대화"]
    # 라이브러리 테이블은 도메인 스키마(public)가 아니라 agent_memory에 있다
    tables = await _tables(database)
    assert ("agent_memory", "checkpoints") in tables
    assert not any(schema == "public" and name.startswith("checkpoint") for schema, name in tables)


async def _tables(db: Database) -> set[tuple[str, str]]:
    async with db.transaction() as session:
        rows = await session.execute(
            text("SELECT schemaname, tablename FROM pg_tables WHERE tablename LIKE 'checkpoint%'")
        )
        return {(r[0], r[1]) for r in rows}


async def test_postgres_backend_requires_database() -> None:
    settings = Settings(_env_file=None, AGENT_MEMORY_BACKEND="postgres")

    with pytest.raises(DatabaseNotConfiguredError):
        async with open_memory(settings):
            pass


def test_conninfo_uses_plain_postgres_driver() -> None:
    url = URL.create(
        "postgresql+psycopg", username="u", password="p@ss", host="h", port=5432, database="d"
    )

    assert conninfo(url) == "postgresql://u:p%40ss@h:5432/d"


async def test_memory_attached_only_to_agents_that_use_it() -> None:
    registry = AgentRegistry()
    registry.register("chatbot", Agent(description="대화형", graph_like=_graph()))
    registry.register("rca", Agent(description="백그라운드", graph_like=_graph(), chat=False))
    registry.register(
        "chat", Agent(description="세션", graph_like=_graph(), chat=False, memory=True)
    )
    settings = Settings(_env_file=None)

    async with open_memory(settings) as memory:
        registry.attach_memory(memory.checkpointer, memory.store)

    assert registry.get("chatbot").checkpointer is memory.checkpointer
    assert registry.get("chat").checkpointer is memory.checkpointer
    assert not registry.get("rca").checkpointer
