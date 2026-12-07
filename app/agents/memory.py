"""에이전트 대화 메모리.

- checkpointer: thread_id 단위 단기 메모리 (대화 히스토리, interrupt 재개, 물어보기 세션)
- store: thread를 넘나드는 장기 메모리

`AGENT_MEMORY_BACKEND`
- `memory`(기본): InMemorySaver / InMemoryStore. 재시작하면 사라지고 워커끼리 공유되지 않는다.
- `postgres`: AsyncPostgresSaver / AsyncPostgresStore. `POSTGRES_*`와 같은 DB,
  psycopg v3 풀 1개를 같이 쓴다.
  테이블(checkpoints, checkpoint_*, store, *_migrations)은 라이브러리의 `setup()`이 만들고 관리한다.
  도메인 테이블(`data/schema.sql`, public)과 섞이지 않게 별도 스키마 `agent_memory`에 둔다.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from sqlalchemy import URL

from app.core.config import Settings
from app.core.exceptions import DatabaseNotConfiguredError

POOL_MAX_SIZE = 10
MEMORY_SCHEMA = "agent_memory"


@dataclass(frozen=True)
class AgentMemory:
    checkpointer: BaseCheckpointSaver
    store: BaseStore


def conninfo(url: URL) -> str:
    """SQLAlchemy URL(`postgresql+psycopg://…`) → psycopg 접속 문자열 (비밀번호 포함)."""
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


@asynccontextmanager
async def open_memory(settings: Settings) -> AsyncIterator[AgentMemory]:
    if settings.AGENT_MEMORY_BACKEND == "postgres":
        if settings.database_url is None:
            raise DatabaseNotConfiguredError()
        async with open_postgres_memory(conninfo(settings.database_url)) as memory:
            yield memory
        return
    yield AgentMemory(checkpointer=InMemorySaver(), store=InMemoryStore())


@asynccontextmanager
async def open_postgres_memory(conn_string: str) -> AsyncIterator[AgentMemory]:
    # 지연 import: memory 백엔드만 쓰는 환경에서는 풀을 만들지 않는다.
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.store.postgres.aio import AsyncPostgresStore
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    async with AsyncConnectionPool(
        conn_string,
        max_size=POOL_MAX_SIZE,
        open=False,
        # autocommit·dict_row는 라이브러리 요구사항, prepare_threshold=0은 PgBouncer 등과의 호환.
        # 라이브러리 SQL은 테이블 이름을 스키마 없이 쓰므로 search_path로 전용 스키마를 가리킨다.
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "prepare_threshold": 0,
            "options": f"-c search_path={MEMORY_SCHEMA}",
        },
    ) as pool:
        async with pool.connection() as conn:
            await conn.execute(f"CREATE SCHEMA IF NOT EXISTS {MEMORY_SCHEMA}")
        checkpointer = AsyncPostgresSaver(pool)
        store = AsyncPostgresStore(pool)
        await checkpointer.setup()
        await store.setup()
        yield AgentMemory(checkpointer=checkpointer, store=store)
