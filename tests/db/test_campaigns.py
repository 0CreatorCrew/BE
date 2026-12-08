"""운영 중인 캠페인 조회 API — 실제 PostgreSQL 18 (testcontainers)."""

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import insert

from app.db import Database
from app.models import (
    BrStep,
    Campaign,
    IncidentReport,
    ManufacturingOrder,
    MoStep,
    Process,
    Product,
    ProductStandard,
)
from app.services.report_workflow import CAPA_RUNNING, CLOSED
from tests.db.accounts import add_accounts, login

pytestmark = pytest.mark.anyio

URL = "/api/v1/campaigns/active"
USER = 1
BLENDING, TABLETING = 2, 3
T0 = datetime(2026, 11, 24, 8, 54)


async def _prepare(db: Database, client: AsyncClient, campaigns: dict[int, str]) -> None:
    """제품 13·17, 캠페인(`{id: 상태}`), 로그인."""
    products = [
        {
            "product_id": pid,
            "product_code": code,
            "product_name": f"제품 {code}",
            "dosage_form": "정제",
            "description": "-",
        }
        for pid, code in ((1, "13"), (2, "17"))
    ]
    standards = [
        {
            "ps_id": pid,
            "product_id": pid,
            "indications": "-",
            "dosage_admin": "-",
            "standard_batch_size": 100,
            "batch_size_unit": "정",
            "written_date": date(2020, 1, 1),
        }
        for pid in (1, 2)
    ]
    processes = [
        {"process_id": BLENDING, "process_name": "혼합"},
        {"process_id": TABLETING, "process_name": "타정"},
    ]
    rows = [
        {"campaign_id": cid, "campaign_no": f"C-{cid}", "status": status}
        for cid, status in campaigns.items()
    ]
    async with db.transaction() as session:
        for model, values in (
            (Product, products),
            (ProductStandard, standards),
            (Process, processes),
            (Campaign, rows),
        ):
            if values:
                await session.execute(insert(model.__table__), values)
    await add_accounts(db, USER)
    await login(client, USER)


async def _batch(
    db: Database,
    order_id: int,
    *,
    campaign_id: int = 1,
    ps_id: int = 1,
    day: int | None = None,
    yield_pct: float | None = None,
    lower: float | None = 95.0,
    upper: float | None = 100.0,
    incidents: tuple[str, ...] = (),
) -> None:
    """배치 하나. `day`가 없으면 작업 시작 전, `lower`가 없으면 타정 공정 기준 없음."""
    key = {"order_id": order_id, "step_no": TABLETING}
    async with db.transaction() as session:
        session.add(
            ManufacturingOrder(
                order_id=order_id,
                ps_id=ps_id,
                batch_no=str(order_id),
                batch_size=100,
                batch_size_unit="정",
                campaign_id=campaign_id,
            )
        )
        await session.flush()
        if lower is None:
            return
        session.add(
            MoStep(**key, process_id=TABLETING, yield_lower_limit=lower, yield_upper_limit=upper)
        )
        # 다른 공정의 기준은 그래프에 섞이지 않는다
        session.add(
            MoStep(
                order_id=order_id,
                step_no=BLENDING,
                process_id=BLENDING,
                yield_lower_limit=10,
            )
        )
        await session.flush()
        if day is not None:
            start = T0 + timedelta(days=day)
            end = None if yield_pct is None else start + timedelta(hours=6)
            session.add(BrStep(**key, yield_pct=yield_pct, work_start=start, work_end=end))
            await session.flush()
        for n, status in enumerate(incidents):
            session.add(
                IncidentReport(
                    **key,
                    incident_no=f"INC-{order_id}-{n}",
                    incident_type="수율 일탈",
                    occurred_from=T0,
                    discovered_at=T0,
                    compare_batch_count=1,
                    process_boundary="-",
                    yield_lower_limit=lower,
                    occurrence_detail="-",
                    status=status,
                )
            )
            await session.flush()


async def _get(client: AsyncClient, product_code: str = "13") -> dict[str, Any]:
    response = await client.get(URL, params={"product_code": product_code})
    assert response.status_code == 200, response.text
    return response.json()


async def test_active_campaign_graph(client: AsyncClient, database: Database) -> None:
    await _prepare(database, client, {1: "운영 중"})
    # 배치 ID 순서와 작업 시작 순서가 다르다
    await _batch(database, 855)
    await _batch(database, 851, day=1, yield_pct=94.002, incidents=(CAPA_RUNNING,))
    await _batch(database, 850, day=0, yield_pct=98.4)
    await _batch(database, 852, day=2, yield_pct=93, incidents=(CLOSED,))
    await _batch(database, 853, day=3, lower=96.5)
    await _batch(database, 854)

    body = await _get(client)

    assert (body["product_code"], body["product_name"]) == ("13", "제품 13")
    [campaign] = body["campaigns"]
    batches = campaign.pop("batches")
    assert campaign == {
        "campaign_id": 1,
        "campaign_no": "C-1",
        "status": "운영 중",
        "started_at": "2026-11-24T08:54:00+09:00",
        "yield_lower_limit": "96.500",  # 가장 최근에 시작한 853의 기준
        "yield_upper_limit": "100.000",
        "batch_count": 6,
        "measured_count": 3,
        "below_limit_count": 2,
        "needs_action": True,
    }
    assert [(b["batch_no"], b["yield_pct"], b["state"]) for b in batches] == [
        ("850", "98.400", "정상"),
        ("851", "94.002", "조치 필요"),
        ("852", "93.000", "종결"),
        ("853", None, "현재 공정"),
        ("854", None, "예정"),
        ("855", None, "예정"),
    ]
    assert batches[0] == {
        "order_id": 850,
        "batch_no": "850",
        "process_name": "타정",
        "work_start": "2026-11-24T08:54:00+09:00",
        "work_end": "2026-11-24T14:54:00+09:00",
        "yield_pct": "98.400",
        "yield_lower_limit": "95.000",
        "yield_upper_limit": "100.000",
        "state": "정상",
        "incident_id": None,
    }


async def test_only_active_campaigns_of_the_product(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database, client, {1: "운영 중", 2: "종료", 3: "운영 중"})
    await _batch(database, 10, campaign_id=1, day=0, yield_pct=98)
    await _batch(database, 11, campaign_id=2, day=0, yield_pct=98)
    await _batch(database, 12, campaign_id=3, day=0, yield_pct=98)
    await _batch(database, 13, campaign_id=1, ps_id=2, day=0, yield_pct=98)

    def numbers(body: dict[str, Any]) -> list[tuple[str, list[str]]]:
        return [
            (c["campaign_no"], [b["batch_no"] for b in c["batches"]]) for c in body["campaigns"]
        ]

    assert numbers(await _get(client)) == [("C-1", ["10"]), ("C-3", ["12"])]
    # 같은 캠페인이라도 요청한 제품의 배치만
    assert numbers(await _get(client, "17")) == [("C-1", ["13"])]


async def test_all_batches_are_returned(client: AsyncClient, database: Database) -> None:
    await _prepare(database, client, {1: "운영 중"})
    for i in range(1, 31):
        await _batch(database, i, day=i, yield_pct=98)

    [campaign] = (await _get(client))["campaigns"]

    assert [b["batch_no"] for b in campaign["batches"]] == [str(i) for i in range(1, 31)]
    assert (campaign["batch_count"], campaign["needs_action"]) == (30, False)


async def test_open_incident_comes_first_without_duplicating_batch(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database, client, {1: "운영 중"})
    await _batch(database, 851, day=0, yield_pct=94, incidents=(CAPA_RUNNING, CLOSED))

    [campaign] = (await _get(client))["campaigns"]

    [batch] = campaign["batches"]
    assert (batch["state"], batch["incident_id"]) == ("조치 필요", 1)


async def test_batch_without_tableting_step_is_kept(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database, client, {1: "운영 중"})
    await _batch(database, 850, lower=None)

    [campaign] = (await _get(client))["campaigns"]

    [batch] = campaign["batches"]
    assert batch["state"] == "예정"
    for field in ("process_name", "yield_pct", "yield_lower_limit", "yield_upper_limit"):
        assert batch[field] is None
    assert (campaign["started_at"], campaign["yield_lower_limit"]) == (None, None)


async def test_no_active_campaign_is_empty(client: AsyncClient, database: Database) -> None:
    await _prepare(database, client, {1: "종료"})
    await _batch(database, 850, day=0, yield_pct=98)

    assert (await _get(client))["campaigns"] == []


async def test_errors(client: AsyncClient, database: Database) -> None:
    assert (await client.get(URL, params={"product_code": "13"})).status_code == 401

    await _prepare(database, client, {})
    missing = await client.get(URL, params={"product_code": "99"})
    assert missing.status_code == 404
    assert missing.json()["detail"] == "제품을 찾을 수 없습니다 (제품 코드 99)"
    assert (await client.get(URL)).status_code == 422
    assert (await client.get(URL, params={"product_code": ""})).status_code == 422
