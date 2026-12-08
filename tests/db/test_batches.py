"""배치 카드 API — 실제 PostgreSQL 18 (testcontainers)."""

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import insert

from app.db import Database
from app.models import (
    BatchRecord,
    BrMaterialUsage,
    BrStep,
    BrStepEquipment,
    BrTabletingSummary,
    Campaign,
    Equipment,
    IncidentReport,
    ManufacturingOrder,
    Material,
    MaterialLot,
    MoStep,
    Process,
    Product,
    ProductStandard,
)
from app.services.report_workflow import CAPA_RUNNING, CLOSED
from tests.db.accounts import add_accounts, login

pytestmark = pytest.mark.anyio

USER = 1
PROCESSES = {1: "칭량", 2: "혼합", 3: "타정", 4: "코팅", 5: "포장"}
TABLETING = 3
API, OTHER_API, EXCIPIENT = 1, 2, 3
T0 = datetime(2021, 1, 1, 8, 0)


@pytest.fixture(autouse=True)
async def _master(client: AsyncClient, database: Database) -> None:
    product = {"dosage_form": "정제", "description": "-"}
    standard = {
        "indications": "-",
        "dosage_admin": "-",
        "standard_batch_size": 1920000,
        "batch_size_unit": "정",
        "written_date": date(2020, 1, 1),
    }
    lots = [("205", API), ("206", API), ("205", OTHER_API), ("E1", EXCIPIENT)]
    rows: list[tuple[type, list[dict[str, Any]]]] = [
        (
            Product,
            [
                {"product_id": i, "product_code": c, "product_name": f"제품 {c}", **product}
                for i, c in ((1, "13"), (2, "17"))
            ],
        ),
        (ProductStandard, [{"ps_id": i, "product_id": i, **standard} for i in (1, 2)]),
        (Process, [{"process_id": i, "process_name": n} for i, n in PROCESSES.items()]),
        (Campaign, [{"campaign_id": 1, "campaign_no": "C-1"}]),
        (Equipment, [{"equipment_id": 1, "equipment_name": "타정기 2"}]),
        (
            Material,
            [
                {"material_id": i, "material_name": f"원료 {i}", "is_active_ingredient": active}
                for i, active in ((API, True), (OTHER_API, True), (EXCIPIENT, False))
            ],
        ),
        (MaterialLot, [{"material_lot_no": n, "material_id": m} for n, m in lots]),
    ]
    async with database.transaction() as session:
        for model, values in rows:
            await session.execute(insert(model.__table__), values)
    await add_accounts(database, USER)
    await login(client, USER)


async def _batch(
    db: Database,
    order_id: int,
    *,
    ps_id: int = 1,
    done: int = 3,
    running: int | None = None,
    yield_pct: float | None = 99.0,
    good: int | None = None,
    upper: float | None = None,
    incidents: tuple[str, ...] = (),
    lots: tuple[tuple[str, int], ...] = (("205", API),),
    summary: dict[str, Any] | None = None,
) -> None:
    """배치 하나. 공정 5개 중 `done`번까지 끝났고 `running`번을 하고 있다. 수율은 타정에만."""
    start = T0 + timedelta(days=order_id % 100)
    async with db.transaction() as session:
        session.add(
            ManufacturingOrder(
                order_id=order_id,
                ps_id=ps_id,
                batch_no=str(order_id),
                batch_size=1920000,
                batch_size_unit="정",
                campaign_id=1,
            )
        )
        await session.flush()
        session.add(BatchRecord(record_id=order_id, order_id=order_id))
        for no in PROCESSES:
            session.add(
                MoStep(
                    order_id=order_id,
                    step_no=no,
                    process_id=no,
                    yield_lower_limit=97.684,
                    yield_upper_limit=upper,
                )
            )
        await session.flush()
        for no in PROCESSES:
            if no > done and no != running:
                continue
            is_tableting = no == TABLETING
            session.add(
                BrStep(
                    order_id=order_id,
                    step_no=no,
                    work_start=start + timedelta(hours=no),
                    work_end=start + timedelta(hours=no + 1) if no <= done else None,
                    yield_pct=yield_pct if is_tableting and no <= done else None,
                    actual_output=good if is_tableting else None,
                    yield_basis_qty=1920000 if is_tableting else None,
                    yield_basis_unit="정" if is_tableting else None,
                )
            )
        for lot, material in lots:
            session.add(
                BrMaterialUsage(record_id=order_id, material_lot_no=lot, material_id=material)
            )
        await session.flush()
        if done >= TABLETING:
            key = {"order_id": order_id, "step_no": TABLETING}
            session.add(BrStepEquipment(**key, equipment_id=1))
            if summary is not None:
                session.add(BrTabletingSummary(**key, **summary))
        for n, status in enumerate(incidents):
            session.add(
                IncidentReport(
                    order_id=order_id,
                    step_no=TABLETING,
                    incident_no=f"INC-{order_id}-{n}",
                    incident_type="수율 이상" if n else "수율 일탈",
                    occurred_from=T0,
                    discovered_at=T0,
                    compare_batch_count=1,
                    process_boundary="-",
                    yield_lower_limit=97.684,
                    occurrence_detail="-",
                    status=status,
                )
            )
            await session.flush()


async def _card(client: AsyncClient, batch_no: int) -> dict[str, Any]:
    response = await client.get(f"/api/v1/batches/{batch_no}/card")
    assert response.status_code == 200, response.text
    return response.json()


def _states(card: dict[str, Any]) -> list[tuple[str, str, bool, bool]]:
    return [(s["process_name"], s["state"], s["on_hold"], s["is_current"]) for s in card["steps"]]


async def test_deviated_batch_card(client: AsyncClient, database: Database) -> None:
    await _batch(database, 851, yield_pct=96.506, good=1852915, incidents=(CAPA_RUNNING,))

    card = await _card(client, 851)

    assert (card["batch_no"], card["product_code"]) == ("851", "13")
    assert card["incident"] == {
        "incident_id": 1,
        "incident_no": "INC-851-0",
        "incident_type": "수율 일탈",
        "type_label": "수율 일탈",
        "status": CAPA_RUNNING,
    }
    assert _states(card) == [
        ("칭량", "완료", False, False),
        ("혼합", "완료", False, False),
        ("타정", "진행 중", False, True),
        ("코팅", "수행 전", True, False),
        ("포장", "수행 전", False, False),
    ]
    assert card["steps"][2]["judgment"] == "하한 미달"
    assert card["steps"][3]["judgment"] == "판정 대기"
    start = T0 + timedelta(days=51)
    assert card["current"] == {
        "step_no": 3,
        "process_name": "타정",
        "yield_pct": "96.506",
        "yield_lower_limit": "97.684",
        "yield_upper_limit": None,
        "judgment": "하한 미달",
        "shortfall_pct": "1.178",
        "excess_pct": None,
        "min_good_qty": 1875533,
        "good_qty": 1852915,
        "short_qty": 22618,
        "qty_unit": "정",
        "equipment": ["타정기 2"],
        "material_lots": ["205"],
        "work_start": f"{(start + timedelta(hours=3)).isoformat()}+09:00",
        "work_end": f"{(start + timedelta(hours=4)).isoformat()}+09:00",
    }
    # 같은 로트를 쓴 다른 배치가 없다
    assert card["lot_comparison"] == {"material_lots": ["205"], "batch_nos": [], "rows": []}


async def test_running_process_is_current(client: AsyncClient, database: Database) -> None:
    await _batch(database, 852, done=3, running=4)

    card = await _card(client, 852)

    assert [s[1] for s in _states(card)] == ["완료", "완료", "완료", "진행 중", "수행 전"]
    assert card["incident"] is None
    current = card["current"]
    assert (current["process_name"], current["yield_pct"]) == ("코팅", None)
    assert current["judgment"] == "판정 대기"
    assert (current["min_good_qty"], current["short_qty"], current["equipment"]) == (None, None, [])


async def test_finished_batch_shows_yield_process(client: AsyncClient, database: Database) -> None:
    """종결된 사건은 공정을 막지 않고, 배지에는 남는다."""
    await _batch(database, 850, done=5, yield_pct=96, incidents=(CLOSED,))

    card = await _card(client, 850)

    assert {s[1] for s in _states(card)} == {"완료"}
    assert not any(s["on_hold"] for s in card["steps"])
    assert card["current"]["process_name"] == "타정"
    assert card["incident"]["status"] == CLOSED


async def test_above_upper_limit(client: AsyncClient, database: Database) -> None:
    await _batch(database, 850, yield_pct=100.5, good=1929600, upper=100)

    current = (await _card(client, 850))["current"]

    assert (current["judgment"], current["excess_pct"]) == ("상한 초과", "0.500")
    assert (current["shortfall_pct"], current["short_qty"]) == (None, 0)


async def test_batch_not_started(client: AsyncClient, database: Database) -> None:
    await _batch(database, 855, done=0)

    card = await _card(client, 855)

    assert {s[1] for s in _states(card)} == {"수행 전"}
    assert (card["current"], card["lot_comparison"]) == (None, None)


async def test_open_incident_comes_before_closed(client: AsyncClient, database: Database) -> None:
    await _batch(database, 851, yield_pct=96, incidents=(CLOSED, CAPA_RUNNING, CLOSED))

    card = await _card(client, 851)

    assert (card["incident"]["incident_id"], card["incident"]["type_label"]) == (2, "이상 추세")
    assert len(card["steps"]) == 5
    assert card["steps"][2]["state"] == "진행 중"


async def test_average_of_same_lot_batches(client: AsyncClient, database: Database) -> None:
    both = (("205", API), ("E1", EXCIPIENT))
    await _batch(
        database,
        851,
        yield_pct=96.5,
        lots=both,
        summary={"setup_duration_min": 212, "ejection_max": 288},
    )
    # 평균에 들어가는 배치. 작업 시작순으로 나온다
    await _batch(database, 853, yield_pct=99, summary={"setup_duration_min": 80})
    await _batch(database, 850, yield_pct=98, summary={"setup_duration_min": 70})
    await _batch(database, 852, yield_pct=97)  # 타정 요약이 없다
    # 들어가지 않는 배치: 다른 로트, 번호만 같은 다른 원료, 부형제만 같음, 다른 제품, 수율 기록 전
    await _batch(database, 860, yield_pct=50, lots=(("206", API),))
    await _batch(database, 861, yield_pct=50, lots=(("205", OTHER_API),))
    await _batch(database, 862, yield_pct=50, lots=(("E1", EXCIPIENT),))
    await _batch(database, 863, yield_pct=50, ps_id=2)
    await _batch(database, 864, done=2, running=3)

    comparison = (await _card(client, 851))["lot_comparison"]

    assert comparison["material_lots"] == ["205"]
    assert comparison["batch_nos"] == ["850", "852", "853"]
    rows = {r.pop("variable"): r for r in comparison["rows"]}
    # 아무 배치에도 기록이 없는 항목(셋업 폐기, 시운전 횟수, 타정 속도, 본압축력)은 빠진다
    assert list(rows) == ["yield_pct", "setup_duration_min", "ejection_max"]
    assert rows["yield_pct"] == {
        "label": "타정 수율",
        "unit": "%",
        "value": 96.5,
        "average": 98,
        "diff": -1.5,
        "n_used": 3,
    }
    assert rows["setup_duration_min"] == {
        "label": "셋업 시간",
        "unit": "분",
        "value": 212,
        "average": 75,
        "diff": 137,
        "n_used": 2,
    }
    ejection = rows["ejection_max"]
    assert (ejection["average"], ejection["diff"], ejection["n_used"]) == (None, None, 0)


async def test_batch_sharing_two_lots_counts_once(client: AsyncClient, database: Database) -> None:
    two = (("205", API), ("206", API))
    await _batch(database, 850, yield_pct=98, lots=two)
    await _batch(database, 851, yield_pct=96, lots=two)

    comparison = (await _card(client, 851))["lot_comparison"]

    assert comparison["material_lots"] == ["205", "206"]
    assert comparison["batch_nos"] == ["850"]
    assert comparison["rows"][0]["n_used"] == 1


async def test_batch_without_lot(client: AsyncClient, database: Database) -> None:
    await _batch(database, 850, lots=())
    await _batch(database, 851, lots=())

    card = await _card(client, 851)

    assert card["lot_comparison"] == {"material_lots": [], "batch_nos": [], "rows": []}


async def test_errors(client: AsyncClient) -> None:
    missing = await client.get("/api/v1/batches/999/card")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "배치를 찾을 수 없습니다 (배치 번호 999)"

    await client.post("/api/v1/auth/logout")
    assert (await client.get("/api/v1/batches/999/card")).status_code == 401
