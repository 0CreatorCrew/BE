"""라이브 시연 API — 시연 데이터(dump.sql)가 들어 있는 DB에 851·852를 적재한다."""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient

from app import main
from app.agents import Agent, AgentRegistry
from app.api.deps import get_agent_registry
from app.core.config import Settings
from app.core.timezone import KST, to_naive_kst
from app.db import Database
from app.main import app
from app.repositories.demo_repository import DemoRepository
from app.schemas.capa_agent import ActionDraft, EvalDraft, PlanDraft
from app.services import report_workflow as wf
from app.services.capa_agent_service import capa_runs
from app.services.demo_service import _get_baseline, _insert_batch
from app.services.demo_source import DATE_COLUMNS, DATE_FORMAT, _at, _rows, read_trace
from app.services.rca_service import rca_runs
from tests.agents.capa.fake_model import ScriptedCapaModel, capa_registry
from tests.db import accounts
from tests.db import report_seed as seed
from tests.db.test_capa import _action, _evaluate, _no_search, _plan
from tests.db.test_rca import (
    _fake_rca_graph,
    _paused_rca_graph,
    rca_registry,  # noqa: F401 (fixture)
)
from tests.db.test_seed import (
    DATA,
    SeedDb,
    _load_demo,
    _login,
    _ok,
    seed_database,  # noqa: F401 (fixture)
    seed_db,  # noqa: F401 (fixture)
)

pytestmark = pytest.mark.anyio

URL = "/api/v1/demo/batches"


def _actions_url(incident_id: int) -> str:
    """시연 조치 수행 (사건 단위, CA·PA 한 번에)."""
    return f"/demo/capa/{incident_id}/actions"


CSV_TABLES = {
    "br_tableting_log": "true",
    "br_tableting_summary": "true",
    "br_ipc_result": "true",
    "br_step_loss": "true",
    "br_step_equipment": "true",
    "br_step": "step_no <= 3",
}
"""CSV와 시연 규칙으로 만드는 표 → 비교할 행. 코팅·포장은 시연 배치에는 아직 없다."""

BATCH_TABLES = {
    "manufacturing_order": "true",
    "mo_step": "true",
    "batch_record": "true",
    **CSV_TABLES,
}


def _batch_records(db: SeedDb, order_id: int, tables: dict[str, str]) -> dict[str, list[list[str]]]:
    """배치 하나의 기록 전부 (ID를 뺀 값)."""
    return {
        table: db.rows(
            f"SELECT (to_jsonb(t) - '{{order_id,record_id,batch_no}}'::text[])::text FROM {table} t"
            f" WHERE order_id = {order_id} AND {where} ORDER BY 1"
        )
        for table, where in tables.items()
    }


async def _load(client: AsyncClient, batch_no: str = "851") -> dict:
    return await _load_demo(client, batch_no)


@pytest.mark.parametrize(
    ("batch_no", "code", "with_trial", "tables"),
    [("850", "13", False, BATCH_TABLES), ("717", "17", True, CSV_TABLES)],
)
async def test_api_and_dump_sql_make_the_same_records(
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    batch_no: str,
    code: str,
    with_trial: bool,
    tables: dict[str, str],
) -> None:
    """시연 API가 CSV로 만드는 배치 기록이 dump.sql이 만든 것과 한 칸도 다르지 않다."""
    seed_db.load()
    trace = read_trace(
        batch_no, with_trial=with_trial, path=DATA / "csv" / f"{code}_powder_trace.csv"
    )
    trace = replace(trace, lower_limit=Decimal(95))  # 제품 17의 CSV에는 하한이 없다
    async with seed_database.transaction() as session:
        repo = DemoRepository(session)
        order = await repo.get_order(batch_no)
        assert order is not None
        copied = await _insert_batch(repo, "API", trace, await _get_baseline(repo))
    expected = _batch_records(seed_db, order.order_id, tables)
    actual = _batch_records(seed_db, copied, tables)
    for table, rows in expected.items():
        assert rows, table
        assert actual[table] == rows, table
    lots = "SELECT material_lot_no FROM br_material_usage JOIN batch_record USING (record_id)"
    assert seed_db.rows(f"{lots} WHERE order_id = {copied}") == [["AP13-2611-001"]]


async def test_every_csv_value_is_stored(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """두 CSV의 모든 행·열이 DB에 있다 (dump.sql + 시연 API 851·852)."""
    seed_db.load()
    await _login(client, "pro")
    await _load(client)
    await _load(client, "852")
    stored = {
        json.dumps(json.loads(text), sort_keys=True)
        for [text] in seed_db.rows(
            "SELECT DISTINCT result_text FROM br_ipc_result WHERE result_text IS NOT NULL"
        )
    }
    moved = _load_shifts(seed_db)
    for path in sorted((DATA / "csv").glob("*.csv")):
        rows = [_shift_row(r, moved) for r in _rows(path)]
        assert rows
        missing = [r for r in rows if json.dumps(r, sort_keys=True) not in stored]
        assert missing == [], path.name
    [[samples]] = seed_db.rows("SELECT count(*) FROM br_tableting_log")
    assert int(samples) == 2447 + 2546 + 2437 + 2139 + 2359 + 2127
    # 개방·대기 시간은 분석할 수 있는 숫자로도 있다
    assert seed_db.rows(
        "SELECT o.batch_no, i.item_code, avg(r.measured_value)::numeric(5,1), max(r.measured_value)"
        " FROM br_ipc_result r JOIN ipc_item i USING (ipc_item_id)"
        " JOIN manufacturing_order o USING (order_id)"
        " WHERE i.item_code IN ('powder_container_open', 'powder_container_wait')"
        " AND o.batch_no IN ('850', '851', '852') GROUP BY 1, 2 ORDER BY 1, 2"
    ) == [
        ["850", "powder_container_open", "0.0", "0"],
        ["850", "powder_container_wait", "25.0", "25"],
        ["851", "powder_container_open", "18.2", "59"],
        ["851", "powder_container_wait", "32.6", "62"],
        ["852", "powder_container_open", "3.0", "3"],
        ["852", "powder_container_wait", "25.0", "25"],
    ]


TABLETING_END = (
    "SELECT o.batch_no, s.work_start, s.work_end FROM br_step s"
    " JOIN manufacturing_order o USING (order_id) JOIN mo_step m USING (order_id, step_no)"
    " JOIN process p USING (process_id) WHERE p.process_name = '타정' AND o.batch_no = '{}'"
)


def _tableting(db: SeedDb, batch_no: str) -> tuple[datetime, datetime]:
    [[_, start, end]] = db.rows(TABLETING_END.format(batch_no))
    return datetime.fromisoformat(start), datetime.fromisoformat(end)


def _load_shifts(db: SeedDb) -> dict[str, timedelta]:
    """시연 API가 일시를 옮긴 만큼 (배치 851·852, 비교시험 'trial')."""
    moved = {
        b: _tableting(db, b)[1] - read_trace(b, with_trial=False).last_at for b in ("851", "852")
    }
    [[tested]] = db.rows(
        "SELECT min(r.tested_at) FROM br_ipc_result r JOIN ipc_item i USING (ipc_item_id)"
        " JOIN manufacturing_order o USING (order_id)"
        " WHERE i.item_code LIKE 'powder_trial_%' AND o.batch_no = '851'"
    )
    trials = [
        r["timestamp"]
        for r in _rows(DATA / "csv" / "13_powder_trace.csv")
        if r["record_type"] == "trial"
    ]
    moved["trial"] = datetime.fromisoformat(tested) - min(_at(t) for t in trials)
    return moved


def _shift_row(row: dict, moved: dict[str, timedelta]) -> dict:
    """CSV 행의 일시 열을 시연 API가 옮긴 만큼 옮긴다 (850 등 dump.sql 행은 그대로)."""
    trial = row["record_type"] == "trial" and row["code"] == "13"  # 851에 넣은 비교시험
    by = moved.get("trial" if trial else row["batch"])
    if by is None:
        return row
    return {
        k: (_at(v) + by).strftime(DATE_FORMAT) if k in DATE_COLUMNS and v else v
        for k, v in row.items()
    }


def _now() -> datetime:
    return to_naive_kst(datetime.now(KST)).replace(second=0, microsecond=0)


async def test_load_stamps_load_time(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """적재한 배치의 일시는 모두 적재 시각 기준이다: 타정 종료 = 적재 시각(분 단위).
    852 타정이 851 타정과 겹치면 851 종료 1분 뒤에 시작한다. 예정 지시일은 그대로다."""
    seed_db.load()
    await _login(client, "pro")
    instructed = "SELECT instructed_date FROM manufacturing_order WHERE batch_no = '{}'"
    planned = seed_db.rows(instructed.format("851"))
    before = _now()
    body = await _load(client)
    after = _now()
    start, end = _tableting(seed_db, "851")
    assert before <= end <= after
    assert (
        end - start
        == read_trace("851", with_trial=False).last_at
        - read_trace("851", with_trial=False).first_at
    )
    order = body["order_id"]
    [[mfg_date]] = seed_db.rows(f"SELECT mfg_date FROM batch_record WHERE order_id = {order}")
    assert mfg_date == end.date().isoformat()
    [[earlier]] = seed_db.rows(
        f"SELECT max(work_end) FROM br_step WHERE order_id = {order} AND work_end < '{start}'"
    )
    [[steps]] = seed_db.rows(f"SELECT count(*) FROM br_step WHERE order_id = {order}")
    assert earlier and int(steps) == 3  # 칭량·혼합은 타정 시작 전에 끝났다
    [[occurred_from, occurred_to]] = seed_db.rows(
        f"SELECT occurred_from, occurred_to FROM incident_report WHERE incident_id = "
        f"{body['incident_id']}"
    )
    assert (occurred_from, occurred_to) == (str(start), str(end))
    [[last_log, last_ipc]] = seed_db.rows(
        f"SELECT (SELECT max(observed_at) FROM br_tableting_log WHERE order_id = {order}),"
        f" (SELECT max(tested_at) FROM br_ipc_result WHERE order_id = {order})"
    )
    assert datetime.fromisoformat(last_log) == end
    assert datetime.fromisoformat(last_ipc) <= end  # 비교시험도 적재 시각 전
    assert seed_db.rows(instructed.format("851")) == planned

    await _load(client, "852")
    start_852, end_852 = _tableting(seed_db, "852")
    assert start_852 == end + timedelta(minutes=1)
    assert (
        end_852 - start_852
        == read_trace("852", with_trial=False).last_at
        - read_trace("852", with_trial=False).first_at
    )


async def test_load_response(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    seed_db.load()
    await _login(client, "pro")
    body = await _load(client)
    assert (body["yield_pct"], body["yield_lower_limit"]) == ("94.002", "95.0")
    assert (body["judgment"], body["notified"]) == ("하한 미달", [7, 8])
    normal = await _load(client, "852")
    assert (normal["judgment"], normal["notified"]) == ("범위 내", [])
    assert normal["incident_id"] is None


async def test_load_fills_planned_order(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """적재는 dump.sql의 예정 제조지시(같은 order_id·캠페인)를 채운다.
    새 제조지시를 만들지 않는다."""
    seed_db.load()
    await _login(client, "pro")
    orders = (
        "SELECT o.batch_no, o.order_id, c.campaign_no, o.batch_size, o.instructed_date"
        " FROM manufacturing_order o JOIN campaign c USING (campaign_id)"
        " WHERE o.batch_no IN ('851', '852') ORDER BY o.batch_no"
    )
    planned = seed_db.rows(orders)
    assert [r[0] for r in planned] == ["851", "852"]
    assert {r[2] for r in planned} == {"920013"}
    assert _record_count(seed_db, "851") == 0

    body = await _load(client)
    await _load(client, "852")
    assert body["order_id"] == int(planned[0][1])
    assert seed_db.rows(orders) == planned  # 배치 크기·지시일은 dump.sql이 CSV로 계산한 값 그대로
    assert (_record_count(seed_db, "851"), _record_count(seed_db, "852")) == (1, 1)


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
    """몇 번을 적재하고 지워도 DB 내용이 적재 전과 한 줄도 다르지 않다.
    지우면 예정 배치로 돌아간다 (제조지시·공정 기준은 남는다)."""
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
        deleted = response.json()["deleted"]
        assert deleted["batch_record"] == 2
        assert "manufacturing_order" not in deleted and "mo_step" not in deleted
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
    for batch_no in ("716", "717", "850", "851"):  # 851은 아직 예정 (기록 없음)
        assert (await client.delete(f"{URL}/{batch_no}")).status_code == 404
    assert _all_rows(seed_db) == before


async def test_yield_above_upper_limit_is_deviation(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
) -> None:
    """852(98.3%)의 상한을 98%로 낮추면 상한 초과 일탈이다."""
    seed_db.load()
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


async def test_851_capa_report_offers_717_as_similar_case(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    """CAPA 분석 화면: 851(제품 13)의 유사 사례로 종결된 717(제품 17)의 CA·PA와 도출 이유."""
    seed_db.load()
    incident_id, _ = await _write_capa(client, seed_db)

    report = await _ok(client, "GET", f"/capa/{incident_id}")

    [case] = report["similar_cases"]
    assert (case["batch_no"], case["product_code"]) == ("717", "17")
    assert [a["action_id"] for a in case["actions"]] == ["CA-R1-01", "PA-R1-01"]
    assert all(a["action_desc"] and a["scope"] and a["rationale"] for a in case["actions"])
    assert all(a["rationale"] for a in report["sections"]["plan"]["actions"])


async def _close_851(client: AsyncClient, db: SeedDb) -> None:
    """851 적재부터 사건 종결까지 시연 순서대로. API만 쓴다."""
    incident_id, rca_id = await _approve_capa(client, db)
    capa = f"/capa/{incident_id}"

    performed = await _ok(client, "POST", _actions_url(incident_id))
    assert performed["loaded_batch"]["batch_no"] == "852"  # 조치 후 배치는 조치 수행이 적재
    await capa_runs.wait(rca_id)

    review = await _ok(client, "GET", f"{capa}/effectiveness")
    after = [p["batch_no"] for p in review["yield_chart"] if p["phase"] == "조치 후"]
    assert after == ["852"]
    assert (review["status"], review["can_approve"]) == (wf.CAPA_RUNNING, True)
    assert review["missing_fields"] == ["review_opinion"]  # 나머지는 Agent 초안
    await _ok(client, "PATCH", f"{capa}/effectiveness", {"review_opinion": "재발 없음"})
    review = await _ok(client, "POST", f"{capa}/effectiveness/approve")
    assert review["status"] == wf.COMPLETION_WRITING
    report = await _ok(client, "POST", f"{capa}/report/approve")
    assert (report["status"], report["can_approve_report"]) == (wf.COMPLETION_WRITING, False)
    completion = f"/completion/{incident_id}"
    await _ok(client, "PATCH", completion, {
        "final_disposition": "출하 승인", "qa_review_comment": "CAPA 유효"
    })  # fmt: skip
    assert (await _ok(client, "POST", f"{completion}/approve"))["status"] == wf.CLOSED


async def test_rehearse_whole_scenario_twice(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    """적재 → 종결 → 삭제를 두 번. 지우면 종결된 717 사건까지 포함해 적재 전과 같다.

    종결까지 공정 엔지니어는 알림 8건, 품질 담당자는 4건을 정해진 순서로 받는다.
    """
    seed_db.load()
    before = _all_rows(seed_db)
    for _ in range(2):
        await _close_851(client, seed_db)
        for login_id, expected in (("pro", seed.ENGINEER_ALERTS), ("qa", seed.QA_ALERTS)):
            await _login(client, login_id)
            items = (await _ok(client, "GET", "/notifications"))["items"]  # 최신순
            alerts = [
                (n["type_label"], n["target"]["report"])
                for n in reversed(items)
                if n["target"]["batch_no"] == "851"
            ]
            assert alerts == expected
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


async def test_perform_actions_completes_ca_and_pa_and_starts_evaluation(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    """한 번 호출로 사건의 CA·PA가 모두 완료되고, 없던 조치 후 배치 852가 적재된 뒤 유효성 평가가
    시작된다. 평가가 끝나면 공정 엔지니어·품질 담당자가 함께 알림을 받는다."""
    seed_db.load()
    incident_id, rca_id = await _approve_capa(client, seed_db)
    effectiveness = f"/capa/{incident_id}/effectiveness"
    assert _record_count(seed_db, "852") == 0

    body = await _ok(client, "POST", _actions_url(incident_id))
    assert (body["incident_id"], body["batch_no"]) == (incident_id, "851")
    assert sorted(a[:3] for a in body["actions"]) == ["CA-", "PA-"]
    loaded = body["loaded_batch"]
    assert (loaded["batch_no"], loaded["yield_pct"], loaded["judgment"]) == (
        "852",
        "98.300",
        "범위 내",
    )
    assert (loaded["incident_id"], loaded["notified"]) == (None, [])
    assert body["evaluation_started"] is True
    again = await client.post(f"/api/v1{_actions_url(incident_id)}")
    assert again.status_code == 409, again.text  # 이미 모두 수행
    await capa_runs.wait(rca_id)

    actions = (await _ok(client, "GET", f"/capa/{incident_id}/actions"))["items"]
    for action in actions:
        assert (action["status"], len(action["execution_evidence"])) == ("완료", 1)
        assert action["actual_done_date"] is not None
    view = await _ok(client, "GET", effectiveness)
    assert (view["status"], view["actions_done"], view["pending_actions"]) == (
        wf.CAPA_RUNNING,
        True,
        [],
    )
    # 조치 수행이 적재한 852가 조치 후 배치다 → 하한 이상·일탈 배치보다 높아 효과적
    assert [p["batch_no"] for p in view["yield_chart"] if p["phase"] == "조치 후"] == ["852"]
    assert view["review"]["overall_judgment"] == "효과적"
    for login_id in ("qa", "pro"):
        await _login(client, login_id)
        latest = (await _ok(client, "GET", "/notifications"))["items"][0]
        assert (latest["notification_type"], latest["target"]["report"]) == (
            "유효성 평가",
            "effectiveness",
        )
        assert latest["target"]["incident_id"] == incident_id


async def test_perform_actions_uses_already_loaded_852(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    """852를 먼저 적재했으면 다시 적재하지 않고 그 배치로 평가한다."""
    seed_db.load()
    incident_id, rca_id = await _approve_capa(client, seed_db)
    await _load(client, "852")

    body = await _ok(client, "POST", _actions_url(incident_id))
    assert body["loaded_batch"] is None
    assert body["evaluation_started"] is True
    await capa_runs.wait(rca_id)
    assert _record_count(seed_db, "852") == 1
    view = await _ok(client, "GET", f"/capa/{incident_id}/effectiveness")
    assert [p["batch_no"] for p in view["yield_chart"] if p["phase"] == "조치 후"] == ["852"]
    assert view["review"]["overall_judgment"] == "효과적"


def _record_count(db: SeedDb, batch_no: str) -> int:
    """배치 기록 수. 예정 배치(제조지시만 있음)는 0."""
    [[count]] = db.rows(
        "SELECT count(*) FROM batch_record JOIN manufacturing_order USING (order_id)"
        f" WHERE batch_no = '{batch_no}'"
    )
    return int(count)


async def test_perform_actions_errors(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,
) -> None:
    seed_db.load()
    [[closed_717]] = seed_db.rows(
        "SELECT incident_id FROM incident_report JOIN manufacturing_order USING (order_id)"
        " WHERE batch_no = '717'"
    )
    assert (await client.post(f"/api/v1{_actions_url(1)}")).status_code == 401

    await _login(client, "qa")
    for incident_id in (999, int(closed_717)):  # 없는 사건, 시연 배치가 아닌 사건
        response = await client.post(f"/api/v1{_actions_url(incident_id)}")
        assert response.status_code == 404, response.text
    assert (await client.post("/api/v1/demo/capa/0/actions")).status_code == 422

    draft = (await _load(client))["incident_id"]
    no_report = await client.post(f"/api/v1{_actions_url(draft)}")  # CAPA 보고서 전
    assert no_report.status_code == 404, no_report.text
    assert (await client.delete(f"{URL}/851")).status_code == 200

    incident_id, _ = await _write_capa(client, seed_db)
    conflict = await client.post(f"/api/v1{_actions_url(incident_id)}")  # CAPA 승인 전
    assert conflict.status_code == 409, conflict.text
    assert wf.CAPA_WRITING in conflict.json()["detail"]

    await accounts.add_accounts(seed_database, 990, role="공정 엔지니어")
    await accounts.login(client, 990)  # 같은 역할이지만 이 배치의 담당자가 아님
    forbidden = await client.post(f"/api/v1{_actions_url(incident_id)}")
    assert forbidden.status_code == 403, forbidden.text
    assert _record_count(seed_db, "852") == 0  # 거절되면 조치 후 배치도 적재하지 않는다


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
    assert ("/api/v1/demo/capa/{incident_id}/actions" in paths) is exposed
    assert "/api/v1/demo/batches/{batch_no}/actions/{action_type}" not in paths
