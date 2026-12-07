"""PostgreSQL 18 컨테이너(testcontainers)에 data/schema.sql을 적용해 테스트. Docker 없으면 skip."""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import URL, make_url

from app.api.deps import get_database
from app.db import Database
from app.main import app

SCHEMA_SQL = Path(__file__).resolve().parents[2] / "data" / "schema.sql"


def _docker_available() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:
        return False
    return True


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[URL]:
    if not _docker_available():
        pytest.skip("Docker is not available")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:18", driver="psycopg") as container:
        url = make_url(container.get_connection_url())
        with psycopg.connect(
            **url.translate_connect_args(username="user", database="dbname"), autocommit=True
        ) as conn:
            conn.execute(SCHEMA_SQL.read_text())
        yield url


@pytest.fixture
async def database(postgres_url: URL) -> AsyncIterator[Database]:
    """app의 DB를 테스트 컨테이너로 교체하고, 테스트가 끝나면 모든 테이블을 비운다.

    에이전트 메모리(agent_memory 스키마)는 비우지 않는다 — 테스트마다 다른 thread_id를 쓴다.
    """
    db = Database()
    db.connect(postgres_url)
    app.dependency_overrides[get_database] = lambda: db
    yield db
    app.dependency_overrides.pop(get_database, None)
    await db.disconnect()
    with psycopg.connect(
        **postgres_url.translate_connect_args(username="user", database="dbname"), autocommit=True
    ) as conn:
        tables = conn.execute(
            "SELECT string_agg(quote_ident(tablename), ', ') FROM pg_tables "
            "WHERE schemaname = 'public'"
        ).fetchone()[0]
        conn.execute(f"TRUNCATE {tables} RESTART IDENTITY CASCADE")
