"""시연 데이터 적재 — 빈 postgres:18에 schema.sql → dump.sql을 실제로 넣고 API로 확인한다."""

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

    def run(self, file: str, *, hashed: bool = True) -> tuple[int, str]:
        return self._exec("-q", "-v", "ON_ERROR_STOP=1", "-f", file, hashed=hashed)

    def load(self) -> None:
        for file in ("schema.sql", "dump.sql"):
            code, output = self.run(file)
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


async def _load_demo(client: AsyncClient, batch_no: str) -> dict:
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


HISTORY = [*map(str, range(704, 716)), *map(str, range(838, 850))]
PLANNED = [str(n) for n in range(851, 862)]
"""운영 중 캠페인 920013의 예정 배치 (제조지시·공정 기준만, 기록 없음)."""
RECORDED = (
    "SELECT string_agg(o.batch_no, ',' ORDER BY o.batch_no) FROM manufacturing_order o"
    " WHERE EXISTS (SELECT FROM batch_record r WHERE r.order_id = o.order_id)"
)
CAMPAIGNS = (
    "SELECT c.campaign_no, c.status, min(o.batch_no), max(o.batch_no), count(*)"
    " FROM manufacturing_order o JOIN campaign c USING (campaign_id) GROUP BY 1, 2 ORDER BY 1"
)


def test_schema_then_dump_prepares_everything(seed_db: SeedDb) -> None:
    code, output = seed_db.run("dump.sql")
    assert code != 0 and "schema.sql" in output
    assert seed_db.run("schema.sql")[0] == 0
    code, output = seed_db.run("dump.sql", hashed=False)
    assert code != 0 and "SEED_ENGINEER_PWD_HASH" in output

    assert seed_db.run("dump.sql")[0] == 0
    recorded = sorted(["716", "717", "718", "850", *HISTORY])
    assert seed_db.rows(BATCHES) == [[",".join(sorted([*recorded, *PLANNED]))]]
    assert seed_db.rows(RECORDED) == [[",".join(recorded)]]
    assert seed_db.rows(INCIDENTS) == [["717", wf.CLOSED]]
    assert seed_db.rows(UNREAD) == []
    # 과거 배치는 기준 배치(716·850)의 바로 앞 캠페인이다
    assert seed_db.rows(CAMPAIGNS) == [
        ["143", "종료", "704", "715", "12"],
        ["144", "종료", "716", "718", "3"],
        ["920012", "종료", "838", "849", "12"],
        ["920013", "운영 중", "850", "861", "12"],
    ]
    # 시연(12월 11일) 전날 850을 생산했다. 예정 배치의 지시일은 850 지시일 + (번호 − 850)일
    tableting = (
        "SELECT min(s.work_start)::date, max(s.work_end)::date FROM br_step s"
        " JOIN manufacturing_order o USING (order_id) JOIN mo_step m USING (order_id, step_no)"
        " JOIN process p USING (process_id) WHERE p.process_name = '타정' AND o.batch_no IN ({})"
    )
    assert seed_db.rows(tableting.format("'850'")) == [["2026-12-10", "2026-12-10"]]
    assert seed_db.rows(tableting.format(",".join(map(repr, HISTORY[12:])))) == [
        ["2026-11-28", "2026-12-09"]
    ]
    assert seed_db.rows(
        "SELECT r.mfg_date FROM batch_record r JOIN manufacturing_order o USING (order_id)"
        " WHERE o.batch_no = '850'"
    ) == [["2026-12-10"]]
    assert seed_db.rows(
        "SELECT string_agg(instructed_date::text, ',' ORDER BY batch_no) FROM manufacturing_order"
        " WHERE batch_no BETWEEN '850' AND '861'"
    ) == [[",".join(f"2026-12-{d:02d}" for d in range(9, 21))]]

    before = seed_db.rows(COUNTS)
    code, output = seed_db.run("dump.sql")
    assert code == 0 and "건너뜁니다" in output
    assert seed_db.rows(COUNTS) == before

    assignees = seed_db.rows(
        "SELECT DISTINCT e.role, q.role, count(*) OVER () FROM manufacturing_order o"
        " JOIN people e ON e.person_id = o.engineer_id JOIN people q ON q.person_id = o.qa_id"
    )
    assert assignees == [[wf.ROLE_ENGINEER, wf.ROLE_QA, "39"]]  # 예정 배치 포함
    assert seed_db.rows(
        "SELECT count(*) FROM incident_report i JOIN manufacturing_order o USING (order_id)"
        " WHERE (i.engineer_id, i.qa_id) IS DISTINCT FROM (o.engineer_id, o.qa_id)"
    ) == [["0"]]


def test_old_database_is_rejected(seed_db: SeedDb) -> None:
    seed_db.load()
    seed_db.rows("DELETE FROM br_ipc_result; DELETE FROM ipc_item")  # 이전 버전의 적재
    code, output = seed_db.run("dump.sql")
    assert code != 0 and "이전 버전" in output
    seed_db.rows("ALTER TABLE manufacturing_order DROP COLUMN engineer_id")
    code, output = seed_db.run("dump.sql")
    assert code != 0 and "docker compose down -v" in output


async def test_closed_717_reports(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    seed_db.load()
    await _login(client, "qa")
    [row] = (await _ok(client, "GET", "/incidents"))["items"]
    incident_id = row["incident_id"]

    await _ok(client, "GET", f"/incidents/{incident_id}/report")
    await _ok(client, "GET", f"/rca/{incident_id}/report")
    capa = await _ok(client, "GET", f"/capa/{incident_id}")
    assert capa["similar_cases"] == []  # 종결된 사건은 717뿐이고 자신은 후보가 아니다
    # 도출 이유는 dump.sql의 초안 검토 이력 (851의 유사 사례 화면이 읽는 값)
    assert all(a["rationale"] for a in capa["sections"]["plan"]["actions"])
    await _ok(client, "GET", f"/capa/{incident_id}/actions")
    for category in ("자재", "설비", "방법", "측정", "인력", "환경"):
        await _ok(client, "GET", f"/rca/{incident_id}/evidence?category_6m={category}")
    rca = await _ok(client, "GET", f"/rca/{incident_id}")
    assert rca["cause_candidates"][0]["label"] == "R1"
    assert len(rca["factors"]) == 3
    for factor in rca["factors"]:  # 저장한 값 = 배치 기록에서 계산한 값
        focus = next(p for p in factor["series"] if p["is_focus"])
        assert factor["current_number"] == pytest.approx(focus["value"], abs=0.01)

    review = await _ok(client, "GET", f"/capa/{incident_id}/effectiveness")
    chart = [(p["batch_no"], p["phase"]) for p in review["yield_chart"]]
    assert chart[-3:] == [("716", "조치 전"), ("717", "일탈"), ("718", "조치 후")]
    assert {phase for _, phase in chart[:-3]} <= {"조치 전"}  # 과거 배치
    [ejection] = [m for m in review["metrics"] if m["variable"] == "ejection_max"]
    assert (ejection["before"], ejection["after"]) == (295.7, 155.0)

    closing = await _ok(client, "GET", f"/completion/{incident_id}")
    assert closing["status"] == wf.CLOSED
    assert closing["sections"]["yield_detail"]["judgment"] == "하한 미달"
    lifecycle = await _ok(client, "GET", f"/incidents/{incident_id}/lifecycle")
    assert [s["state"] for s in lifecycle["stages"]] == ["done"] * 4

    # 보고서 본문에 적은 수치가 CSV에서 적재한 기록과 같다
    [[yield_pct, good, rejected, window]] = seed_db.rows(
        "SELECT s.yield_pct, s.actual_output::int, l.loss_qty::int,"
        " (SELECT sum((r.result_text::jsonb->>'reject_qty_interval')::int)"
        "  FROM br_ipc_result r JOIN ipc_item i"
        "  USING (ipc_item_id) WHERE r.order_id = o.order_id"
        "  AND i.item_code = 'powder_tableting_raw'"
        "  AND r.tested_at >= '2026-08-26 11:20' AND r.tested_at < '2026-08-26 12:50')"
        " FROM manufacturing_order o JOIN br_step s USING (order_id)"
        " JOIN br_step_loss l USING (order_id, step_no)"
        " WHERE o.batch_no = '717' AND l.loss_type = '선별 불량'"
    )
    detail = closing["sections"]["yield_detail"]["occurrence_detail"]
    for text in (f"{yield_pct}%", f"{int(rejected):,}정", f"{int(window):,}정"):
        assert text in detail
    assert good == "94217"


@pytest.mark.usefixtures("rca_registry")
async def test_851_from_alert_to_rca_approval(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")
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
    assert notices["unread_count"] == 2
    titles = [n["title"] for n in notices["items"] if not n["read"]]  # 최신순
    assert titles == [
        "RCA 보고서 작성 완료, Batch 851",
        "수율 일탈, Batch 851",
    ]
    report = await _ok(client, "POST", f"{url}/approve")
    assert report["status"] == wf.CAPA_WRITING


async def test_active_campaigns_follow_demo_batches(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    """수율 대시보드: 제품 13은 운영 중인 920013(850~861, 12배치)만. 851~861은 예정으로 시작하고,
    시연 적재는 예정 배치를 채우고 삭제는 다시 예정으로 되돌린다 (배치 수·순서 그대로).
    제품 17은 끝난 캠페인뿐이라 비어 있다. 과거 배치 838~849는 끝난 920012에 있다."""
    seed_db.load()
    await _login(client, "pro")
    initial = {"850": "정상"} | {str(n): "예정" for n in range(851, 862)}
    after_851 = initial | {"851": "조치 필요"}  # 키 순서(배치 순서)는 그대로
    steps = [
        (None, initial, 0),
        ("851", after_851, 1),
        ("852", after_851 | {"852": "정상"}, 1),
        ("delete", initial, 0),
    ]
    for action, expected, below in steps:
        if action == "delete":
            response = await client.delete("/api/v1/demo/batches/851")
            assert response.status_code == 200, response.text
        elif action is not None:
            await _load_demo(client, action)
        body = await _ok(client, "GET", "/campaigns/active?product_code=13")
        [campaign] = body["campaigns"]
        states = [(b["batch_no"], b["state"]) for b in campaign["batches"]]
        assert states == list(expected.items())
        assert (campaign["campaign_no"], campaign["batch_count"]) == ("920013", 12)
        assert campaign["below_limit_count"] == below
        assert campaign["measured_count"] == 12 - list(expected.values()).count("예정")

    body = await _ok(client, "GET", "/campaigns/active?product_code=17")
    assert body["campaigns"] == []


async def test_history_splits_past_batches_into_previous_campaign(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    """과거 이력: 제품마다 기준 배치의 캠페인과 과거 배치의 앞 캠페인이 최근 완료순으로 나뉜다.
    운영 중 캠페인은 완료 배치 850 뒤에 예정 배치 851~861이 나온다."""
    seed_db.load()
    await _login(client, "pro")
    expected = {
        "13": [("920013", "운영 중", ["850", *PLANNED]), ("920012", "종료", HISTORY[12:])],
        "17": [("144", "종료", ["716", "717", "718"]), ("143", "종료", HISTORY[:12])],
    }
    for code, campaigns in expected.items():
        body = await _ok(client, "GET", f"/campaigns/history?product_code={code}&period=all")
        got = [
            (c["campaign_no"], c["status"], [b["batch_no"] for b in c["batches"]])
            for c in body["campaigns"]
        ]
        assert got == campaigns


async def test_history_batches_have_state(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    """과거 이력의 배치에도 상태·사건이 있다 ('상태 기록 없음'이 나오지 않는다).
    851(열린 사건) 조치 필요, 852·850 정상, 717 종결, 853~861 예정 (진행 예정)."""
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")
    await _load_demo(client, "852")
    states = {}
    for code in ("13", "17"):
        body = await _ok(client, "GET", f"/campaigns/history?product_code={code}&period=all")
        for campaign in body["campaigns"]:
            for b in campaign["batches"]:
                states[b["batch_no"]] = (b["state"], b["incident_id"] is not None)
    assert states["851"] == ("조치 필요", True)
    assert states["852"] == ("정상", False)
    assert states["850"] == ("정상", False)
    assert states["717"] == ("종결", True)
    assert {b: states[b] for b in PLANNED[2:]} == {b: ("예정", False) for b in PLANNED[2:]}
    assert {s for s, _ in states.values()} == {"조치 필요", "정상", "종결", "예정"}


async def test_demo_batch_cards_show_tableting(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    """850·851·852 카드는 타정을 보여 주고 대시보드 칸이 모두 채워진다.
    과거 배치 카드에도 원료 번호가 있다. 예정 배치 카드는 지금 볼 공정이 없다."""
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")
    await _load_demo(client, "852")
    for batch_no in ("850", "851", "852"):
        card = await _ok(client, "GET", f"/batches/{batch_no}/card")
        current = card["current"]
        assert current["process_name"] == "타정", batch_no
        filled = {k: v for k, v in current.items() if k not in ("shortfall_pct", "excess_pct")}
        assert None not in filled.values(), (batch_no, filled)
        assert current["equipment"] == ["TP-01 회전식 타정기"]
        assert current["material_lots"] == ["AP13-2611-001"]
        assert [s["process_name"] for s in card["steps"] if s["is_current"]] == ["타정"]
        rows = card["lot_comparison"]["rows"]
        assert rows and all(r["average"] is not None for r in rows), batch_no
        assert rows[0]["n_used"] >= 13

    past = await _ok(client, "GET", "/batches/849/card")
    assert past["current"]["material_lots"] == ["AP13-2611-001"]
    planned = await _ok(client, "GET", "/batches/853/card")
    assert (planned["current"], {s["state"] for s in planned["steps"]}) == (None, {"수행 전"})


async def test_851_card_compares_with_same_lot_average(
    client: AsyncClient, seed_db: SeedDb, seed_database: Database
) -> None:
    """배치 카드: 851은 타정에서 멈췄고, 같은 로트 배치가 늘면 평균도 바뀐다."""
    seed_db.load()
    await _login(client, "pro")
    await _load_demo(client, "851")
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
    # 같은 주성분 로트: 과거 배치 838~849와 850 (과거 배치는 셋업 값이 없어 그 항목은 850뿐)
    assert card["lot_comparison"]["batch_nos"] == [*HISTORY[12:], "850"]
    used = {r["label"]: r["n_used"] for r in card["lot_comparison"]["rows"]}
    assert used == {
        "타정 수율": 13,
        "셋업 폐기": 1,
        "셋업 시간": 1,
        "시운전 횟수": 1,
        "타정 속도": 13,
        "최대 배출력": 13,
        "본압축력 평균": 13,
    }
    report = await _ok(client, "GET", f"/incidents/{card['incident']['incident_id']}/report")
    assert report["can_approve"] is True

    await _load_demo(client, "852")
    card = await _ok(client, "GET", "/batches/851/card")
    assert card["lot_comparison"]["batch_nos"] == [*HISTORY[12:], "850", "852"]
    used = {r["label"]: r["n_used"] for r in card["lot_comparison"]["rows"]}
    assert (used["타정 수율"], used["셋업 시간"]) == (14, 2)

    card = await _ok(client, "GET", "/batches/850/card")
    assert {s["state"] for s in card["steps"]} == {"완료"}
