"""에이전트 대화 메모리.

- checkpointer: thread_id 단위 단기 메모리 (대화 히스토리, interrupt 재개)
- store: thread를 넘나드는 장기 메모리
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from app.core.config import Settings

_POSTGRES_TODO = (
    "AGENT_MEMORY_BACKEND=postgres is not implemented yet. "
    "Add langgraph-checkpoint-postgres + psycopg[binary,pool] and use "
    "AsyncPostgresSaver / AsyncPostgresStore with an AsyncConnectionPool."
)


@asynccontextmanager
async def open_checkpointer(settings: Settings) -> AsyncIterator[BaseCheckpointSaver]:
    if settings.AGENT_MEMORY_BACKEND == "postgres":
        raise NotImplementedError(_POSTGRES_TODO)
    yield InMemorySaver()


@asynccontextmanager
async def open_store(settings: Settings) -> AsyncIterator[BaseStore]:
    if settings.AGENT_MEMORY_BACKEND == "postgres":
        raise NotImplementedError(_POSTGRES_TODO)
    yield InMemoryStore()
