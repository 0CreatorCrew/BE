"""CAPA 보고서 상세·저장·작성 완료와 조치 이행 기록 — 실제 PostgreSQL 18 (testcontainers)."""

from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.db import Database
from app.models import CapaAction, CapaPlan, IncidentReport
from app.services import report_workflow as wf
from tests.db import report_seed as seed
from tests.db.accounts import login

pytestmark = pytest.mark.anyio

URL = f"/api/v1/capa/{seed.INCIDENT}"


async def _prepare(db: Database, status: str = wf.CAPA_WRITING) -> None:
    await seed.prepare_incident(db, status=status)
    await seed.add_rca(db)
    await seed.add_capa(db)


async def _report(client: AsyncClient) -> dict:
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    return response.json()


async def _action(db: Database, action_type: str = "시정조치") -> CapaAction:
    async with db.transaction() as session:
        action = await session.scalar(
            select(CapaAction).where(CapaAction.action_type == action_type)
        )
        assert action is not None
        session.expunge(action)
        return action


async def test_capa_not_found_before_draft(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_WRITING)
    await seed.add_rca(database)
    await login(client, seed.QA)
    for path in (URL, f"{URL}/actions", f"{URL}/actions/CA-R1-01"):
        assert (await client.get(path)).status_code == 404, path


async def test_get_capa_report(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.QA)

    body = await _report(client)
    assert (body["capa_no"], body["status_label"]) == (seed.CAPA_NO, "품질 담당자 작성 중")
    assert (body["can_edit"], body["can_approve"]) == (True, True)
    assert body["missing_fields"] == []
    plan = body["sections"]["plan"]
    assert (plan["incident_no"], plan["rca_no"], plan["batch_no"]) == (
        seed.INCIDENT_NO,
        seed.RCA_NO,
        "B8",
    )
    assert [c["label"] for c in plan["root_causes"]] == ["R1"]
    assert [(a["action_id"], a["cause_label"]) for a in plan["actions"]] == [
        ("CA-R1-01", "R1"),
        ("PA-R1-01", "R1"),
    ]
    tracking = body["sections"]["tracking"]
    assert (tracking["done_count"], tracking["total"]) == (0, 2)
    assert body["sections"]["effectiveness"]["status_label"] == "작성 전"

    await login(client, seed.ENGINEER)
    body = await _report(client)
    assert (body["can_edit"], body["can_approve"]) == (False, False)


async def test_edit_capa_report(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.QA)
    version = (await _report(client))["version"]

    response = await client.patch(
        URL,
        json={
            "version": version,
            "plan_version": "v1.1",
            "actions": [
                {
                    "action_id": "CA-R1-01",
                    "action_desc": "펀치 셋업 SOP 개정",
                    "assignee_id": seed.QA,
                    "scope": "타정기 2",  # 같은 값
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] != version
    assert body["sections"]["plan"]["plan_version"] == "v1.1"
    corrective = body["sections"]["plan"]["actions"][0]
    assert corrective["action_desc"] == "펀치 셋업 SOP 개정"
    assert corrective["assignee"]["person_id"] == seed.QA
    preventive = await _action(database, "예방조치")
    assert preventive.action_desc == "셋업 시간 모니터링"  # 보내지 않은 조치는 그대로

    for actions in (
        [{"action_id": "CA-R9-01", "scope": "x"}],  # 없는 조치
        [{"action_id": "CA-R1-01", "scope": " "}],  # 빈 칸
        [{"action_id": "CA-R1-01", "due_date": None}],  # NOT NULL
        [{"action_id": "CA-R1-01", "assignee_id": 999}],  # 없는 사람
    ):
        response = await client.patch(URL, json={"version": body["version"], "actions": actions})
        assert response.status_code == 422, actions

    stale = await client.patch(URL, json={"version": version, "plan_version": "v2"})
    assert stale.status_code == 409
    await login(client, seed.ENGINEER)
    forbidden = await client.patch(URL, json={"version": body["version"], "plan_version": "v2"})
    assert forbidden.status_code == 403


@pytest.mark.usefixtures("fake_registry")  # 승인 뒤 자동 시작: CAPA 에이전트 없음 → 로그만
async def test_approve_capa_report(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(CapaAction)
            .where(CapaAction.action_type == "시정조치")
            .values(acceptance_criteria="")
        )
        await session.execute(  # 이미 완료된 조치: 승인해도 완료일을 덮어쓰지 않는다
            update(CapaAction)
            .where(CapaAction.action_type != "시정조치")
            .values(status="완료", status_updated_date=date(2021, 2, 1))
        )
    await login(client, seed.QA)
    version = (await _report(client))["version"]

    incomplete = await client.post(f"{URL}/approve", json={"version": version})
    assert incomplete.status_code == 422
    assert incomplete.json()["missing_fields"] == ["CA-R1-01.acceptance_criteria"]

    version = (
        await client.patch(
            URL,
            json={
                "version": version,
                "actions": [{"action_id": "CA-R1-01", "acceptance_criteria": "폐기 1만 정 이하"}],
            },
        )
    ).json()["version"]
    response = await client.post(f"{URL}/approve", json={"version": version})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == wf.CAPA_RUNNING
    assert body["status_label"] == "승인 완료"
    assert body["sections"]["plan"]["approver"]["person_id"] == seed.QA
    assert body["sections"]["plan"]["approved_date"] is not None
    assert body["sections"]["effectiveness"]["status_label"] == "평가 중"  # 조치 완료 가정

    async with database.transaction() as session:
        plan = await session.scalar(select(CapaPlan))
        incident = await session.get(IncidentReport, seed.INCIDENT)
        statuses = set(await session.scalars(select(CapaAction.status)))
        done_before = await session.scalar(
            select(CapaAction.status_updated_date).where(CapaAction.action_type != "시정조치")
        )
    assert plan is not None and plan.approver_id == seed.QA
    assert statuses == {"완료"}  # 조치 수행은 가정 → 승인 때 모두 완료
    assert done_before == date(2021, 2, 1)
    assert incident is not None and incident.status == wf.CAPA_RUNNING

    again = await client.post(f"{URL}/approve", json={"version": body["version"]})
    assert again.status_code == 409
    edit = await client.patch(URL, json={"version": body["version"], "plan_version": "v2"})
    assert edit.status_code == 409


async def test_action_records(client: AsyncClient, database: Database) -> None:
    await _prepare(database, status=wf.CAPA_RUNNING)
    await seed.add_followup_batch(database)
    await seed.add_eval_batch(database)
    async with database.transaction() as session:
        await session.execute(
            update(CapaAction)
            .where(CapaAction.action_type == "시정조치")
            .values(
                status="완료",
                execution_evidence="설비 정비기록 EQ-2021-031\n시험 타정 기록 TT-07\n재가동 승인서",
                remark="유효성 평가 진행 가능",
            )
        )
    await login(client, seed.ENGINEER)  # 읽기는 로그인만

    body = (await client.get(f"{URL}/actions")).json()
    assert (body["done_count"], body["total"]) == (1, 2)
    corrective = body["items"][0]
    assert corrective["action_id"] == "CA-R1-01"
    assert corrective["execution_evidence"] == [
        "설비 정비기록 EQ-2021-031",
        "시험 타정 기록 TT-07",
        "재가동 승인서",
    ]
    assert [(b["batch_no"], b["yield_pct"]) for b in corrective["eval_batches"]] == [
        ("B9", "98.900")
    ]

    preventive = (await client.get(f"{URL}/actions/PA-R1-01")).json()
    assert (preventive["status"], preventive["eval_batches"]) == ("미착수", [])
    assert preventive["execution_evidence"] == []
    assert (await client.get(f"{URL}/actions/CA-R2-01")).status_code == 404
