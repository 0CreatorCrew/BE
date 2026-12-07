"""라이브 시연 API — 1단계 시연 데이터가 들어 있는 DB에 851·852를 적재한다."""

import pytest
from httpx import AsyncClient

from app import main
from app.core.config import Settings
from app.db import Database
from app.services import report_workflow as wf
from app.services.rca_service import rca_runs
from tests.db.test_rca import rca_registry  # noqa: F401 (fixture)
from tests.db.test_seed import SeedDb, _login, _ok, seed_database, seed_db  # noqa: F401 (fixture)

pytestmark = pytest.mark.anyio

URL = "/api/v1/demo/batches"

SNAPSHOT_TABLES = {
    "manufacturing_order": "",
    "mo_step": "",
    "batch_record": "record_id",
    "br_step": "",
    "br_step_equipment": "",
    "br_step_loss": "",
    "br_tableting_log": "",
    "br_tableting_summary": "",
    "br_ipc_result": "",
}
"""배치 기록 표 → 비교에서 뺄 열 (order_id는 항상 뺀다)."""


def _batch_records(db: SeedDb, batch_no: str) -> dict[str, list[list[str]]]:
    """배치 하나의 기록 전부 (ID를 뺀 값)."""
    tables = {
        table: db.rows(
            f"SELECT j FROM (SELECT (to_jsonb(t) - 'order_id' - '{skip}')::text j FROM {table} t"
            f" JOIN manufacturing_order o ON o.order_id = t.order_id"
            f" WHERE o.batch_no = '{batch_no}') x ORDER BY j"
        )
        for table, skip in SNAPSHOT_TABLES.items()
    }
    tables["br_material_usage"] = db.rows(
        "SELECT u.material_lot_no, u.material_id FROM br_material_usage u"
        " JOIN batch_record USING (record_id) JOIN manufacturing_order o USING (order_id)"
        f" WHERE o.batch_no = '{batch_no}'"
    )
    return tables


async def _load(client: AsyncClient, batch_no: str = "851") -> dict:
    response = await client.post(f"{URL}/{batch_no}")
    assert response.status_code == 201, response.text
    return response.json()


async def test_loaded_batches_equal_dump_sql(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """API로 넣은 851·852의 배치 기록이 dump.sql로 넣은 것과 한 칸도 다르지 않다."""
    seed_db.load(1, 2, 3)
    expected = {b: _batch_records(seed_db, b) for b in ("851", "852")}
    assert all(rows for tables in expected.values() for rows in tables.values())

    seed_db.rows("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    await seed_database.disconnect()
    seed_database.connect(seed_db.url)
    seed_db.load(1)
    await _login(client, "pro")
    body = await _load(client)
    assert (body["yield_pct"], body["yield_lower_limit"]) == ("94.002", "95.0")
    assert (body["judgment"], body["notified"]) == ("하한 미달", [7, 8])
    normal = await _load(client, "852")
    assert (normal["judgment"], normal["notified"]) == ("범위 내", [])
    assert normal["incident_id"] is None
    for batch_no, tables in expected.items():
        actual = _batch_records(seed_db, batch_no)
        for table, rows in tables.items():
            assert actual[table] == rows, (batch_no, table)
    seed_db.load(2, 3)  # dump.sql의 대조 검사도 통과한다


async def test_851_notifies_engineer_and_qa(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load(1)
    await _login(client, "pro")
    await _load(client)
    for login_id in ("pro", "qa"):
        await _login(client, login_id)
        body = (await client.get("/api/v1/notifications")).json()
        assert body["unread_count"] == 1
        alert = body["items"][0]
        assert alert["title"] == "수율 일탈, Batch 851"
        assert alert["summary"] == "타정 수율 94.002, 하한 95.000 아래"
        assert alert["yield_detail"]["shortfall"] == "0.998"


async def test_851_draft_is_complete_and_approvable(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    rca_registry: None,  # noqa: F811
) -> None:
    seed_db.load(1)
    await _login(client, "pro")
    incident_id = (await _load(client))["incident_id"]
    alert = (await client.get("/api/v1/notifications")).json()["items"][0]
    assert alert["target"]["incident_id"] == incident_id

    report = await _ok(client, "GET", f"/incidents/{incident_id}/report")
    assert report["missing_fields"] == []
    assert report["can_approve"] is True
    sections = report["sections"]
    assert {name: s["filled"] for name, s in sections.items()} == dict.fromkeys(sections, True)
    basic = sections["basic"]
    assert (basic["batch_no"], basic["process_name"]) == ("851", "타정")
    assert (basic["reporter"]["person_name"], basic["department"]) == ("김민준", "타정 공정팀")
    assert basic["equipment_name"]
    assert sections["yield_basis"]["judgment"] == "하한 미달"
    assert sections["occurrence"]["compare_batch_count"] == 1

    await _ok(client, "POST", f"/incidents/{incident_id}/approve")
    await rca_runs.wait(incident_id)
    report = await _ok(client, "GET", f"/rca/{incident_id}/report")
    assert report["status"] == wf.RCA_WRITING


def _all_rows(db: SeedDb) -> dict[str, list[str]]:
    """모든 표의 내용 지문."""
    tables = db.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")
    return {
        table: db.rows(
            f"SELECT count(*), md5(string_agg(t::text, '|' ORDER BY t::text)) FROM {table} t"
        )[0]
        for [table] in tables
    }


async def test_load_and_delete_repeatedly(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """몇 번을 적재하고 지워도 DB 내용이 적재 전과 한 줄도 다르지 않다."""
    seed_db.load(1)
    await _login(client, "pro")
    before = _all_rows(seed_db)
    incident_ids = set()
    for _ in range(3):
        incident_ids.add((await _load(client))["incident_id"])
        await _load(client, "852")
        notices = (await client.get("/api/v1/notifications")).json()
        assert notices["unread_count"] == 1
        response = await client.delete(f"{URL}/851")
        assert response.status_code == 200, response.text
        assert response.json()["batch_nos"] == ["851", "852"]
        assert response.json()["deleted"]["manufacturing_order"] == 2
        assert _all_rows(seed_db) == before
    assert len(incident_ids) == 3  # 매번 새 사건


async def test_delete_only_852(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load(1)
    await _login(client, "pro")
    await _load(client)
    before = _all_rows(seed_db)
    await _load(client, "852")
    assert (await client.delete(f"{URL}/852")).json()["batch_nos"] == ["852"]
    assert _all_rows(seed_db) == before


async def test_delete_rejections(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load(1)
    assert (await client.delete(f"{URL}/851")).status_code == 401
    await _login(client, "qa")
    before = _all_rows(seed_db)
    for batch_no in ("716", "717", "850", "851"):  # 851은 아직 적재 전
        assert (await client.delete(f"{URL}/{batch_no}")).status_code == 404
    assert _all_rows(seed_db) == before


async def test_yield_above_upper_limit_is_deviation(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """852(98.3%)의 상한을 98%로 낮추면 상한 초과 일탈이다."""
    seed_db.load(1)
    await _login(client, "pro")
    await _load(client)
    seed_db.rows(
        "UPDATE mo_step SET yield_upper_limit = 98 WHERE order_id ="
        " (SELECT order_id FROM manufacturing_order WHERE batch_no = '850')"
    )
    body = await _load(client, "852")
    assert (body["judgment"], body["notified"]) == ("상한 초과", [7, 8])
    alert = (await client.get("/api/v1/notifications")).json()["items"][0]
    assert alert["summary"] == "타정 수율 98.300, 상한 98.000 위"


async def test_load_rejections(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load(1)
    assert (await client.post(f"{URL}/851")).status_code == 401
    await _login(client, "qa")
    for batch_no in ("850", "717", "999"):
        assert (await client.post(f"{URL}/{batch_no}")).status_code == 404
    assert (await client.post(f"{URL}/852")).status_code == 409  # 851이 먼저
    await _load(client)
    again = await client.post(f"{URL}/851")
    assert again.status_code == 409
    assert "이미 적재" in again.json()["detail"]


@pytest.mark.parametrize(("env", "exposed"), [("local", True), ("dev", True), ("prod", False)])
async def test_demo_routes_are_hidden_in_prod(
    monkeypatch: pytest.MonkeyPatch, env: str, exposed: bool
) -> None:
    monkeypatch.setattr(
        main, "get_settings", lambda: Settings(APP_ENV=env, SESSION_SECRET="x" * 32)
    )
    paths = main.create_app().openapi()["paths"]
    assert ("/api/v1/demo/batches/{batch_no}" in paths) is exposed
