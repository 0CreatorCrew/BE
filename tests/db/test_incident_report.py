"""발생보고서 상세·저장·승인(→ RCA 자동 시작) — 실제 PostgreSQL 18 + 대본 RCA 그래프."""

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import insert, select

from app.core.config import get_settings
from app.db import Database
from app.models import IncidentReport, RcaAgentRun
from app.services import report_workflow as wf
from app.services.rca_service import rca_runs
from tests.conftest import build_model_probe, other_model
from tests.db import report_seed as seed
from tests.db.accounts import login
from tests.db.test_rca import _fake_rca_graph, _use_graph, rca_registry  # noqa: F401 (fixture)

pytestmark = pytest.mark.anyio

URL = f"/api/v1/incidents/{seed.INCIDENT}"
FILLED = {
    "reported_at": "2021-01-22T10:00:00",
    "department": "생산1팀",
    "reporter_id": seed.ENGINEER,
    "initial_action": "타정기 2 정지, 해당 배치 격리",
    "initial_action_from": "2021-01-22T09:00:00",
    "initial_action_person_id": seed.ENGINEER,
    "disposition": "출하 보류 및 격리",
}


async def _report(client: AsyncClient) -> dict:
    response = await client.get(f"{URL}/report")
    assert response.status_code == 200, response.text
    return response.json()


async def _incident(db: Database) -> IncidentReport:
    async with db.transaction() as session:
        incident = await session.get(IncidentReport, seed.INCIDENT)
        assert incident is not None
        session.expunge(incident)
        return incident


async def test_get_report_sections(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(database, status=wf.INCIDENT_DRAFT)
    await login(client, seed.ENGINEER)

    body = await _report(client)
    assert body["incident_no"] == seed.INCIDENT_NO
    assert body["status_label"] == "작성 중"
    assert (body["can_edit"], body["can_approve"]) == (True, True)
    assert body["missing_fields"] == [
        "reported_at",
        "department",
        "reporter_id",
        "initial_action",
        "initial_action_from",
        "initial_action_person_id",
        "disposition",
    ]
    sections = body["sections"]
    assert {k: v["filled"] for k, v in sections.items()} == {
        "basic": False,
        "occurrence": False,  # 현장 점검 결과 없음
        "yield_basis": True,
        "quality_impact": False,
        "initial_action": False,
    }
    basic = sections["basic"]
    assert (basic["batch_no"], basic["product_code"], basic["process_name"]) == ("B8", "13", "타정")
    assert basic["equipment_name"] == "타정기 2"
    basis = sections["yield_basis"]
    assert basis["recorded_yield_pct"] == "96.506"
    assert basis["judgment"] == "판정 대기"  # MASS 기준인데 투입·회수 질량 없음

    # 다른 역할·다른 담당자는 읽기만
    await login(client, seed.QA)
    body = await _report(client)
    assert (body["can_edit"], body["can_approve"]) == (False, False)
    await login(client, seed.OTHER_ENGINEER)
    assert (await _report(client))["can_edit"] is False

    assert (await client.get("/api/v1/incidents/999/report")).status_code == 404


async def test_version_and_times_round_trip_in_kst(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(database, department="품질팀")
    await login(client, seed.ENGINEER)
    version = (await _report(client))["version"]
    assert version.endswith("+09:00")

    # 브라우저의 toISOString()처럼 같은 순간을 UTC로 보내도 같은 version·같은 KST 시각이다
    in_utc = datetime.fromisoformat(version).astimezone(UTC).isoformat()
    response = await client.patch(
        f"{URL}/report", json={"version": in_utc, "reported_at": "2021-01-22T01:00:00Z"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["sections"]["basic"]["reported_at"] == "2021-01-22T10:00:00+09:00"
    assert (await _incident(database)).reported_at == datetime(2021, 1, 22, 10)


async def test_save_writes_only_changed_fields(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(database, department="품질팀")
    await login(client, seed.ENGINEER)
    before = await _report(client)

    response = await client.patch(
        f"{URL}/report",
        json={
            "version": before["version"],
            "department": "품질팀",  # 같은 값 → 저장 안 함
            "field_check_result": "펀치 마모 확인",
            "input_mass_kg": "100.00",
            "recovered_mass_kg": "96.50",
            "losses": [{"loss_type": "치핑 배제", "loss_mass_kg": "3.50"}],
        },
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["version"] != before["version"]
    occurrence = saved["sections"]["occurrence"]
    assert occurrence["filled"] is True
    assert occurrence["actual_yield_pct"] == "96.500"
    assert occurrence["losses"] == [{"loss_type": "치핑 배제", "loss_mass_kg": "3.50"}]
    assert saved["sections"]["yield_basis"]["judgment"] == "하한 미달"

    incident = await _incident(database)
    assert incident.department == "품질팀"
    assert incident.occurrence_detail == "-"  # 보내지 않은 칸은 그대로
    assert incident.field_check_result == "펀치 마모 확인"

    # 바뀐 칸이 없으면 version도 그대로
    same = await client.patch(
        f"{URL}/report", json={"version": saved["version"], "department": "품질팀"}
    )
    assert same.json()["version"] == saved["version"]

    # 이전 version으로 저장 → 409 (다른 사람이 먼저 저장)
    stale = await client.patch(
        f"{URL}/report", json={"version": before["version"], "department": "생산팀"}
    )
    assert stale.status_code == 409
    assert (await _incident(database)).department == "품질팀"


async def test_save_rejects_wrong_person_and_bad_input(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database)
    await login(client, seed.ENGINEER)
    version = (await _report(client))["version"]

    for person in (seed.OTHER_ENGINEER, seed.QA):
        await login(client, person)
        response = await client.patch(f"{URL}/report", json={"version": version, "department": "x"})
        assert response.status_code == 403, person

    await login(client, seed.ENGINEER)
    for body in (
        {"occurrence_detail": None},  # NOT NULL 칸
        {"reporter_id": 999},  # 없는 사람
        {"disposition": "반품"},  # 허용 값 아님
    ):
        response = await client.patch(f"{URL}/report", json={"version": version, **body})
        assert response.status_code == 422, body
    assert (await _report(client))["version"] == version

    assert (
        await client.patch("/api/v1/incidents/999/report", json={"version": version})
    ).status_code == 404


@pytest.mark.usefixtures("rca_registry")
async def test_approve_starts_rca_once(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(database)
    await login(client, seed.ENGINEER)
    version = (await _report(client))["version"]

    incomplete = await client.post(f"{URL}/approve", json={"version": version})
    assert incomplete.status_code == 422
    assert incomplete.json()["missing_fields"] == list(FILLED)

    version = (await client.patch(f"{URL}/report", json={"version": version, **FILLED})).json()[
        "version"
    ]

    await login(client, seed.QA)
    assert (await client.post(f"{URL}/approve", json={"version": version})).status_code == 403

    await login(client, seed.ENGINEER)
    response = await client.post(f"{URL}/approve", json={"version": version})
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == wf.RCA_RUNNING
    assert body["approver"]["person_id"] == seed.ENGINEER
    assert body["rca_error"] is None
    assert body["rca"]["run"]["status"] == "running"
    await rca_runs.wait(seed.INCIDENT)

    incident = await _incident(database)
    assert incident.approver_id == seed.ENGINEER
    assert incident.approved_at is not None
    assert incident.status == wf.RCA_WRITING  # RCA Agent가 끝나 보고서 작성 단계
    async with database.transaction() as session:
        runs = list(await session.scalars(select(RcaAgentRun)))
    assert [r.status for r in runs] == ["done"]

    # 같은 승인을 다시 → 409, 승인 뒤 저장 → 409
    again = await client.post(f"{URL}/approve", json={"version": body["version"]})
    assert again.status_code == 409
    latest = (await _report(client))["version"]
    assert (await client.post(f"{URL}/approve", json={"version": latest})).status_code == 409
    edit = await client.patch(f"{URL}/report", json={"version": latest, "department": "x"})
    assert edit.status_code == 409
    assert (await _report(client))["can_edit"] is False


async def test_approve_with_stale_version_conflicts(
    client: AsyncClient, database: Database
) -> None:
    filled = {
        **FILLED,
        "reported_at": datetime(2021, 1, 22, 10),
        "initial_action_from": datetime(2021, 1, 22, 9),
    }
    await seed.prepare_incident(database, **filled)
    await login(client, seed.ENGINEER)
    report = await _report(client)
    assert report["missing_fields"] == []
    await client.patch(f"{URL}/report", json={"version": report["version"], "department": "B"})

    stale = await client.post(f"{URL}/approve", json={"version": report["version"]})
    assert stale.status_code == 409
    incident = await _incident(database)
    assert (incident.status, incident.approver_id) == (wf.INCIDENT_REVIEW, None)


async def _prepare_approvable(client: AsyncClient, db: Database, **values: object) -> dict:
    """필수 칸이 찬 사건. 공정 엔지니어로 로그인하고 승인 요청 body를 돌려준다."""
    filled = {
        **FILLED,
        "reported_at": datetime(2021, 1, 22, 10),
        "initial_action_from": datetime(2021, 1, 22, 9),
    }
    await seed.prepare_incident(db, **{**filled, **values})
    await login(client, seed.ENGINEER)
    return {"version": (await _report(client))["version"]}


async def _run_statuses(db: Database) -> list[str]:
    async with db.transaction() as session:
        return list(await session.scalars(select(RcaAgentRun.status).order_by(RcaAgentRun.run_no)))


@pytest.mark.usefixtures("rca_registry")
async def test_approve_again_after_rca_failure_restarts_rca(
    client: AsyncClient, database: Database
) -> None:
    body = await _prepare_approvable(client, database)
    _use_graph(_fake_rca_graph(fail=True))
    first = await client.post(f"{URL}/approve", json=body)
    assert first.status_code == 202, first.text
    await rca_runs.wait(seed.INCIDENT)
    assert await _run_statuses(database) == ["failed"]
    approved = await _incident(database)
    assert approved.status == wf.RCA_RUNNING
    report = await _report(client)
    assert (report["can_approve"], report["can_edit"]) == (True, False)
    assert report["documents"][1]["status_label"] == "RCA 분석 실패"

    for person in (seed.OTHER_ENGINEER, seed.QA):
        await login(client, person)
        assert (await _report(client))["can_approve"] is False
        assert (await client.post(f"{URL}/approve", json=body)).status_code == 403
    assert await _run_statuses(database) == ["failed"]

    # 처음 보낸 요청을 그대로 다시 → 승인 기록은 그대로, RCA만 다시
    await login(client, seed.ENGINEER)
    _use_graph(_fake_rca_graph())
    again = await client.post(f"{URL}/approve", json=body)
    assert again.status_code == 202, again.text
    assert again.json()["rca"]["run"]["run_no"] == 2
    assert again.json()["rca_error"] is None
    for key in ("approved_at", "approver", "version"):
        assert again.json()[key] == first.json()[key]
    await rca_runs.wait(seed.INCIDENT)

    incident = await _incident(database)
    assert incident.status == wf.RCA_WRITING
    assert (incident.approver_id, incident.approved_at) == (
        approved.approver_id,
        approved.approved_at,
    )
    assert await _run_statuses(database) == ["failed", "done"]
    # 분석이 끝난 뒤에는 다시 시작하지 않는다
    assert (await client.post(f"{URL}/approve", json=body)).status_code == 409
    assert await _run_statuses(database) == ["failed", "done"]


@pytest.mark.usefixtures("rca_registry")
@pytest.mark.parametrize("run_status", ["running", "cancelled", None])
async def test_approve_again_by_rca_run_status(
    client: AsyncClient, database: Database, run_status: str | None
) -> None:
    """실행 중이면 409, 취소됐거나 시작도 못 했으면 다시 시작한다."""
    body = await _prepare_approvable(
        client,
        database,
        status=wf.RCA_RUNNING,
        approver_id=seed.ENGINEER,
        approved_at=datetime(2021, 1, 22, 11),
    )
    if run_status is not None:
        async with database.transaction() as session:
            await session.execute(
                insert(RcaAgentRun).values(
                    run_id=uuid.uuid4(), incident_id=seed.INCIDENT, run_no=1, status=run_status
                )
            )

    assert (await _report(client))["can_approve"] is (run_status != "running")
    response = await client.post(f"{URL}/approve", json=body)
    await rca_runs.wait(seed.INCIDENT)
    if run_status == "running":
        assert response.status_code == 409
        assert response.json()["code"] == "rca_running"
        assert await _run_statuses(database) == ["running"]
    else:
        assert response.status_code == 202, response.text
        assert (await _incident(database)).status == wf.RCA_WRITING


@pytest.mark.usefixtures("rca_registry")
async def test_approve_ignores_requested_model(client: AsyncClient, database: Database) -> None:
    body = await _prepare_approvable(client, database)
    seen: list[str] = []
    _use_graph(build_model_probe(seen))
    response = await client.post(f"{URL}/approve", json={**body, "model": other_model()})
    assert response.status_code == 202, response.text
    await rca_runs.wait(seed.INCIDENT)
    assert seen == [get_settings().DEFAULT_MODEL]
