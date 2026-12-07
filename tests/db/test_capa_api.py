"""CAPA Agent 다시 시작 `POST /api/v1/capa/{incident_id}` — 실제 PostgreSQL 18 + 대본 LLM.

서비스 규칙은 `test_capa.py`가 확인한다. 여기서는 HTTP 계약만: 인증, 상태 코드, 백그라운드 작성 뒤
CAPA 보고서 조회(`GET /capa/{id}`)로 결과가 보이는지.
"""

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from app.api.deps import get_agent_registry
from app.db import Database
from app.main import app
from app.models import People
from app.services.capa_agent_service import capa_runs
from tests.agents.capa.fake_model import capa_registry
from tests.db.accounts import PASSWORD, password_hash
from tests.db.test_capa import INCIDENT, REVIEWER, make_service, prepare

pytestmark = pytest.mark.anyio

REPORT = f"/api/v1/capa/{INCIDENT}"


@pytest.fixture
async def rca_id(database: Database):
    rca_id = await prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(People)
            .where(People.person_id == REVIEWER)
            .values(login_id="reviewer", pwd_hash=password_hash(), role="품질 담당자")
        )
    _, _, scripted = make_service(database)
    registry = capa_registry(scripted)
    app.dependency_overrides[get_agent_registry] = lambda: registry
    yield rca_id
    app.dependency_overrides.pop(get_agent_registry, None)


async def sign_in(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"login_id": "reviewer", "password": PASSWORD}
    )
    assert response.status_code == 204, response.text


async def test_restart_needs_a_login(client: AsyncClient, rca_id: int) -> None:
    assert (await client.post(REPORT)).status_code == 401


async def test_restart_builds_the_capa_report(client: AsyncClient, rca_id: int) -> None:
    await sign_in(client)
    assert (await client.get(REPORT)).status_code == 404  # 아직 CAPA 보고서 없음

    started = await client.post(REPORT)
    assert started.status_code == 202, started.text
    assert started.json()["run"]["status"] == "running"
    await capa_runs.wait(rca_id)

    report = (await client.get(REPORT)).json()
    assert report["capa_no"] == "CAPA-2021-0102-850" and report["status"] == "CAPA 보고서 작성 중"
    assert [a["action_id"] for a in report["sections"]["plan"]["actions"]] == [
        "CA-R1-01", "PA-R1-01", "CA-R2-01", "PA-R2-01",
    ]  # fmt: skip
    assert (await client.post(REPORT, json={})).status_code == 409  # 할 일 없음 (본문 {}도 됨)
    assert (await client.post(REPORT, json={"model": "gpt-x"})).status_code == 409  # model은 무시
    assert (await client.post("/api/v1/capa/999")).status_code == 404
