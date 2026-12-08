"""유효성 평가 조회·임시 저장·승인(→ 완료보고서 초안) — 실제 PostgreSQL 18 (testcontainers)."""

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.db import Database
from app.models import (
    CapaAction,
    CapaAgentRun,
    CapaEffectivenessReview,
    CompletionReport,
    Notification,
)
from app.services import report_workflow as wf
from tests.db import report_seed as seed
from tests.db.accounts import login

pytestmark = pytest.mark.anyio

URL = f"/api/v1/capa/{seed.INCIDENT}/effectiveness"
DONE = ("완료", "완료")


async def _prepare(db: Database, action_statuses: tuple[str, str] = ("진행 중", "미착수")) -> None:
    await seed.prepare_incident(db, status=wf.CAPA_RUNNING)
    await seed.add_rca(db)
    await seed.add_capa(db, action_statuses=action_statuses)
    await seed.add_data_source(db)
    await seed.add_followup_batch(db)
    await seed.add_eval_batch(db)


async def _view(client: AsyncClient) -> dict:
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    return response.json()


async def test_effectiveness_view(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.QA)

    body = await _view(client)
    assert body["status_label"] == "조치 수행 후 평가"
    assert (body["can_edit"], body["can_approve"], body["capa_running"]) == (True, False, False)
    assert body["pending_actions"] == ["CA-R1-01", "PA-R1-01"]
    assert body["missing_fields"] == ["review_opinion", "overall_judgment"]
    assert [(p["batch_no"], p["phase"]) for p in body["yield_chart"]] == [
        ("B5", "조치 전"),
        ("B6", "조치 전"),
        ("B7", "조치 전"),
        ("B8", "일탈"),
        ("B9", "조치 후"),
    ]
    assert body["yield_chart"][3]["yield_pct"] == "96.506"
    assert [
        (a["action_id"], a["criteria_basis"], a["effectiveness"]) for a in body["applied_actions"]
    ] == [("CA-R1-01", None, "유효"), ("PA-R1-01", None, "유효")]
    assert body["recurrence"] is None  # 평가 전

    [card] = body["metrics"]  # 보류 행은 카드 없음
    assert (card["variable"], card["label"], card["cause_labels"]) == (
        "startup_waste_count",
        "셋업 폐기",
        ["R1"],
    )
    assert (card["before"], card["after"], card["met"]) == (24254, 6000, None)
    assert card["acceptance_criteria"] == ["시동 폐기 10000정 이하"]
    kinds = [e["kind"] for e in body["evidence"]]
    assert kinds == ["batch_record", "loss_record", "batch_record", "loss_record", "rca_report"]
    assert body["review"]["overall_judgment"] is None

    await login(client, seed.ENGINEER)  # 조회는 로그인만
    assert (await _view(client))["can_edit"] is False


async def test_effectiveness_not_found_without_capa(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_RUNNING)
    await login(client, seed.QA)
    assert (await client.get(URL)).status_code == 404


async def test_save_and_approve_review(client: AsyncClient, database: Database) -> None:
    await _prepare(database, DONE)
    await login(client, seed.QA)
    before = (await _view(client))["updated_at"]

    draft = {"evidence_summary": "조치 후 B9 시동 폐기 6000정", "overall_judgment": "효과적"}
    response = await client.patch(URL, json=draft)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["updated_at"] > before
    assert body["review"]["overall_judgment"] == "효과적"
    assert body["missing_fields"] == ["review_opinion"]
    assert (await client.patch(URL, json=draft)).json()["updated_at"] == body["updated_at"]

    assert (await client.patch(URL, json={"overall_judgment": "좋음"})).status_code == 422

    incomplete = await client.post(f"{URL}/approve")
    assert incomplete.status_code == 422
    assert incomplete.json()["missing_fields"] == ["review_opinion"]

    opinion = {"review_opinion": "합격기준 충족, 재발 없음"}
    assert (await client.patch(URL, json=opinion)).status_code == 200
    for person in (seed.OTHER_QA, seed.ENGINEER):
        await login(client, person)
        assert (await client.patch(URL, json=opinion)).status_code == 403
        assert (await client.post(f"{URL}/approve")).status_code == 403

    await login(client, seed.QA)
    response = await client.post(f"{URL}/approve")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == wf.COMPLETION_WRITING
    assert body["status_label"] == "평가 완료"
    assert (body["can_edit"], body["can_approve"]) == (False, False)
    assert body["review"]["reviewer"]["person_id"] == seed.QA
    assert body["review"]["approved_at"] is not None
    completion = body["documents"][4]
    assert (completion["document_no"], completion["status_label"]) == (
        "CR-2021-0122-851",
        "품질 담당자 작성 중",
    )

    async with database.transaction() as session:
        report = await session.scalar(select(CompletionReport))
        review = await session.get(CapaEffectivenessReview, seed.CAPA)
        notices = list(await session.scalars(select(Notification)))
    assert report is not None
    assert (report.writer_id, report.final_disposition, report.qa_approved_at) == (
        seed.QA,
        None,
        None,
    )
    assert review is not None and review.review_opinion == "합격기준 충족, 재발 없음"
    assert [(n.notification_type, n.recipient_id) for n in notices] == [("완료 보고서", seed.QA)]

    again = await client.post(f"{URL}/approve")
    assert again.status_code == 409
    edit = await client.patch(URL, json={"review_opinion": "x"})
    assert edit.status_code == 409


async def test_approve_blocked_until_every_action_is_done(
    client: AsyncClient, database: Database
) -> None:
    """조치가 남아 있으면 저장은 되지만 승인은 409."""
    await _prepare(database, ("완료", "진행 중"))
    await login(client, seed.QA)
    saved = await client.patch(
        URL, json={"review_opinion": "재발 없음", "overall_judgment": "효과적"}
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert (body["can_edit"], body["can_approve"], body["actions_done"]) == (True, False, False)
    assert body["pending_actions"] == ["PA-R1-01"]

    blocked = await client.post(f"{URL}/approve")
    assert (blocked.status_code, blocked.json()["code"]) == (409, "capa_actions_pending")


async def test_approve_blocked_while_capa_agent_runs(
    client: AsyncClient, database: Database
) -> None:
    """Agent가 평가를 쓰는 중에 승인하면 그 결과가 버려지므로 409. 끝나면 승인할 수 있다."""
    await _prepare(database, DONE)
    async with database.transaction() as session:
        session.add(CapaAgentRun(run_id=uuid4(), rca_id=seed.RCA, run_no=1, status="running"))
    await login(client, seed.QA)
    saved = await client.patch(
        URL, json={"review_opinion": "재발 없음", "overall_judgment": "효과적"}
    )
    assert saved.status_code == 200, saved.text

    body = await _view(client)
    assert (body["capa_running"], body["can_approve"]) == (True, False)
    running = await client.post(f"{URL}/approve")
    assert (running.status_code, running.json()["code"]) == (409, "capa_running")

    async with database.transaction() as session:
        await session.execute(update(CapaAgentRun).values(status="done"))
    body = await _view(client)
    assert (body["capa_running"], body["can_approve"]) == (False, True)
    done = await client.post(f"{URL}/approve")
    assert done.status_code == 200, done.text


async def test_review_not_found_without_capa(client: AsyncClient, database: Database) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_RUNNING)
    await login(client, seed.QA)
    assert (await client.patch(URL, json={"review_opinion": "x"})).status_code == 404
    assert (await client.post(f"{URL}/approve")).status_code == 404


async def test_effectiveness_shows_recurrence_and_criteria_basis(
    client: AsyncClient, database: Database
) -> None:
    """평가가 끝나면 재발 확인(모든 조치 공통)과 조치별 기준 성격·판정을 보여 준다."""
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(CapaAction)
            .where(CapaAction.action_type == "예방조치")
            .values(criteria_basis="기록·절차", effectiveness="판단 보류")
        )
        session.add(CapaEffectivenessReview(capa_id=seed.CAPA, overall_judgment="추가 관찰"))
    await login(client, seed.QA)

    body = await _view(client)
    assert body["recurrence"]["effectiveness"] == "유효"  # B9 98.9% ≥ 하한, B8보다 높음
    assert [(a["criteria_basis"], a["effectiveness"]) for a in body["applied_actions"]] == [
        (None, "유효"),
        ("기록·절차", "판단 보류"),
    ]
    assert body["review"]["overall_judgment"] == "추가 관찰"
