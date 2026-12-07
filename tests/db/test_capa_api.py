"""CAPA API `/api/v1/capa…` — 실제 PostgreSQL 18 + 실제 CAPA 그래프 + 대본 LLM.

서비스 규칙은 `test_capa.py`가 확인한다. 여기서는 HTTP 계약만: 인증, 상태 코드,
경로 변환(CA·PA, draft·plan), 요청 검증, 승인자가 세션의 사람인지.
"""

from collections.abc import Iterator

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.api.deps import get_agent_registry
from app.db import Database
from app.main import app
from app.models import CapaActionRevision, People
from app.schemas.capa_agent import ActionDraft, PlanDraft
from app.services.capa_agent_service import capa_runs
from tests.agents.capa.fake_model import ScriptedCapaModel, capa_registry
from tests.db.accounts import PASSWORD, password_hash
from tests.db.test_capa import (
    ASSIGNEE,
    CAUSES,
    INCIDENT,
    REVIEWER,
    TYPES,
    _action,
    _no_search,
    _plan,
    prepare,
)

pytestmark = pytest.mark.anyio

BASE = f"/api/v1/capa/{INCIDENT}/agent"
REPORT = f"/api/v1/capa/{INCIDENT}"


@pytest.fixture(autouse=True)
def scripted_graph() -> Iterator[None]:
    model = ScriptedCapaModel({ActionDraft: _action, PlanDraft: _plan}, _no_search)
    registry = capa_registry(model)
    app.dependency_overrides[get_agent_registry] = lambda: registry
    yield
    app.dependency_overrides.pop(get_agent_registry, None)


@pytest.fixture
async def rca_id(database: Database) -> int:
    rca_id = await prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(People)
            .where(People.person_id == REVIEWER)
            .values(login_id="reviewer", pwd_hash=password_hash(), role="품질 담당자")
        )
    return rca_id


async def sign_in(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"login_id": "reviewer", "password": PASSWORD}
    )
    assert response.status_code == 204, response.text


def action_url(code: str, cause_no: int, stage: str, verb: str) -> str:
    return f"{BASE}/actions/{code}-R{cause_no}-01/{stage}/{verb}"


async def revision_count(database: Database) -> int:
    async with database.transaction() as session:
        return len(list(await session.scalars(select(CapaActionRevision))))


async def test_every_endpoint_needs_a_login(
    client: AsyncClient, database: Database, rca_id: int
) -> None:
    calls = [
        client.post(BASE),
        client.get(BASE),
        client.post(action_url("CA", 1, "draft", "approve"), json={"expected_revision": 1}),
        client.post(
            action_url("CA", 1, "draft", "reject"), json={"expected_revision": 1, "reason": "x"}
        ),
        client.post(REPORT, json={"actions": []}),
    ]
    for call in calls:
        assert (await call).status_code == 401
    assert await revision_count(database) == 0


async def test_start_review_approve_reject_and_finalize_over_http(
    client: AsyncClient, rca_id: int
) -> None:
    await sign_in(client)

    response = await client.post(BASE)  # body 없이도 시작
    assert response.status_code == 202
    assert response.json()["run"]["status"] == "running"
    assert (await client.post(BASE)).status_code == 409  # 실행 중
    await capa_runs.wait(rca_id)

    review = (await client.get(BASE)).json()
    assert [(a["cause_label"], a["code"]) for a in review["actions"]] == [
        ("R1", "CA"), ("R1", "PA"), ("R2", "CA"), ("R2", "PA"),
    ]  # fmt: skip
    assert review["actions"][0]["draft"]["status"] == "검토 대기"

    # 승인 — 승인자는 세션의 사람이다 (body에 넣을 곳이 없다)
    approved = await client.post(
        action_url("CA", 1, "draft", "approve"),
        json={"expected_revision": 1, "reviewer_id": 999},
    )
    assert approved.status_code == 200
    assert approved.json()["draft"]["status"] == "승인"
    assert approved.json()["draft"]["history"][-1]["reviewer_id"] == REVIEWER
    await capa_runs.wait(rca_id)

    # 같은 버전을 다시 처리 → 409, 잘못된 경로·본문 → 422, 없는 원인 → 404
    again = await client.post(
        action_url("CA", 1, "draft", "approve"), json={"expected_revision": 1}
    )
    assert again.status_code == 409
    for url, body in [
        (action_url("XX", 1, "draft", "approve"), {"expected_revision": 1}),
        (action_url("CA", 1, "later", "approve"), {"expected_revision": 1}),
        (action_url("CA", 1, "draft", "approve"), {"expected_revision": 0}),
        (action_url("PA", 1, "draft", "reject"), {"expected_revision": 1, "reason": "  "}),
    ]:
        assert (await client.post(url, json=body)).status_code == 422
    missing = await client.post(
        action_url("PA", 9, "draft", "approve"), json={"expected_revision": 1}
    )
    assert missing.status_code == 404
    assert (await client.get("/api/v1/capa/999/agent")).status_code == 404

    # 반려 → 새 버전
    rejected = await client.post(
        action_url("PA", 1, "draft", "reject"),
        json={"expected_revision": 1, "reason": "범위를 명시해 주세요"},
    )
    assert rejected.status_code == 200 and rejected.json()["draft"]["status"] == "반려"
    await capa_runs.wait(rca_id)
    actions = (await client.get(BASE)).json()["actions"]
    pa = next(a for a in actions if (a["cause_no"], a["code"]) == (1, "PA"))
    assert (pa["draft"]["revision"], pa["draft"]["status"]) == (2, "검토 대기")
    assert pa["draft"]["history"][1]["reason"] == "범위를 명시해 주세요"

    # 모두 승인되기 전 확정 → 409
    body = {
        "actions": [
            {
                "action_type": t,
                "cause_no": n,
                "department": "품질보증팀",
                "due_date": "2026-12-31",
                "assignee_id": ASSIGNEE,
                "acceptance_criteria": "기준",
            }
            for n in CAUSES
            for t in TYPES
        ]
    }
    assert (await client.post(REPORT, json=body)).status_code == 409

    for stage in ("draft", "plan"):  # 초안을 승인해야 평가 계획이 생긴다
        for cause_no in CAUSES:
            for code in ("CA", "PA"):
                actions = (await client.get(BASE)).json()["actions"]
                action = next(a for a in actions if (a["cause_no"], a["code"]) == (cause_no, code))
                part = action[stage]
                if part["status"] == "검토 대기":
                    ok = await client.post(
                        action_url(code, cause_no, stage, "approve"),
                        json={"expected_revision": part["revision"]},
                    )
                    assert ok.status_code == 200, ok.text
                    await capa_runs.wait(rca_id)

    assert (await client.post(REPORT, json={"actions": []})).status_code == 422
    done = await client.post(REPORT, json=body)
    assert done.status_code == 201, done.text
    report = done.json()  # CAPA 보고서 조회(GET /capa/{id})와 같은 모양
    assert report["capa_no"] == "CAPA-2021-0102-850" and report["status"] == "CAPA 보고서 작성 중"
    assert report["sections"]["plan"]["owner"]["person_id"] == REVIEWER
    assert [a["action_id"] for a in report["sections"]["plan"]["actions"]] == [
        "CA-R1-01", "PA-R1-01", "CA-R2-01", "PA-R2-01",
    ]  # fmt: skip
    assert (await client.get(REPORT)).json()["version"] == report["version"]
    assert (await client.get(BASE)).json()["capa_no"] == "CAPA-2021-0102-850"
    assert (await client.post(REPORT, json=body)).status_code == 409
    assert (await client.post(BASE)).status_code == 409  # 확정 뒤 조치 대기 (CAPA 보고서 승인 전)


async def test_model_must_be_a_known_model(client: AsyncClient, rca_id: int) -> None:
    await sign_in(client)
    assert (await client.post(BASE, json={"model": "not-a-model"})).status_code == 422
    approve = action_url("CA", 1, "draft", "approve")
    assert (
        await client.post(approve, json={"expected_revision": 1, "model": "nope"})
    ).status_code == 422
