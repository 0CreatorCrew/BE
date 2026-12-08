"""완료보고서 편집·작성 완료(사건 종결)와 사건 전체 흐름 — 실제 PostgreSQL 18 + 대본 RCA 그래프.

`test_full_lifecycle`: 수율 일탈 → 발생보고서 승인 → RCA(대본 그래프) → 품질 담당자에게 보내기
→ RCA 승인 → CAPA Agent(대본 LLM) → CAPA 승인 → 조치 수행(시드) → CAPA Agent 유효성 평가
→ 유효성 평가 승인 → CAPA 보고서 승인 → 완료보고서 저장·작성 완료 → 종결.
단계마다 필수 알림이 순서대로 도착한다.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.config import get_settings
from app.db import Database
from app.models import CapaAction, CapaPlan, CompletionReport, IncidentReport, RcaReport
from app.schemas.notification import NotificationItem, NotificationStreamEvent
from app.services import report_workflow as wf
from app.services.capa_agent_service import capa_runs
from app.services.notification_service import NotificationService
from app.services.rca_service import rca_runs
from tests.db import report_seed as seed
from tests.db.accounts import login
from tests.db.test_demo import demo_registry  # noqa: F401 (fixture)

pytestmark = pytest.mark.anyio

URL = f"/api/v1/completion/{seed.INCIDENT}"
COMPLETION_NO = "CR-2021-0122-851"


async def _prepare(db: Database) -> None:
    """완료보고서 작성 중: RCA·CAPA(조치 완료)·유효성 평가·CAPA 보고서 승인·완료보고서 초안까지."""
    await seed.prepare_incident(db, status=wf.COMPLETION_WRITING)
    await seed.add_rca(db)
    await seed.add_capa(db, action_statuses=("완료", "완료"))
    async with db.transaction() as session:
        await session.execute(
            update(CapaPlan).values(
                report_approver_id=seed.QA, report_approved_at=datetime(2021, 3, 2, 8)
            )
        )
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


async def _ok(client: AsyncClient, method: str, url: str, body: dict | None = None) -> dict:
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

    for fields in ({"final_disposition": "출하 보류 및 격리"}, {"qa_review_comment": None}):
        bad = await client.patch(URL, json=fields)
        assert bad.status_code == 422, fields
    incomplete = await client.post(f"{URL}/approve")
    assert incomplete.status_code == 422
    await login(client, seed.ENGINEER)
    forbidden = await client.patch(URL, json={"qa_review_comment": "x"})
    assert forbidden.status_code == 403
    assert (await client.post(f"{URL}/approve")).status_code == 403
    assert await seed.notices(database) == []

    await login(client, seed.QA)
    before = body["updated_at"]
    body = await _ok(
        client,
        "PATCH",
        URL,
        {"final_disposition": "출하 승인", "qa_review_comment": "조치 유효"},
    )
    assert body["updated_at"] > before
    assert body["missing_fields"] == []
    assert body["sections"]["qa_review"]["filled"] is True

    body = await _ok(client, "POST", f"{URL}/approve")
    assert (body["status"], body["status_label"]) == (wf.CLOSED, "종결")
    assert body["sections"]["qa_review"]["qa_approver"]["person_id"] == seed.QA
    assert body["sections"]["qa_review"]["qa_approved_at"] is not None
    assert (body["can_edit"], body["can_approve"]) == (False, False)

    again = await client.post(f"{URL}/approve")
    assert again.status_code == 409
    edit = await client.patch(URL, json={"qa_review_comment": "y"})
    assert edit.status_code == 409
    assert await seed.notices(database) == [("완료보고서 승인", seed.ENGINEER)]


async def test_completion_waits_for_capa_report_approval(
    client: AsyncClient, database: Database
) -> None:
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(CapaPlan).values(report_approver_id=None, report_approved_at=None)
        )
    await login(client, seed.QA)

    body = await _get(client, URL)
    assert (body["can_edit"], body["can_approve"]) == (True, False)
    # 필수 칸이 비었어도(422) CAPA 보고서 승인을 먼저 알려 준다
    for fields in ({}, {"final_disposition": "출하 승인", "qa_review_comment": "조치 유효"}):
        await _ok(client, "PATCH", URL, fields)
        blocked = await client.post(f"{URL}/approve")
        assert (blocked.status_code, blocked.json()["code"]) == (409, "capa_report_pending")
    assert (await _get(client, URL))["status"] == wf.COMPLETION_WRITING
    assert await seed.notices(database) == []

    await _ok(client, "POST", f"/api/v1/capa/{seed.INCIDENT}/report/approve")
    assert (await _get(client, URL))["can_approve"] is True
    assert (await _ok(client, "POST", f"{URL}/approve"))["status"] == wf.CLOSED
    assert await seed.notices(database) == [
        ("CAPA 보고서 승인", seed.ENGINEER),
        ("완료보고서 승인", seed.ENGINEER),
    ]


async def test_completion_not_found_before_effectiveness(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_RUNNING)
    await login(client, seed.QA)
    assert (await client.get(URL)).status_code == 404


type Received = dict[int, list[NotificationItem]]


@asynccontextmanager
async def _connected(db: Database) -> AsyncIterator[Received]:
    """공정 엔지니어·품질 담당자가 알림 SSE에 접속해 있는 동안 받은 알림."""
    service = NotificationService(
        db, get_settings().model_copy(update={"NOTIFICATION_POLL_SECONDS": 0.05})
    )
    received: Received = {seed.ENGINEER: [], seed.QA: []}

    async def listen(person_id: int, stream: AsyncIterator[NotificationStreamEvent | None]) -> None:
        async with aclosing(stream):
            async for event in stream:
                if event is not None:
                    received[person_id].append(event.content)

    tasks = [asyncio.create_task(listen(p, await service.watch(p))) for p in received]
    try:
        yield received
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _wait_for(received: Received, counts: dict[int, int]) -> None:
    async with asyncio.timeout(5):
        while any(len(received[p]) < n for p, n in counts.items()):
            await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)  # 더 오는 알림이 없는지


@pytest.mark.usefixtures("demo_registry")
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
    async with _connected(database) as received:
        await _run_to_close(client, database)
        await _wait_for(
            received,
            {seed.ENGINEER: len(seed.ENGINEER_ALERTS), seed.QA: len(seed.QA_ALERTS)},
        )

    # 접속 중(SSE)에 받은 알림과 알림 센터 목록이 같고, 정해진 순서다
    for person_id, expected in (
        (seed.ENGINEER, seed.ENGINEER_ALERTS),
        (seed.QA, seed.QA_ALERTS),
    ):
        pushed = received[person_id]
        assert [(n.type_label, n.target.report) for n in pushed] == expected
        assert {n.target.incident_id for n in pushed} == {seed.INCIDENT}
        await login(client, person_id)
        items = (await _get(client, "/api/v1/notifications"))["items"]  # 최신순
        assert [n["notification_id"] for n in reversed(items)] == [
            n.notification_id for n in pushed
        ]
    for person_id in (seed.OTHER_ENGINEER, seed.OTHER_QA):  # 배치를 맡지 않은 사람
        await login(client, person_id)
        assert (await _get(client, "/api/v1/notifications"))["items"] == []


async def _approve_once(client: AsyncClient, database: Database, url: str) -> dict:
    """승인하고 다시 요청한다. 다시 요청하면 409이고 알림이 늘지 않는다."""
    body = await _ok(client, "POST", url)
    before = await seed.notices(database)
    assert (await client.post(url)).status_code == 409, url
    # 승인 뒤 도는 Agent의 알림은 늘 수 있다. 같은 알림이 두 번 생기지는 않는다
    after = await seed.notices(database)
    assert after[: len(before)] == before and len(set(after)) == len(after)
    return body


async def _run_to_close(client: AsyncClient, database: Database) -> None:
    incident = f"/api/v1/incidents/{seed.INCIDENT}"
    rca = f"/api/v1/rca/{seed.INCIDENT}"
    capa = f"/api/v1/capa/{seed.INCIDENT}"

    # 1. 수율 일탈 감지 → 공정 엔지니어: 발생보고서 승인 → RCA 자동 실행
    detected = await client.post(
        "/api/v1/notifications/yield-events",
        json={
            "notification_type": "수율 일탈",
            "order_id": seed.INCIDENT_ORDER,
            "step_no": seed.STEP,
            "yield_pct": "96.506",
            "recipient_ids": [seed.ENGINEER, seed.QA],
        },
    )
    assert detected.status_code == 201, detected.text
    await login(client, seed.ENGINEER)
    await _ok(client, "POST", f"{incident}/approve")
    await rca_runs.wait(seed.INCIDENT)

    # 2. 공정 엔지니어: 다시 분석해도 알림은 그대로 → Agent가 필수 칸을 채운 보고서를 보내기
    before = await seed.notices(database)
    assert before[2:] == [("RCA 완료", seed.ENGINEER), ("RCA 완료", seed.QA)]
    await _ok(client, "POST", rca)
    await rca_runs.wait(seed.INCIDENT)
    assert await seed.notices(database) == before
    report = await _get(client, f"{rca}/report")
    assert report["status"] == wf.RCA_WRITING
    report = await _ok(client, "POST", f"{rca}/report/submit")
    assert await seed.notices(database) == before

    # 3. 품질 담당자: RCA 승인 → CAPA Agent가 CAPA 보고서 작성
    await login(client, seed.QA)
    report = await _approve_once(client, database, f"{rca}/report/approve")
    assert report["status"] == wf.CAPA_WRITING
    async with database.transaction() as session:
        rca_id = await session.scalar(select(RcaReport.rca_id))
    assert rca_id is not None
    await capa_runs.wait(rca_id)

    # 4. 품질 담당자: CAPA 승인(조치 시작)
    plan = await _approve_once(client, database, f"{capa}/approve")
    assert plan["status"] == wf.CAPA_RUNNING

    # 5. 조치 수행(시드) → CAPA Agent 유효성 평가 → 품질 담당자 저장·승인
    async with database.transaction() as session:
        await session.execute(update(CapaAction).values(status="완료"))
    await _ok(client, "POST", capa)
    await capa_runs.wait(rca_id)
    review = await _get(client, f"{capa}/effectiveness")
    assert [p["phase"] for p in review["yield_chart"]][-2:] == ["일탈", "조치 후"]
    await _ok(
        client,
        "PATCH",
        f"{capa}/effectiveness",
        {"review_opinion": "재발 없음", "overall_judgment": "효과적"},
    )
    review = await _approve_once(client, database, f"{capa}/effectiveness/approve")
    assert review["status"] == wf.COMPLETION_WRITING

    # 6. 품질 담당자: CAPA 보고서 승인 → 완료보고서 작성 완료 → 사건 종결
    await _approve_once(client, database, f"{capa}/report/approve")
    closing = await _ok(
        client,
        "PATCH",
        URL,
        {
            "final_disposition": "출하 승인",
            "qa_review_comment": "CAPA 유효, 종결",
        },
    )
    closing = await _approve_once(client, database, f"{URL}/approve")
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
