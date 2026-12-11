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


async def _get(
    client: AsyncClient, product_code: str = "13", url: str = URL, **params: Any
) -> dict[str, Any]:
    response = await client.get(url, params={"product_code": product_code, **params})
    assert response.status_code == 200, response.text
    return response.json()


def _numbers(body: dict[str, Any]) -> list[tuple[str, list[str]]]:
    return [(c["campaign_no"], [b["batch_no"] for b in c["batches"]]) for c in body["campaigns"]]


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

    assert _numbers(await _get(client)) == [("C-1", ["10"]), ("C-3", ["12"])]
    # 같은 캠페인이라도 요청한 제품의 배치만
    assert _numbers(await _get(client, "17")) == [("C-1", ["13"])]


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


HISTORY_URL = "/api/v1/campaigns/history"


async def _history(client: AsyncClient, **params: Any) -> dict[str, Any]:
    return await _get(client, url=HISTORY_URL, **params)


async def test_history_finished_batches_of_all_campaigns(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database, client, {1: "운영 중", 2: "종료", 3: "종료", 4: "운영 중"})
    await _batch(database, 10, campaign_id=1, day=0, yield_pct=98)  # 운영 중도 완료 배치는 나옴
    await _batch(database, 11, campaign_id=1, day=1)  # 진행 중 → 빠짐
    await _batch(database, 12, campaign_id=1)  # 예정 → 완료 배치 뒤에 `예정`으로
    await _batch(database, 20, campaign_id=2, day=-30, yield_pct=98)
    await _batch(database, 21, campaign_id=2, day=-29, yield_pct=94, incidents=(CLOSED,))
    await _batch(database, 22, campaign_id=2, day=-28)  # 완료 전 → 빠짐
    await _batch(database, 31, campaign_id=3, day=-11, yield_pct=93, incidents=(CAPA_RUNNING,))
    await _batch(database, 30, campaign_id=3, day=-10, yield_pct=99)
    await _batch(database, 40, campaign_id=3, ps_id=2, day=-10, yield_pct=99)  # 다른 제품
    await _batch(database, 41, campaign_id=4)  # 완료 배치 없는 캠페인의 예정 → 캠페인째 빠짐

    body = await _history(client)

    # 최근 캠페인부터, 기간은 가장 최근 완료일(배치 10, 운영 중 캠페인)부터 91일
    assert _numbers(body) == [
        ("C-1", ["10", "12"]),
        ("C-3", ["31", "30"]),
        ("C-2", ["20", "21"]),
    ]
    assert (body["date_from"], body["date_to"], body["batch_count"]) == (
        "2026-08-25",
        "2026-11-24",
        5,
    )
    # 운영 중 그래프와 같은 상태 규칙: 열린 사건 → 조치 필요, 사건이 모두 완료 → 종결
    states = {b["batch_no"]: b["state"] for c in body["campaigns"] for b in c["batches"]}
    assert states == {
        "10": "정상",
        "12": "예정",
        "20": "정상",
        "21": "종결",
        "30": "정상",
        "31": "조치 필요",
    }
    # 예정 배치는 완료 일시·수율 없이, 완료 배치 수에는 들지 않는다
    active = body["campaigns"][0]
    assert (active["batch_count"], active["planned_count"]) == (1, 1)
    planned = active["batches"][1]
    assert (planned["work_end"], planned["yield_pct"], planned["incident_id"]) == (None, None, None)
    assert [c["status"] for c in body["campaigns"]] == ["운영 중", "종료", "종료"]
    # 카드에는 하한선 하나, 배치에는 번호·완료일·그때 수율·기준·상태·사건
    closed = body["campaigns"][2]
    assert closed == {
        "campaign_id": 2,
        "campaign_no": "C-2",
        "status": "종료",
        "yield_lower_limit": "95.000",
        "batch_count": 2,
        "planned_count": 0,
        "batches": [
            {
                "order_id": 20,
                "batch_no": "20",
                "work_end": "2026-10-25T14:54:00+09:00",
                "yield_pct": "98.000",
                "yield_lower_limit": "95.000",
                "yield_upper_limit": "100.000",
                "state": "정상",
                "incident_id": None,
            },
            {
                "order_id": 21,
                "batch_no": "21",
                "work_end": "2026-10-26T14:54:00+09:00",
                "yield_pct": "94.000",
                "yield_lower_limit": "95.000",
                "yield_upper_limit": "100.000",
                "state": "종결",
                "incident_id": 1,
            },
        ],
    }


async def test_history_period_counts_back_from_latest_batch(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database, client, {1: "종료", 2: "종료"})
    # T0 = 2026-11-24. 오늘이 아니라 마지막 완료일(T0 - 2000일)이 기준이다
    for order_id, campaign_id, day in (
        (1, 1, -2000 - 400),
        (2, 1, -2000 - 120),
        (3, 2, -2000 - 10),
        (4, 2, -2000),
    ):
        await _batch(database, order_id, campaign_id=campaign_id, day=day, yield_pct=98)

    assert _numbers(await _history(client, period="3m")) == [("C-2", ["3", "4"])]
    # 배치 2만 6달 안이어도 캠페인 C-1은 배치 1까지 전부 나온다
    both = [("C-2", ["3", "4"]), ("C-1", ["1", "2"])]
    assert _numbers(six := await _history(client, period="6m")) == both
    assert six["batch_count"] == 4
    assert _numbers(await _history(client, period="1y")) == both
    everything = await _history(client, period="all")
    assert _numbers(everything) == both
    assert (everything["date_from"], everything["date_to"]) == (None, None)


async def test_history_custom_range_overrides_period(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database, client, {1: "종료", 2: "종료"})
    # 끝 = 시작 + 6시간, 같은 날. C-1 = 배치 1·2 (하한 95 → 97), C-2 = 배치 3
    for order_id, campaign_id, day, lower in ((1, 1, -400, 95), (2, 1, -100, 97), (3, 2, -10, 95)):
        await _batch(
            database, order_id, campaign_id=campaign_id, day=day, yield_pct=98, lower=lower
        )

    body = await _history(client, period="3m", date_from="2025-10-20", date_to="2025-10-20")
    assert _numbers(body) == [("C-1", ["1", "2"])]  # 배치 1만 걸쳐도 캠페인 전체, 양끝 포함
    assert (body["date_from"], body["date_to"], body["batch_count"]) == (
        "2025-10-20",
        "2025-10-20",
        2,
    )
    # 하한선은 범위와 관계없이 캠페인의 가장 최근 배치 기준
    assert body["campaigns"][0]["yield_lower_limit"] == "97.000"
    # 한쪽만 주면 다른 쪽은 열려 있다
    assert _numbers(await _history(client, date_to="2026-08-16")) == [("C-1", ["1", "2"])]
    assert _numbers(await _history(client, date_from="2026-08-16")) == [
        ("C-2", ["3"]),
        ("C-1", ["1", "2"]),
    ]
    assert _numbers(await _history(client, date_from="2026-08-17")) == [("C-2", ["3"])]


async def test_history_empty_and_errors(client: AsyncClient, database: Database) -> None:
    assert (await client.get(HISTORY_URL, params={"product_code": "13"})).status_code == 401

    await _prepare(database, client, {1: "운영 중"})
    await _batch(database, 1, day=0)  # 완료 배치 없음
    empty = await _history(client)
    assert (empty["campaigns"], empty["batch_count"], empty["date_from"]) == ([], 0, None)

    missing = await client.get(HISTORY_URL, params={"product_code": "99"})
    assert missing.status_code == 404
    reversed_range = await client.get(
        HISTORY_URL,
        params={"product_code": "13", "date_from": "2026-02-01", "date_to": "2026-01-01"},
    )
    assert reversed_range.status_code == 422
    assert reversed_range.json()["detail"] == "시작일이 종료일보다 늦습니다"
    bad_period = await client.get(HISTORY_URL, params={"product_code": "13", "period": "2y"})
    assert bad_period.status_code == 422
