"""물어보기 × 시연 데이터(dump.sql) — 지난 사건("저번에…")과 사건 진행 상황을 실제 데이터로.

빈 postgres:18에 schema.sql → dump.sql을 넣고(717 종결) 시연 API로 851을 적재한 상태에서,
서비스가 그래프에 넘기는 사건 목록과 사건 툴의 선택을 확인한다 (LLM 없음).
"""

from typing import Any

import pytest
from httpx import AsyncClient

from app.agents.tools.case_tools import find_cases, incident_status, similar_cases
from app.db import Database
from app.repositories.incident_repository import IncidentRepository
from app.schemas.auth import UserProfile
from app.services import chat_service
from app.services import report_workflow as wf
from app.services.rca_service import rca_runs
from tests.db.test_rca import rca_registry  # noqa: F401 (fixture)
from tests.db.test_seed import (  # noqa: F401
    SeedDb,
    _load_demo,
    _login,
    _ok,
    seed_database,
    seed_db,
)

pytestmark = pytest.mark.anyio


async def _cases(db: Database) -> list[dict[str, Any]]:
    async for session in db.session():
        return await chat_service.load_cases(IncidentRepository(session))
    raise AssertionError("no session")


async def test_last_deviation_is_717_while_851_is_open(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811 (fixture)
    seed_database: Database,  # noqa: F811 (fixture)
) -> None:
    """'저번에 수율이 떨어졌을 때 원인이 뭐였어?' — 더 최근인 851이 아니라 종결된 717."""
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")

    cases = await _cases(seed_database)
    result = find_cases(cases, past_only=True)

    [case] = result["cases"]
    assert (case["incident_no"], case["batch_no"]) == ("INC-SIM-17-717", "717")
    assert case["occurred_at"].startswith("2026-08-26")
    assert (case["yield_pct"], case["yield_lower_limit"]) == (94.217, 95.0)
    assert case["closed"] and case["rca_approved"]
    assert [(c["cause"], c["category_6m"]) for c in case["root_causes"]] == [("R1", "방법")]
    assert [a["action_id"] for a in case["capa_actions"]] == ["CA-R1-01", "PA-R1-01"]
    assert result["in_progress"] == []
    [open_case] = [c for c in cases if not c["closed"]]
    assert open_case["batch_no"] == "851"
    assert open_case["occurred_at"] > case["occurred_at"]


async def test_last_deviation_is_717_until_851_is_closed(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811 (fixture)
    seed_database: Database,  # noqa: F811 (fixture)
) -> None:
    """851의 RCA가 승인돼도(CAPA·완료보고서 단계) 종결 전에는 717, 종결되면 851."""
    seed_db.load()
    await _login(client, "pro")
    incident_id = (await _load_demo(client, "851"))["incident_id"]

    latest = {}
    for status in (wf.CAPA_WRITING, wf.CAPA_RUNNING, wf.COMPLETION_WRITING, wf.CLOSED):
        seed_db.rows(
            f"UPDATE incident_report SET status = '{status}'"
            f" WHERE incident_id = {incident_id} RETURNING incident_id"
        )
        cases = await _cases(seed_database)
        [case_851] = [c for c in cases if c["batch_no"] == "851"]
        assert case_851["rca_approved"]
        latest[status] = find_cases(cases, past_only=True)["cases"][0]["batch_no"]

    assert list(latest.values()) == ["717", "717", "717", "851"]


async def test_case_factors_are_measurements_of_adopted_causes(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811 (fixture)
    seed_database: Database,  # noqa: F811 (fixture)
) -> None:
    """717의 원인(R1)과 연결된 측정값만. 보류된 작업실 상대습도, 변수 없는 값은 빠진다."""
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")

    by_batch = {c["batch_no"]: c for c in await _cases(seed_database)}

    assert by_batch["717"]["factors"] == [
        {
            "causes": ["R1"],
            "variable": "ejection_max",
            "label": "최대 배출력",
            "current_value": "295.7N",
            "usual_value": "155N",
        },
        {
            "causes": ["R1"],
            "variable": "ipc_powder_container_moisture",
            "label": "용기 투입 시 수분",
            "current_value": "3.39%",
            "usual_value": "3.1%",
        },
    ]
    assert by_batch["851"]["factors"] == []  # RCA 전


@pytest.mark.usefixtures("rca_registry")
async def test_similar_case_of_851_is_717(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811 (fixture)
    seed_database: Database,  # noqa: F811 (fixture)
) -> None:
    """'비슷한 배치가 이전에 있었나?' — 851의 RCA 초안과 원인 변수(투입 수분)가 겹치는 717.
    제품(13 ↔ 17)과 6M(자재 ↔ 방법)이 달라도 찾고, 851은 승인 전임을 함께 넘긴다."""
    seed_db.load()
    await _login(client, "pro")
    incident_id = (await _load_demo(client, "851"))["incident_id"]
    await _ok(client, "POST", f"/incidents/{incident_id}/approve")
    await rca_runs.wait(incident_id)
    # 대본 RCA의 원인은 셋업 장기화다. 실제 851 RCA처럼 투입 수분을 R1의 근거로 더한다.
    seed_db.rows(
        "INSERT INTO rca_data_source (rca_id, source_system, data_item, category_6m,"
        " current_value, usual_value, related_causes, variable_name)"
        " SELECT rca_id, 'LIMS', '용기 투입 시 수분', '자재', '3.382%', '3.068%', 'R1',"
        f" 'ipc_powder_container_moisture' FROM rca_report WHERE incident_id = {incident_id}"
    )

    result = similar_cases(await _cases(seed_database), base_batch_no="851")

    [case] = result["cases"]
    assert (case["batch_no"], case["product_code"], case["same_product"]) == ("717", "17", False)
    assert case["rca_result"] == "확정"
    assert [(v["base_current_value"], v["current_value"]) for v in case["matched_variables"]] == [
        ("3.382%", "3.39%")
    ]
    assert [a["action_id"] for a in case["capa_actions"]] == ["CA-R1-01", "PA-R1-01"]
    assert [b["batch_no"] for b in case["eval_batches"]] == ["718"]
    assert result["base_case"]["rca_result"] == "초안(승인 전)"
    assert result["draft_cases"] == []


async def test_incident_status_of_closed_717_and_new_851(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811 (fixture)
    seed_database: Database,  # noqa: F811 (fixture)
) -> None:
    """717: 조치 담당자·기한, 승인된 유효성 평가·평가 배치 718, 완료보고서 승인.
    851: 발생보고서 단계, 다음 처리 역할은 공정 엔지니어, RCA 결과 없음."""
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")
    cases = await _cases(seed_database)

    [closed] = incident_status(cases, batch_nos=["717"])["cases"]
    assert closed["rca_result"] == "확정"
    assert closed["next_role"] is None and closed["completion_approved"]
    assert closed["capa_report_approved"]
    assert all(a["assignee"] and a["due_date"] for a in closed["capa_actions"])
    review = closed["effectiveness_review"]
    assert (review["result"], review["overall_judgment"]) == ("승인", "효과적")
    assert [b["batch_no"] for b in closed["eval_batches"]] == ["718"]

    [open_case] = incident_status(cases)["cases"]  # 진행 중인 사건만
    assert open_case["batch_no"] == "851"
    assert (open_case["display_status"], open_case["next_role"]) == (
        "발생 보고서 검토 중",
        "공정 엔지니어",
    )
    assert (open_case["rca_result"], open_case["capa_actions"]) == ("없음", [])


async def _tasks(db: Database, profile: UserProfile) -> list[tuple[str, str]]:
    async for session in db.session():
        body = await chat_service.load_my_tasks(IncidentRepository(session), profile)
        return [(t["task"], t["batch_no"]) for t in body["tasks"]]
    raise AssertionError("no session")


async def test_my_tasks_differ_by_role(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811 (fixture)
    seed_database: Database,  # noqa: F811 (fixture)
) -> None:
    """'내가 처리할 보고서 있어?' — 851 적재 직후 공정 엔지니어는 발생보고서 확인,
    품질 담당자는 없음."""
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")
    [[pro_id, qa_id]] = seed_db.rows(
        "SELECT engineer_id, qa_id FROM manufacturing_order WHERE batch_no = '851'"
    )
    pro = UserProfile(
        person_id=int(pro_id), login_id="pro", person_name=None, role=wf.ROLE_ENGINEER
    )
    qa = UserProfile(person_id=int(qa_id), login_id="qa", person_name=None, role=wf.ROLE_QA)

    assert await _tasks(seed_database, pro) == [("발생보고서 확인", "851")]
    assert await _tasks(seed_database, qa) == []
