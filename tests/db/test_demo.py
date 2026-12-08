"""라이브 시연 API — 1단계(data/dump.sql)가 들어 있는 DB에 851·852를 적재한다.

배치 기록은 data/powder_trace/02·03 SQL, 타정 기록·IPC는 CSV에서 온다.
"""

import asyncio
from collections.abc import Iterator

import pytest
from httpx import AsyncClient

from app import main
from app.agents import Agent, AgentRegistry
from app.api.deps import get_agent_registry
from app.core.config import Settings
from app.db import Database
from app.main import app
from app.repositories.demo_repository import DemoRepository
from app.schemas.capa_agent import ActionDraft, EvalDraft, PlanDraft
from app.services import demo_service
from app.services import report_workflow as wf
from app.services.capa_agent_service import capa_runs
from app.services.demo_service import insert_csv_records
from app.services.demo_source import read_trace
from app.services.rca_service import rca_runs
from tests.agents.capa.fake_model import ScriptedCapaModel, capa_registry
from tests.db.test_capa import _action, _evaluate, _no_search, _plan
from tests.db.test_rca import (
    _fake_rca_graph,
    _paused_rca_graph,
    rca_registry,  # noqa: F401 (fixture)
)
from tests.db.test_seed import (  # noqa: F401 (fixture)
    SeedDb,
    _load,
    _login,
    _ok,
    seed_database,
    seed_db,
)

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


async def test_loaded_batches_follow_sql_and_csv(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """API의 CSV 변환(demo_source)은 1단계 dump.sql의 CSV 변환과 같은 값이다 — 850으로 대조한다."""
    seed_db.load()
    expected = _batch_records(seed_db, "850")
    seed_db.rows(
        "DELETE FROM br_ipc_result WHERE order_id = 4;"
        " DELETE FROM br_tableting_log WHERE order_id = 4"
    )
    trace = read_trace("850", with_trial=False)
    async with seed_database.transaction() as session:
        repo = DemoRepository(session)
        order = await repo.get_order("850")
        assert order is not None and order.order_id == 4
        equipment_id = await repo.get_equipment_id(order.order_id, 3)
        assert equipment_id is not None
        item_ids = await repo.ipc_item_ids()
        await insert_csv_records(repo, order.order_id, 3, equipment_id, trace, item_ids)
    assert _batch_records(seed_db, "850") == expected

    await _login(client, "pro")
    body = await _load(client)
    assert (body["yield_pct"], body["yield_lower_limit"]) == ("94.002", "95.000")
    assert (body["judgment"], body["notified"]) == ("하한 미달", [7, 8])
    normal = await _load(client, "852")
    assert (normal["judgment"], normal["notified"]) == ("범위 내", [])
    assert normal["incident_id"] is None
    assert seed_db.rows(
        "SELECT o.batch_no,"
        " (SELECT count(*) FROM br_tableting_log l WHERE l.order_id = o.order_id),"
        " (SELECT count(*) FROM br_ipc_result r WHERE r.order_id = o.order_id),"
        " (SELECT count(*) FROM br_step s WHERE s.order_id = o.order_id)"
        " FROM manufacturing_order o WHERE o.batch_no IN ('851', '852') ORDER BY 1"
    ) == [["851", "2359", "3556", "3"], ["852", "2127", "3192", "3"]]


async def test_851_notifies_engineer_and_qa(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load()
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
    seed_db.load()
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
    # 배치 기록 손실로 수율 대사가 맞는다: 투입 100,000 = 양품 94,002 + 깨짐 4,998 + 기타 폐기 1,000
    step_losses = {x["loss_type"]: x["loss_qty"] for x in sections["occurrence"]["step_losses"]}
    assert step_losses == {"깨짐": "4998", "기타 폐기": "1000"}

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
    seed_db.load()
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
    seed_db.load()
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
    seed_db.load()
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """852(98.3%)의 배치 기록 SQL에서 상한을 98%로 낮추면 상한 초과 일탈이다."""
    seed_db.load()
    await _login(client, "pro")
    await _load(client)
    original = demo_service.read_batch_sql
    lowered = (
        "UPDATE mo_step SET yield_upper_limit = 98 WHERE step_no = 3 AND order_id ="
        " (SELECT order_id FROM manufacturing_order WHERE batch_no = '852')"
    )
    monkeypatch.setattr(demo_service, "read_batch_sql", lambda b: [*original(b), lowered])
    body = await _load(client, "852")
    assert (body["judgment"], body["notified"]) == ("상한 초과", [7, 8])
    alert = (await client.get("/api/v1/notifications")).json()["items"][0]
    assert alert["summary"] == "타정 수율 98.300, 상한 98.000 위"


async def test_load_rejections(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load()
    assert (await client.post(f"{URL}/851")).status_code == 401
    await _login(client, "qa")
    for batch_no in ("850", "717", "999"):
        assert (await client.post(f"{URL}/{batch_no}")).status_code == 404
    assert (await client.post(f"{URL}/852")).status_code == 409  # 851이 먼저
    await _load(client)
    again = await client.post(f"{URL}/851")
    assert again.status_code == 409
    assert "이미 적재" in again.json()["detail"]


@pytest.fixture
def demo_registry() -> Iterator[AgentRegistry]:
    """대본 RCA + 대본 LLM으로 도는 실제 CAPA 그래프."""
    registry = capa_registry(
        ScriptedCapaModel(
            {ActionDraft: _action, PlanDraft: _plan, EvalDraft: _evaluate}, _no_search
        )
    )
    registry.register("rca", Agent(description="fake", graph_like=_fake_rca_graph(), chat=False))
    app.dependency_overrides[get_agent_registry] = lambda: registry
    yield registry
    app.dependency_overrides.pop(get_agent_registry, None)


async def _approve_capa(client: AsyncClient, db: SeedDb) -> tuple[int, int]:
    """851 적재 → RCA → CAPA 보고서 승인까지. (사건 ID, RCA ID). 품질 담당자로 끝난다."""
    incident_id, rca_id = await _write_capa(client, db)
    approved = await _ok(client, "POST", f"/capa/{incident_id}/approve")
    assert approved["status"] == wf.CAPA_RUNNING
    return incident_id, rca_id


async def _write_capa(client: AsyncClient, db: SeedDb) -> tuple[int, int]:
    """851 적재 → RCA 승인 → CAPA 보고서 초안까지."""
    await _login(client, "pro")
    incident_id = (await _load(client))["incident_id"]
    rca = f"/rca/{incident_id}/report"
    await _ok(client, "POST", f"/incidents/{incident_id}/approve")
    await rca_runs.wait(incident_id)
    await _ok(client, "POST", f"{rca}/submit")

    await _login(client, "qa")
    assert (await _ok(client, "POST", f"{rca}/approve"))["status"] == wf.CAPA_WRITING
    [[rca_id]] = db.rows(f"SELECT rca_id FROM rca_report WHERE incident_id = {incident_id}")
    await capa_runs.wait(int(rca_id))
    return incident_id, int(rca_id)


async def _close_851(client: AsyncClient, db: SeedDb) -> None:
    """851 적재부터 사건 종결까지 시연 순서대로. API만 쓴다."""
    incident_id, rca_id = await _approve_capa(client, db)
    capa = f"/capa/{incident_id}"

    # 조치 후 배치 852는 CAPA 보고서 승인이 자동으로 넣는다
    assert (await client.post(f"{URL}/852")).status_code == 409
    for code in ("CA", "PA"):
        await _ok(client, "POST", f"/demo/batches/851/actions/{code}")
    await capa_runs.wait(rca_id)

    review = await _ok(client, "GET", f"{capa}/effectiveness")
    after = [p["batch_no"] for p in review["yield_chart"] if p["phase"] == "조치 후"]
    assert after == ["852"]
    # 수율 판정은 깨짐 비율(깨짐 / 투입)도 본다: 851 4998/100000, 852 700/100000
    chipped = db.rows(
        "SELECT DISTINCT eval_batches -> 0 ->> 'chipped_pct' FROM capa_action_revision "
        f"WHERE rca_id = {rca_id} AND eval_batches IS NOT NULL"
    )
    assert chipped == [["0.7"]]
    assert (review["status"], review["can_approve"]) == (wf.CAPA_RUNNING, True)
    assert review["missing_fields"] == ["review_opinion"]  # 나머지는 Agent 초안
    await _ok(client, "PATCH", f"{capa}/effectiveness", {"review_opinion": "재발 없음"})
    review = await _ok(client, "POST", f"{capa}/effectiveness/approve")
    assert review["status"] == wf.COMPLETION_WRITING
    completion = f"/completion/{incident_id}"
    await _ok(client, "PATCH", completion, {
        "final_disposition": "출하 승인", "qa_review_comment": "CAPA 유효"
    })  # fmt: skip
    closing = await _ok(client, "GET", completion)
    assert [x["loss_type"] for x in closing["sections"]["yield_detail"]["step_losses"]] == [
        "깨짐",
        "기타 폐기",
    ]
    assert (await _ok(client, "POST", f"{completion}/approve"))["status"] == wf.CLOSED


async def test_rehearse_whole_scenario_twice(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    """적재 → 종결 → 삭제를 두 번. 지우면 적재 전과 같다."""
    seed_db.load()
    before = _all_rows(seed_db)
    for _ in range(2):
        await _close_851(client, seed_db)
        response = await client.delete(f"{URL}/851")
        assert response.status_code == 200, response.text
        assert {
            "incident_report",
            "rca_report",
            "capa_plan",
            "capa_action",
            "capa_eval_batch",
            "capa_effectiveness_review",
            "completion_report",
            "notification",
        } <= response.json()["deleted"].keys()
        assert _all_rows(seed_db) == before


async def test_perform_actions_starts_the_evaluation_after_both_types(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    seed_db.load()
    incident_id, rca_id = await _approve_capa(client, seed_db)
    effectiveness = f"/capa/{incident_id}/effectiveness"
    # CAPA 보고서 승인이 넣은 조치 후 배치 852를 지워 조치 후 배치가 없는 경우를 본다
    assert (await client.delete(f"{URL}/852")).status_code == 200

    body = await _ok(client, "POST", "/demo/batches/851/actions/CA")
    assert (body["incident_id"], body["action_type"]) == (incident_id, "CA")
    assert body["actions"] and all(a.startswith("CA-") for a in body["actions"])
    assert body["pending_actions"] and all(a.startswith("PA-") for a in body["pending_actions"])
    assert body["evaluation_started"] is False
    view = await _ok(client, "GET", effectiveness)
    assert view["pending_actions"] == body["pending_actions"]
    restart = await client.post(f"/api/v1/capa/{incident_id}")
    assert (restart.status_code, restart.json()["code"]) == (409, "capa_actions_pending")
    assert (await client.post(f"{URL}/851/actions/CA")).status_code == 409  # 이미 수행

    body = await _ok(client, "POST", "/demo/batches/851/actions/PA")
    assert (body["pending_actions"], body["evaluation_started"]) == ([], True)
    await capa_runs.wait(rca_id)

    actions = (await _ok(client, "GET", f"/capa/{incident_id}/actions"))["items"]
    for action in actions:
        assert (action["status"], len(action["execution_evidence"])) == ("완료", 1)
        assert action["actual_done_date"] is not None
    view = await _ok(client, "GET", effectiveness)
    assert (view["status"], view["actions_done"]) == (wf.CAPA_RUNNING, True)
    # 852를 적재하지 않아 조치 후 배치가 없다 → 판단을 미룬다
    assert view["review"]["overall_judgment"] == "추가 관찰"
    notices = (await client.get("/api/v1/notifications")).json()["items"]
    assert [(n["notification_type"], n["target"]["report"]) for n in notices[:2]] == [
        ("유효성 평가", "effectiveness"),
        ("CAPA 수행 완료", "capa"),
    ]


async def test_perform_actions_errors(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    seed_db.load()
    assert (await client.post(f"{URL}/851/actions/CA")).status_code == 401

    await _login(client, "qa")
    for batch_no in ("850", "851"):  # 시연 배치가 아님, 적재 전
        assert (await client.post(f"{URL}/{batch_no}/actions/CA")).status_code == 404
    assert (await client.post(f"{URL}/851/actions/XA")).status_code == 422

    await _write_capa(client, seed_db)
    conflict = await client.post(f"{URL}/851/actions/CA")  # CAPA 보고서 승인 전
    assert conflict.status_code == 409, conflict.text
    assert wf.CAPA_WRITING in conflict.json()["detail"]
    await _load(client, "852")
    missing = await client.post(f"{URL}/852/actions/CA")  # 정상 배치라 CAPA가 없다
    assert missing.status_code == 404, missing.text


async def test_delete_stops_running_rca(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load()
    before = _all_rows(seed_db)
    registry = AgentRegistry()
    registry.register(
        "rca",
        Agent(
            description="paused",
            graph_like=_paused_rca_graph([asyncio.Event(), asyncio.Event()]),
            chat=False,
        ),
    )
    app.dependency_overrides[get_agent_registry] = lambda: registry
    try:
        await _login(client, "pro")
        incident_id = (await _load(client))["incident_id"]
        await _ok(client, "POST", f"/incidents/{incident_id}/approve")
        assert [t for t in asyncio.all_tasks() if t.get_name() == f"rca:{incident_id}"]

        assert (await client.delete(f"{URL}/851")).status_code == 200
        assert not [t for t in asyncio.all_tasks() if t.get_name() == f"rca:{incident_id}"]
        assert _all_rows(seed_db) == before
        assert (await client.get(f"/api/v1/rca/{incident_id}/events")).status_code == 404
    finally:
        app.dependency_overrides.pop(get_agent_registry, None)


async def test_result_finished_on_another_worker_is_not_saved(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """다른 파드에서 도는 RCA는 취소하지 못하지만, 끝나도 결과가 되살아나지 않는다."""
    seed_db.load()
    before = _all_rows(seed_db)
    gates = [asyncio.Event(), asyncio.Event()]
    registry = AgentRegistry()
    registry.register(
        "rca", Agent(description="paused", graph_like=_paused_rca_graph(gates), chat=False)
    )
    app.dependency_overrides[get_agent_registry] = lambda: registry

    async def other_worker(key: int) -> None:
        return None

    monkeypatch.setattr(rca_runs, "cancel", other_worker)
    try:
        await _login(client, "pro")
        incident_id = (await _load(client))["incident_id"]
        await _ok(client, "POST", f"/incidents/{incident_id}/approve")
        assert (await client.delete(f"{URL}/851")).status_code == 200
        for gate in gates:
            gate.set()
        await rca_runs.wait(incident_id)
        assert _all_rows(seed_db) == before
    finally:
        app.dependency_overrides.pop(get_agent_registry, None)


@pytest.mark.parametrize(("env", "exposed"), [("local", True), ("dev", True), ("prod", False)])
async def test_demo_routes_are_hidden_in_prod(
    monkeypatch: pytest.MonkeyPatch, env: str, exposed: bool
) -> None:
    monkeypatch.setattr(
        main, "get_settings", lambda: Settings(APP_ENV=env, SESSION_SECRET="x" * 32)
    )
    paths = main.create_app().openapi()["paths"]
    assert ("/api/v1/demo/batches/{batch_no}" in paths) is exposed
    assert ("/api/v1/demo/batches/{batch_no}/actions/{action_type}" in paths) is exposed
