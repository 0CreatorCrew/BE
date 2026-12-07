"""유효성 평가 조회·임시 저장·평가 완료(→ 완료보고서 초안) — 실제 PostgreSQL 18 (testcontainers)."""

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.db import Database
from app.models import CapaAgentRun, CapaEffectivenessReview, CompletionReport
from app.services import report_workflow as wf
from tests.db import report_seed as seed
from tests.db.accounts import login

pytestmark = pytest.mark.anyio

URL = f"/api/v1/capa/{seed.INCIDENT}/effectiveness"


async def _prepare(db: Database) -> None:
    await seed.prepare_incident(db, status=wf.CAPA_RUNNING)
    await seed.add_rca(db)
    await seed.add_capa(db)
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
    assert body["status_label"] == "평가 중"
    assert (body["can_edit"], body["can_approve"]) == (True, True)
    assert [(p["batch_no"], p["phase"]) for p in body["yield_chart"]] == [
        ("B5", "조치 전"),
        ("B6", "조치 전"),
        ("B7", "조치 전"),
        ("B8", "일탈"),
        ("B9", "조치 후"),
    ]
    assert body["yield_chart"][3]["yield_pct"] == "96.506"
    assert [a["action_id"] for a in body["applied_actions"]] == ["CA-R1-01"]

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

    await login(client, seed.ENGINEER)
    assert (await _view(client))["can_edit"] is False


async def test_effectiveness_not_found_without_capa(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_RUNNING)
    await login(client, seed.QA)
    assert (await client.get(URL)).status_code == 404


async def test_save_and_complete_review(client: AsyncClient, database: Database) -> None:
    await _prepare(database)
    await login(client, seed.QA)
    version = (await _view(client))["version"]

    response = await client.patch(
        URL,
        json={
            "version": version,
            "evidence_summary": "조치 후 B9 시동 폐기 6000정",
            "overall_judgment": "효과적",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["review"]["overall_judgment"] == "효과적"
    assert body["missing_fields"] == ["review_opinion"]
    version = body["version"]

    assert (
        await client.patch(URL, json={"version": version, "overall_judgment": "좋음"})
    ).status_code == 422

    incomplete = await client.post(f"{URL}/approve", json={"version": version})
    assert incomplete.status_code == 422
    assert incomplete.json()["missing_fields"] == ["review_opinion"]

    version = (
        await client.patch(
            URL, json={"version": version, "review_opinion": "합격기준 충족, 재발 없음"}
        )
    ).json()["version"]
    await login(client, seed.OTHER_QA)
    assert (await client.post(f"{URL}/approve", json={"version": version})).status_code == 403

    await login(client, seed.QA)
    response = await client.post(f"{URL}/approve", json={"version": version})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == wf.COMPLETION_WRITING
    assert body["status_label"] == "평가 완료"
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
    assert report is not None
    assert (report.writer_id, report.final_disposition, report.qa_approved_at) == (
        seed.QA,
        "",
        None,
    )
    assert review is not None and review.review_opinion == "합격기준 충족, 재발 없음"

    again = await client.post(f"{URL}/approve", json={"version": body["version"]})
    assert again.status_code == 409
    edit = await client.patch(URL, json={"version": body["version"], "review_opinion": "x"})
    assert edit.status_code == 409


async def test_complete_blocked_while_capa_agent_runs(
    client: AsyncClient, database: Database
) -> None:
    """Agent가 평가를 쓰는 중에 완료하면 그 결과가 버려지므로 409. 끝나면 완료할 수 있다."""
    await _prepare(database)
    async with database.transaction() as session:
        session.add(CapaAgentRun(run_id=uuid4(), rca_id=seed.RCA, run_no=1, status="running"))
    await login(client, seed.QA)
    body = await _view(client)
    version = (
        await client.patch(
            URL,
            json={
                "version": body["version"],
                "review_opinion": "재발 없음",
                "overall_judgment": "효과적",
            },
        )
    ).json()["version"]

    body = await _view(client)
    assert (body["capa_running"], body["can_approve"]) == (True, False)
    running = await client.post(f"{URL}/approve", json={"version": version})
    assert running.status_code == 409
    assert running.json()["code"] == "capa_running"

    async with database.transaction() as session:
        await session.execute(update(CapaAgentRun).values(status="done"))
    body = await _view(client)
    assert (body["capa_running"], body["can_approve"]) == (False, True)
    done = await client.post(f"{URL}/approve", json={"version": version})
    assert done.status_code == 200, done.text
