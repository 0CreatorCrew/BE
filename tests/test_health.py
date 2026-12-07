from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient

from app.api.deps import get_database
from app.db import Database
from app.main import app

pytestmark = pytest.mark.anyio


async def test_health_check(client: AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {"app_name", "env", "version"} <= body.keys()


async def test_health_reports_database_not_configured(client: AsyncClient) -> None:
    # ASGITransport는 lifespan을 실행하지 않으므로 DB는 연결되지 않은 상태다.
    response = await client.get("/health")

    assert response.json()["database"] == "not_configured"


async def test_db_endpoint_without_database_returns_503(client: AsyncClient) -> None:
    response = await client.get("/api/v1/products")

    assert response.status_code == 503


@pytest.fixture
async def unreachable_database() -> AsyncIterator[Database]:
    db = Database()
    db.connect("postgresql+psycopg://u:p@127.0.0.1:1/none")
    app.dependency_overrides[get_database] = lambda: db
    yield db
    app.dependency_overrides.pop(get_database, None)
    await db.disconnect()


async def test_health_reports_database_unavailable(
    client: AsyncClient, unreachable_database: Database
) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["database"] == "unavailable"


async def test_db_endpoint_with_unreachable_database_returns_503(
    client: AsyncClient, unreachable_database: Database
) -> None:
    response = await client.get("/api/v1/products")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "데이터베이스에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요."
    }
