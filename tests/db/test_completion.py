"""완료보고서 편집·작성 완료(사건 종결)와 사건 전체 흐름 — 실제 PostgreSQL 18 + 대본 RCA 그래프.

`test_full_lifecycle`: 발생보고서 승인 → RCA(대본 그래프) → 품질 담당자에게 보내기 → RCA 승인
→ CAPA 초안(시드) 작성 완료 → 조치 완료(DB 기록) → 유효성 평가 완료 → 완료보고서 작성 완료 → 종결.
"""

from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.db import Database
from app.models import CapaAction, CompletionReport, IncidentReport, RcaReport
from app.services import report_workflow as wf
from app.services.rca_service import rca_runs
from tests.db import report_seed as seed
from tests.db.accounts import login
from tests.db.test_rca import rca_registry  # noqa: F401 (fixture)

pytestmark = pytest.mark.anyio

URL = f"/api/v1/completion/{seed.INCIDENT}"
COMPLETION_NO = "CR-2021-0122-851"


async def _prepare(db: Database) -> None:
    """완료보고서 작성 중: RCA·CAPA(조치 완료)·유효성 평가·완료보고서 초안까지."""
    await seed.prepare_incident(db, status=wf.COMPLETION_WRITING)
    await seed.add_rca(db)
    await seed.add_capa(db, action_statuses=("완료", "완료"))
    async with db.transaction() as session:
        session.add(
            CompletionReport(
                incident_id=seed.INCIDENT,
                completion_no=COMPLETION_NO,
                written_at=datetime(2021, 3, 2, 9),
                final_disposition="",
                qa_review_comment="",
                writer_id=seed.QA,
            )
        )


async def _get(client: AsyncClient, url: str) -> dict:
    response = await client.get(url)
    assert response.status_code == 200, response.text
    return response.json()


async def _ok(client: AsyncClient, method: str, url: str, body: dict) -> dict:
    response = await client.request(method, url, json=body)
    assert response.status_code in (200, 202), (url, response.text)
    return response.json()


async def test_completion_report_closes_incident(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.QA)

    body = await _get(client, URL)
    assert (body["completion_no"], body["status_label"]) == (COMPLETION_NO, "품질 담당자 작성 중")
    assert (body["can_edit"], body["can_approve"]) == (True, True)
    assert body["missing_fields"] == ["final_disposition", "qa_review_comment"]
    sections = body["sections"]
    assert [d["document_no"] for d in sections["basic"]["linked_documents"]] == [
        seed.INCIDENT_NO,
        seed.RCA_NO,
        seed.CAPA_NO,
    ]
    assert [c["label"] for c in sections["causes"]["root_causes"]] == ["R1"]
    assert [a["action_id"] for a in sections["actions"]["actions"]] == ["CA-R1-01", "PA-R1-01"]
    assert sections["qa_review"]["final_disposition"] is None
    version = body["version"]

    for fields in ({"final_disposition": "출하 보류 및 격리"}, {"qa_review_comment": None}):
        bad = await client.patch(URL, json={"version": version, **fields})
        assert bad.status_code == 422, fields
    incomplete = await client.post(f"{URL}/approve", json={"version": version})
    assert incomplete.status_code == 422
    await login(client, seed.ENGINEER)
    forbidden = await client.patch(URL, json={"version": version, "qa_review_comment": "x"})
    assert forbidden.status_code == 403

    await login(client, seed.QA)
    body = await _ok(
        client,
        "PATCH",
        URL,
        {"version": version, "final_disposition": "출하 승인", "qa_review_comment": "조치 유효"},
    )
    assert body["missing_fields"] == []
    assert body["sections"]["qa_review"]["filled"] is True

    body = await _ok(client, "POST", f"{URL}/approve", {"version": body["version"]})
    assert (body["status"], body["status_label"]) == (wf.CLOSED, "종결")
    assert body["sections"]["qa_review"]["qa_approver"]["person_id"] == seed.QA
    assert body["sections"]["qa_review"]["qa_approved_at"] is not None
    assert (body["can_edit"], body["can_approve"]) == (False, False)

    again = await client.post(f"{URL}/approve", json={"version": body["version"]})
    assert again.status_code == 409
    edit = await client.patch(URL, json={"version": body["version"], "qa_review_comment": "y"})
    assert edit.status_code == 409


async def test_completion_not_found_before_effectiveness(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_RUNNING)
    await login(client, seed.QA)
    assert (await client.get(URL)).status_code == 404


@pytest.mark.usefixtures("rca_registry")
async def test_full_lifecycle(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(
        database,
        reported_at=datetime(2021, 1, 22, 10),
        department="생산1팀",
        reporter_id=seed.ENGINEER,
        initial_action="타정기 2 정지, 배치 격리",
        initial_action_from=datetime(2021, 1, 22, 9),
        initial_action_person_id=seed.ENGINEER,
        disposition="출하 보류 및 격리",
    )
    await seed.add_followup_batch(database)
    incident = f"/api/v1/incidents/{seed.INCIDENT}"
    rca = f"/api/v1/rca/{seed.INCIDENT}/report"
    capa = f"/api/v1/capa/{seed.INCIDENT}"

    # 1. 공정 엔지니어: 발생보고서 승인 → RCA 자동 실행
    await login(client, seed.ENGINEER)
    version = (await _get(client, f"{incident}/report"))["version"]
    await _ok(client, "POST", f"{incident}/approve", {"version": version})
    await rca_runs.wait(seed.INCIDENT)

    # 2. 공정 엔지니어: RCA 보고서 필수 칸 채우고 품질 담당자에게 보내기
    report = await _get(client, rca)
    assert report["status"] == wf.RCA_WRITING
    report = await _ok(
        client,
        "PATCH",
        rca,
        {"version": report["version"], "fields": {"department": "생산1팀"}},
    )
    report = await _ok(client, "POST", f"{rca}/submit", {"version": report["version"]})

    # 3. 품질 담당자: 알림 확인 → RCA 승인
    await login(client, seed.QA)
    notices = (await client.get("/api/v1/notifications")).json()["items"]
    assert [n["notification_type"] for n in notices] == ["RCA 보고서"]
    report = await _ok(client, "POST", f"{rca}/approve", {"version": report["version"]})
    assert report["status"] == wf.CAPA_WRITING

    # 4. CAPA 초안(범위 밖: 시드) → 품질 담당자 작성 완료
    async with database.transaction() as session:
        rca_id = await session.scalar(select(RcaReport.rca_id))
    assert rca_id is not None
    await seed.add_capa(database, rca_id=rca_id)
    await seed.add_eval_batch(database, rca_id=rca_id)
    plan = await _get(client, capa)
    plan = await _ok(client, "POST", f"{capa}/approve", {"version": plan["version"]})
    assert plan["status"] == wf.CAPA_RUNNING

    # 5. 조치 수행 결과가 DB에 기록됨 → 유효성 평가 완료
    async with database.transaction() as session:
        await session.execute(update(CapaAction).values(status="완료"))
    review = await _get(client, f"{capa}/effectiveness")
    assert review["actions_done"] is True
    assert [p["phase"] for p in review["yield_chart"]][-2:] == ["일탈", "조치 후"]
    review = await _ok(
        client,
        "PATCH",
        f"{capa}/effectiveness",
        {"version": review["version"], "review_opinion": "재발 없음", "overall_judgment": "효과적"},
    )
    review = await _ok(
        client, "POST", f"{capa}/effectiveness/approve", {"version": review["version"]}
    )

    # 6. 완료보고서 작성 완료 → 사건 종결
    closing = await _get(client, URL)
    closing = await _ok(
        client,
        "PATCH",
        URL,
        {
            "version": closing["version"],
            "final_disposition": "출하 승인",
            "qa_review_comment": "CAPA 유효, 종결",
        },
    )
    closing = await _ok(client, "POST", f"{URL}/approve", {"version": closing["version"]})
    assert closing["status"] == wf.CLOSED

    lifecycle = await _get(client, f"{incident}/lifecycle")
    assert [s["state"] for s in lifecycle["stages"]] == ["done"] * 4
    assert [d["status_label"] for d in lifecycle["documents"]] == [
        "공정 엔지니어 확인 완료",
        "승인 완료",
        "승인 완료",
        "평가 완료",
        "종결",
    ]
    listing = (await client.get("/api/v1/incidents", params={"pending_only": True})).json()
    assert listing["total"] == 0
    async with database.transaction() as session:
        closed = await session.get(IncidentReport, seed.INCIDENT)
    assert closed is not None and closed.status == wf.CLOSED
