"""RCA 보고서 편집 → 품질 담당자에게 보내기(알림) → 승인 — 실제 PostgreSQL 18 (testcontainers)."""

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.db import Database
from app.models import (
    IncidentReport,
    Notification,
    RcaReport,
    RcaReportFieldEdit,
    RcaRootCause,
)
from app.schemas.rca_agent import CATEGORY_ORDER
from app.services import report_workflow as wf
from tests.db import report_seed as seed
from tests.db.accounts import login

pytestmark = pytest.mark.anyio

URL = f"/api/v1/rca/{seed.INCIDENT}/report"
REQUIRED = {
    "department": "생산1팀",
    "investigation_scope": "2021-01 타정 공정, 비교 7배치",
    "observed_problem": "B8 타정 수율 96.506%로 하한 미달",
}


async def _prepare(db: Database, status: str = wf.RCA_WRITING) -> None:
    await seed.prepare_incident(db, status=status)
    await seed.add_rca(db)


async def _report(client: AsyncClient) -> dict:
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    return response.json()


async def _save(client: AsyncClient, version: str, fields: dict) -> dict:
    response = await client.patch(URL, json={"version": version, "fields": fields})
    assert response.status_code == 200, response.text
    return response.json()


async def test_get_rca_report_sections(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.ENGINEER)

    body = await _report(client)
    assert (body["rca_no"], body["batch_no"], body["process_name"]) == (seed.RCA_NO, "B8", "타정")
    assert body["status_label"] == "공정 엔지니어 작성 중"
    assert (body["can_edit"], body["can_submit"], body["can_approve"]) == (True, True, False)
    assert body["missing_fields"] == list(REQUIRED)
    assert body["unconfirmed_count"] == 1

    sections = body["sections"]
    assert sections["basic"]["filled"] is False
    assert sections["basic"]["department"] == {
        "key": "department",
        "value": None,
        "state": "editable",
        "edited_by": None,
        "edited_at": None,
    }
    categories = {c["category_6m"]: c["hypotheses"] for c in sections["fishbone"]["categories"]}
    assert list(categories) == list(CATEGORY_ORDER)
    assert [h["code"] for h in categories["설비"]] == ["H1"]
    assert categories["환경"][0]["review_status"] == "미확인"

    cause = sections["root_causes"]["items"][0]
    assert (cause["label"], cause["hypothesis_code"]) == ("R1", "H1")
    assert cause["cause_desc"]["state"] == "editable"
    assert cause["adoption_evidence"]["state"] == "locked"
    chains = sections["five_why"]["chains"]
    assert [(c["hypothesis_code"], len(c["whys"])) for c in chains] == [("H1", 1)]

    await login(client, seed.QA)
    body = await _report(client)
    assert (body["can_edit"], body["can_submit"], body["can_approve"]) == (False, False, False)


async def test_rca_report_not_found_before_analysis(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database, status=wf.RCA_RUNNING)
    await login(client, seed.ENGINEER)
    assert (await client.get(URL)).status_code == 404
    assert (await client.get("/api/v1/rca/999/report")).status_code == 404


async def test_edit_marks_fields_as_edited(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.ENGINEER)
    version = (await _report(client))["version"]

    body = await _save(
        client,
        version,
        {
            "observed_problem": REQUIRED["observed_problem"],
            "root_cause:1:cause_desc": "펀치 셋업 절차가 없어 셋업이 212분 걸렸다",
            "five_why": "R1 셋업 장기화",  # 같은 값 → 기록 안 함
        },
    )
    assert body["version"] != version
    observed = body["sections"]["observed_problem"]["observed_problem"]
    assert observed["state"] == "edited"
    assert observed["edited_by"] == {"person_id": seed.ENGINEER, "person_name": "사람11"}
    cause = body["sections"]["root_causes"]["items"][0]["cause_desc"]
    assert (cause["state"], cause["value"]) == (
        "edited",
        "펀치 셋업 절차가 없어 셋업이 212분 걸렸다",
    )
    assert body["sections"]["five_why"]["summary"]["state"] == "editable"

    async with database.transaction() as session:
        keys = set(await session.scalars(select(RcaReportFieldEdit.field_key)))
    assert keys == {"observed_problem", "root_cause:1:cause_desc"}

    for fields in (
        {"root_cause:1:adoption_evidence": "x"},  # 잠김
        {"rca_no": "RCA-X"},  # 잠김(없는 편집 칸)
        {"root_cause:9:cause_desc": "x"},  # 없는 원인
        {"root_cause:1:cause_desc": " "},  # 빈 근본원인
        {"department": "부" * 51},  # 길이 초과
    ):
        response = await client.patch(URL, json={"version": body["version"], "fields": fields})
        assert response.status_code == 422, fields

    stale = await client.patch(URL, json={"version": version, "fields": {"limitations": "x"}})
    assert stale.status_code == 409

    await login(client, seed.OTHER_ENGINEER)
    other = await client.patch(
        URL, json={"version": body["version"], "fields": {"limitations": "x"}}
    )
    assert other.status_code == 403


async def test_submit_notifies_only_assigned_qa(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.ENGINEER)
    version = (await _report(client))["version"]

    incomplete = await client.post(f"{URL}/submit", json={"version": version})
    assert incomplete.status_code == 422
    assert incomplete.json()["missing_fields"] == list(REQUIRED)

    version = (await _save(client, version, REQUIRED))["version"]
    await login(client, seed.QA)
    assert (await client.post(f"{URL}/submit", json={"version": version})).status_code == 403

    await login(client, seed.ENGINEER)
    response = await client.post(f"{URL}/submit", json={"version": version})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == wf.RCA_REVIEW
    assert body["status_label"] == "품질 담당자 검토 중"
    assert body["can_edit"] is False

    async with database.transaction() as session:
        report = await session.scalar(select(RcaReport))
        assert report is not None and report.ended_at is not None
        rows = list(await session.scalars(select(Notification)))
    assert [(n.recipient_id, n.notification_type) for n in rows] == [(seed.QA, "RCA 보고서")]
    await login(client, seed.QA)
    [item] = (await client.get("/api/v1/notifications")).json()["items"]
    assert item["target"]["incident_id"] == seed.INCIDENT
    assert item["popup_title"] == f"Batch {item['target']['batch_no']} RCA 보고서 검토 요청"
    await login(client, seed.ENGINEER)

    again = await client.post(f"{URL}/submit", json={"version": body["version"]})
    assert again.status_code == 409
    edit = await client.patch(
        URL, json={"version": body["version"], "fields": {"limitations": "x"}}
    )
    assert edit.status_code == 409

    # 품질 담당자는 알림 센터에서 받는다. 배치를 맡지 않은 품질 담당자에게는 없음
    await login(client, seed.QA)
    items = (await client.get("/api/v1/notifications")).json()["items"]
    assert [(i["type_label"], i["target"]["batch_no"]) for i in items] == [
        ("RCA 보고서 검토 요청", "B8")
    ]
    assert items[0]["yield_detail"] is None
    await login(client, seed.OTHER_QA)
    assert (await client.get("/api/v1/notifications")).json()["items"] == []


async def test_submit_without_root_causes(client: AsyncClient, database: Database) -> None:
    """채택 원인이 없으면 발송을 막는다 → 상태는 그대로라 RCA를 다시 분석할 수 있다."""
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(delete(RcaRootCause))
    await login(client, seed.ENGINEER)
    version = (await _report(client))["version"]
    body = await _save(client, version, REQUIRED)
    assert body["missing_fields"] == ["root_causes"]

    response = await client.post(f"{URL}/submit", json={"version": body["version"]})
    assert response.status_code == 422
    assert response.json()["missing_fields"] == ["root_causes"]
    async with database.transaction() as session:
        incident = await session.get(IncidentReport, seed.INCIDENT)
        assert incident is not None and incident.status == wf.RCA_WRITING
        assert list(await session.scalars(select(Notification))) == []


@pytest.mark.usefixtures("fake_registry")  # 승인 뒤 자동 시작: CAPA 에이전트 없음 → 로그만
async def test_qa_approves_rca_report(client: AsyncClient, database: Database) -> None:
    await _prepare(database, status=wf.RCA_REVIEW)
    await login(client, seed.ENGINEER)
    version = (await _report(client))["version"]
    assert (await client.post(f"{URL}/approve", json={"version": version})).status_code == 403
    await login(client, seed.OTHER_QA)
    assert (await client.post(f"{URL}/approve", json={"version": version})).status_code == 403

    await login(client, seed.QA)
    assert (await _report(client))["can_approve"] is True
    response = await client.post(f"{URL}/approve", json={"version": version})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == wf.CAPA_WRITING
    assert body["status_label"] == "승인 완료"
    assert body["documents"][2]["status_label"] == "초안 생성 대기"

    async with database.transaction() as session:
        incident = await session.get(IncidentReport, seed.INCIDENT)
        assert incident is not None and incident.status == wf.CAPA_WRITING
    again = await client.post(f"{URL}/approve", json={"version": body["version"]})
    assert again.status_code == 409
