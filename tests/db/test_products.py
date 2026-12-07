import pytest
from httpx import AsyncClient
from sqlalchemy import insert

from app.db import Database
from app.models import Product

pytestmark = pytest.mark.anyio


async def _insert_products(db: Database, count: int) -> None:
    async for session in db.session():
        await session.execute(
            insert(Product),
            [
                {
                    "product_code": str(10 + i),
                    "product_name": f"제품 {i}",
                    "dosage_form": "정제",
                    "description": "흰색 원형 정제",
                }
                for i in range(1, count + 1)
            ],
        )


async def test_list_products(client: AsyncClient, database: Database) -> None:
    await _insert_products(database, 3)

    response = await client.get("/api/v1/products", params={"limit": 2, "offset": 1})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert [p["product_name"] for p in body["items"]] == ["제품 2", "제품 3"]


async def test_list_products_by_code(client: AsyncClient, database: Database) -> None:
    await _insert_products(database, 3)

    body = (await client.get("/api/v1/products", params={"product_code": "12"})).json()
    assert body["total"] == 1
    assert [p["product_name"] for p in body["items"]] == ["제품 2"]

    # 일부만 같은 코드는 찾지 않는다
    body = (await client.get("/api/v1/products", params={"product_code": "1"})).json()
    assert (body["total"], body["items"]) == (0, [])
    empty = await client.get("/api/v1/products", params={"product_code": ""})
    assert empty.status_code == 422


async def test_get_product(client: AsyncClient, database: Database) -> None:
    await _insert_products(database, 1)

    response = await client.get("/api/v1/products/1")

    assert response.status_code == 200
    assert response.json() == {
        "product_id": 1,
        "product_code": "11",
        "product_name": "제품 1",
        "dosage_form": "정제",
        "description": "흰색 원형 정제",
    }


async def test_get_missing_product_returns_404(client: AsyncClient, database: Database) -> None:
    response = await client.get("/api/v1/products/999")

    assert response.status_code == 404


async def test_limit_out_of_range_returns_422(client: AsyncClient, database: Database) -> None:
    response = await client.get("/api/v1/products", params={"limit": 0})

    assert response.status_code == 422


async def test_health_reports_database_ok(client: AsyncClient, database: Database) -> None:
    response = await client.get("/health")

    assert response.json()["database"] == "ok"
