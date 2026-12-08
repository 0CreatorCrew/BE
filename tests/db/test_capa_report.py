"""CAPA 보고서 상세·저장·작성 완료와 조치 이행 기록 — 실제 PostgreSQL 18 (testcontainers)."""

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
    before = (await _report(client))["updated_at"]

    response = await client.patch(
        URL,
        json={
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
    assert body["updated_at"] > before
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
        response = await client.patch(URL, json={"actions": actions})
        assert response.status_code == 422, actions

    await login(client, seed.ENGINEER)
    forbidden = await client.patch(URL, json={"plan_version": "v2"})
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
    await login(client, seed.QA)

    incomplete = await client.post(f"{URL}/approve")
    assert incomplete.status_code == 422
    assert incomplete.json()["missing_fields"] == ["CA-R1-01.acceptance_criteria"]
    for person in (seed.OTHER_QA, seed.ENGINEER):
        await login(client, person)
        assert (await client.post(f"{URL}/approve")).status_code == 403
    assert await seed.notices(database) == []
    await login(client, seed.QA)

    actions = [{"action_id": "CA-R1-01", "acceptance_criteria": "폐기 1만 정 이하"}]
    assert (await client.patch(URL, json={"actions": actions})).status_code == 200
    response = await client.post(f"{URL}/approve")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == wf.CAPA_RUNNING
    assert body["status_label"] == "승인 완료"
    assert body["sections"]["plan"]["approver"]["person_id"] == seed.QA
    assert body["sections"]["plan"]["approved_date"] is not None
    assert body["sections"]["effectiveness"]["status_label"] == "조치 수행 후 평가"  # 조치 대기

    async with database.transaction() as session:
        plan = await session.scalar(select(CapaPlan))
        incident = await session.get(IncidentReport, seed.INCIDENT)
        statuses = set(await session.scalars(select(CapaAction.status)))
        done_dates = set(await session.scalars(select(CapaAction.actual_done_date)))
    assert plan is not None and plan.approver_id == seed.QA
    assert statuses == {"진행 중", "미착수"}  # 승인 뒤 조치 수행 대기 (조치는 그대로)
    assert done_dates == {None}  # 수행 기록은 현장에서 넣는다
    assert incident is not None and incident.status == wf.CAPA_RUNNING

    again = await client.post(f"{URL}/approve")
    assert again.status_code == 409
    edit = await client.patch(URL, json={"plan_version": "v2"})
    assert edit.status_code == 409
    assert await seed.notices(database) == [("CAPA 승인", seed.ENGINEER)]


REPORT_APPROVE = f"{URL}/report/approve"


async def test_approve_final_capa_report(client: AsyncClient, database: Database) -> None:
    await _prepare(database, status=wf.COMPLETION_WRITING)
    await login(client, seed.ENGINEER)
    assert (await _report(client))["can_approve_report"] is False

    await login(client, seed.QA)
    before = await _report(client)
    assert (before["can_approve_report"], before["report_approved_at"]) == (True, None)
    assert before["can_approve"] is False  # 조치를 시작하는 승인은 지난 단계

    response = await client.post(REPORT_APPROVE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == wf.COMPLETION_WRITING  # 상태는 그대로
    assert body["can_approve_report"] is False
    assert body["report_approved_at"].endswith("+09:00")
    assert body["updated_at"] > before["updated_at"]  # 보고서 목록의 최근 갱신
    assert (await _report(client))["report_approved_at"] == body["report_approved_at"]
    async with database.transaction() as session:
        plan = await session.scalar(select(CapaPlan))
        incident = await session.get(IncidentReport, seed.INCIDENT)
    assert plan is not None and plan.report_approver_id == seed.QA
    assert (plan.approver_id, plan.approved_date) == (None, None)  # 계획 승인과 별개
    assert incident is not None and incident.status == wf.COMPLETION_WRITING
    assert await seed.notices(database) == [("CAPA 보고서 승인", seed.ENGINEER)]

    again = await client.post(REPORT_APPROVE)
    assert again.status_code == 409
    assert "이미 승인" in again.json()["detail"]
    assert (await _report(client))["report_approved_at"] == body["report_approved_at"]
    assert await seed.notices(database) == [("CAPA 보고서 승인", seed.ENGINEER)]


async def test_final_capa_report_rejections(client: AsyncClient, database: Database) -> None:
    """없는 사건 404 → 담당 품질 담당자가 아님 403 → 상태 409. 실패하면 알림이 없다."""
    await _prepare(database, status=wf.CAPA_RUNNING)
    for person in (seed.ENGINEER, seed.OTHER_QA):
        await login(client, person)
        assert (await client.post("/api/v1/capa/999/report/approve")).status_code == 404
        assert (await client.post(REPORT_APPROVE)).status_code == 403

    await login(client, seed.QA)
    for status in (s for s in wf.LIFECYCLE if s != wf.COMPLETION_WRITING):
        async with database.transaction() as session:
            await session.execute(update(IncidentReport).values(status=status))
        assert (await client.post(REPORT_APPROVE)).status_code == 409, status
        assert (await _report(client))["can_approve_report"] is False, status
    async with database.transaction() as session:
        plan = await session.scalar(select(CapaPlan))
    assert plan is not None and plan.report_approved_at is None
    assert await seed.notices(database) == []


async def test_final_capa_report_not_found_without_plan(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database, status=wf.COMPLETION_WRITING)
    await login(client, seed.QA)
    assert (await client.post(REPORT_APPROVE)).status_code == 404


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
