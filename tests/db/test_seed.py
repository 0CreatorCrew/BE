"""시연 데이터 적재 — 빈 postgres:18에 1단계(data/dump.sql)를 넣는다.

2·3단계(851·852)는 시연 API로 넣어 확인한다.
"""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import make_url

from app.api.deps import get_database
from app.db import Database
from app.main import app
from app.services import report_workflow as wf
from app.services.rca_service import rca_runs
from tests.db.accounts import PASSWORD, password_hash
from tests.db.conftest import _docker_available
from tests.db.test_rca import rca_registry  # noqa: F401 (fixture)

pytestmark = pytest.mark.anyio

DATA = Path(__file__).resolve().parents[2] / "data"


class SeedDb:
    def __init__(self, container: Any) -> None:
        self._container = container
        self.url = make_url(container.get_connection_url())

    def _exec(self, *args: str, hashed: bool = True) -> tuple[int, str]:
        value = password_hash() if hashed else ""
        result = self._container.get_wrapped_container().exec_run(
            ["psql", "-X", "-U", self.url.username, "-d", self.url.database, *args],
            workdir="/data",
            environment={"SEED_ENGINEER_PWD_HASH": value, "SEED_QA_PWD_HASH": value},
        )
        return result.exit_code, result.output.decode()

    def seed(self, *, hashed: bool = True) -> tuple[int, str]:
        """1단계: 기준정보와 716·717·718·850 (data/dump.sql)."""
        return self._exec("-q", "-f", "dump.sql", hashed=hashed)

    def load(self) -> None:
        code, output = self.seed()
        assert code == 0, output

    def rows(self, sql: str) -> list[list[str]]:
        code, output = self._exec("-At", "-c", sql)
        assert code == 0, output
        return [line.split("|") for line in output.splitlines()]


@pytest.fixture
def seed_db() -> Iterator[SeedDb]:
    if not _docker_available():
        pytest.skip("Docker is not available")
    from testcontainers.community.postgres import PostgresContainer

    container = PostgresContainer("postgres:18", driver="psycopg").with_volume_mapping(
        str(DATA), "/data", "ro"
    )
    with container:
        yield SeedDb(container)


@pytest.fixture
async def seed_database(seed_db: SeedDb) -> AsyncIterator[Database]:
    db = Database()
    db.connect(seed_db.url)
    app.dependency_overrides[get_database] = lambda: db
    yield db
    app.dependency_overrides.pop(get_database, None)
    await db.disconnect()


async def _login(client: AsyncClient, login_id: str) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"login_id": login_id, "password": PASSWORD}
    )
    assert response.status_code == 204, response.text


async def _load(client: AsyncClient, batch_no: str = "851") -> dict:
    """2·3단계: 시연 API가 data/powder_trace/02·03 SQL과 CSV로 배치를 넣는다 (로그인 필요)."""
    response = await client.post(f"/api/v1/demo/batches/{batch_no}")
    assert response.status_code == 201, response.text
    return response.json()


async def _ok(client: AsyncClient, method: str, url: str, body: dict | None = None) -> Any:
    response = await client.request(method, f"/api/v1{url}", json=body)
    assert response.status_code in (200, 202), (url, response.text)
    return response.json()


BATCHES = "SELECT string_agg(batch_no, ',' ORDER BY batch_no) FROM manufacturing_order"
INCIDENTS = (
    "SELECT o.batch_no, i.status FROM incident_report i"
    " JOIN manufacturing_order o USING (order_id) ORDER BY 1"
)
UNREAD = "SELECT recipient_id, title FROM notification WHERE read_at IS NULL"
COUNTS = (
    "SELECT (SELECT count(*) FROM notification), (SELECT count(*) FROM rca_report),"
    " (SELECT count(*) FROM capa_action), (SELECT count(*) FROM br_tableting_log),"
    " (SELECT count(*) FROM br_ipc_result)"
)


async def test_seed_loads_and_reruns_safely(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    code, output = seed_db.seed(hashed=False)
    assert code != 0 and "SEED_ENGINEER_PWD_HASH" in output

    seed_db.load()
    assert seed_db.rows(BATCHES) == [["716,717,718,850"]]
    assert seed_db.rows(INCIDENTS) == []
    assert seed_db.rows(UNREAD) == []
    before = seed_db.rows(COUNTS)
    code, output = seed_db.seed()
    assert code == 0 and "이미 적재되어 있어 건너뜁니다" in output
    assert seed_db.rows(COUNTS) == before

    await _login(client, "pro")
    await _load(client, "851")
    await _load(client, "852")
    assert seed_db.rows(BATCHES) == [["716,717,718,850,851,852"]]
    assert seed_db.rows(INCIDENTS) == [["851", wf.INCIDENT_REVIEW]]
    deviation = [["7", "수율 일탈, Batch 851"], ["8", "수율 일탈, Batch 851"]]  # pro·qa
    assert sorted(seed_db.rows(UNREAD)) == deviation

    assignees = seed_db.rows(
        "SELECT DISTINCT e.role, q.role, count(*) OVER () FROM manufacturing_order o"
        " JOIN people e ON e.person_id = o.engineer_id JOIN people q ON q.person_id = o.qa_id"
    )
    assert assignees == [[wf.ROLE_ENGINEER, wf.ROLE_QA, "6"]]
    assert seed_db.rows(
        "SELECT count(*) FROM incident_report i JOIN manufacturing_order o USING (order_id)"
        " WHERE (i.engineer_id, i.qa_id) IS DISTINCT FROM (o.engineer_id, o.qa_id)"
    ) == [["0"]]


def test_outdated_schema_is_rejected(seed_db: SeedDb) -> None:
    seed_db.load()
    seed_db.rows("ALTER TABLE manufacturing_order DROP COLUMN engineer_id")
    code, output = seed_db.seed()
    assert code != 0 and "docker compose down -v" in output


@pytest.mark.usefixtures("rca_registry")
async def test_851_from_alert_to_rca_approval(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    seed_db.load()
    await _login(client, "pro")
    await _load(client)
    notices = await _ok(client, "GET", "/notifications")
    assert notices["unread_count"] == 1
    alert = notices["items"][0]
    assert alert["target"]["batch_no"] == "851"
    incident_id = alert["target"]["incident_id"]

    await _ok(client, "POST", f"/incidents/{incident_id}/approve")
    await rca_runs.wait(incident_id)

    url = f"/rca/{incident_id}/report"
    report = await _ok(client, "GET", url)
    assert report["status"] == wf.RCA_WRITING
    assert report["missing_fields"] == []  # 담당부서까지 Agent가 채워 바로 보낼 수 있다
    report = await _ok(client, "POST", f"{url}/submit")

    await _login(client, "qa")
    notices = await _ok(client, "GET", "/notifications")
    assert notices["unread_count"] == 3
    titles = [n["title"] for n in notices["items"] if not n["read"]]  # 최신순
    assert titles == [
        "RCA 보고서 작성 완료, Batch 851",
        "RCA 분석 완료, Batch 851",
        "수율 일탈, Batch 851",
    ]
    report = await _ok(client, "POST", f"{url}/approve")
    assert report["status"] == wf.CAPA_WRITING


async def test_active_campaigns_follow_stages(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    """수율 대시보드: 제품 13은 단계마다 배치가 늘고, 제품 17은 끝난 캠페인이라 비어 있다."""
    expected = [("850", "정상"), ("851", "조치 필요"), ("852", "정상")]
    seed_db.load()
    await _login(client, "pro")
    for stage in (1, 2, 3):
        if stage > 1:
            await _load(client, expected[stage - 1][0])
        body = await _ok(client, "GET", "/campaigns/active?product_code=13")
        [campaign] = body["campaigns"]
        states = [(b["batch_no"], b["state"]) for b in campaign["batches"]]
        assert states == expected[:stage]
        assert campaign["campaign_no"] == "920013"
        assert campaign["below_limit_count"] == (1 if stage > 1 else 0)

    body = await _ok(client, "GET", "/campaigns/active?product_code=17")
    assert body["campaigns"] == []


async def test_851_card_compares_with_same_lot_average(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    """배치 카드: 851은 타정에서 멈췄고, 같은 로트 배치가 늘면 평균도 바뀐다."""
    seed_db.load()
    await _login(client, "pro")
    await _load(client)
    card = await _ok(client, "GET", "/batches/851/card")
    assert [(s["process_name"], s["state"], s["on_hold"]) for s in card["steps"]] == [
        ("칭량", "완료", False),
        ("혼합", "완료", False),
        ("타정", "진행 중", False),
        ("코팅", "수행 전", True),
        ("포장", "수행 전", False),
    ]
    current = card["current"]
    assert (current["yield_pct"], current["shortfall_pct"]) == ("94.002", "0.998")
    assert (current["min_good_qty"], current["short_qty"]) == (95000, 998)
    assert card["lot_comparison"]["batch_nos"] == ["850"]
    labels = [r["label"] for r in card["lot_comparison"]["rows"]]
    assert labels == ["타정 수율", "타정 속도", "최대 배출력", "본압축력 평균"]
    report = await _ok(client, "GET", f"/incidents/{card['incident']['incident_id']}/report")
    assert report["can_approve"] is True

    await _load(client, "852")
    card = await _ok(client, "GET", "/batches/851/card")
    assert card["lot_comparison"]["batch_nos"] == ["850", "852"]
    assert {r["n_used"] for r in card["lot_comparison"]["rows"]} == {2}

    card = await _ok(client, "GET", "/batches/850/card")
    assert {s["state"] for s in card["steps"]} == {"완료"}
