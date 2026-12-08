"""유효성 평가 조회(읽기 전용, 평가는 CAPA Agent가 씀) — 실제 PostgreSQL 18 (testcontainers)."""

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from app.db import Database
from app.models import CapaAction, CapaEffectivenessReview, IncidentReport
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
    assert body["status_label"] == "조치 수행 후 평가"
    assert body["capa_running"] is False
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
    await _view(client)


async def test_effectiveness_not_found_without_capa(
    client: AsyncClient, database: Database
) -> None:
    await seed.prepare_incident(database, status=wf.CAPA_RUNNING)
    await login(client, seed.QA)
    assert (await client.get(URL)).status_code == 404


async def test_effectiveness_is_read_only(client: AsyncClient, database: Database) -> None:
    """평가는 CAPA Agent가 쓴다. 화면은 저장·승인하지 않는다."""
    await _prepare(database)
    await login(client, seed.QA)
    assert (await client.patch(URL, json={"overall_judgment": "효과적"})).status_code == 405
    assert (await client.post(f"{URL}/approve")).status_code in (404, 405)


async def test_effectiveness_after_agent_evaluation(
    client: AsyncClient, database: Database
) -> None:
    """Agent가 평가를 끝내면 사건은 완료보고서 작성 중이고 평가 보고서는 평가 완료."""
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == seed.INCIDENT)
            .values(status=wf.COMPLETION_WRITING)
        )
    await login(client, seed.QA)
    assert (await _view(client))["status_label"] == "평가 완료"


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
