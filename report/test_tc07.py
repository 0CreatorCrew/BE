"""TC-07 (NFR-02): 식별자·참조·생산량·수율·시각 정합성. 배치 100건, LLM을 부르지 않는다.

    uv run pytest report/test_tc07.py -s

배치 100건 = 시연 30건 + 합성 70건. 합성 배치는 850의 CSV에서 수량·날짜만 바꿔 실제 적재 API로
넣는다. 정답은 CSV를 만들 때 정한 수량이고, 저장값은 서버가 CSV에서 계산한 값이다.
하한 미달 12건(717·851·합성 10건)은 종결까지 실행한다 (717은 시연 데이터, AI는 대본).
TC-02·03의 실제 AI 결과는 scripts/out에 있을 때만 검사한다.
"""

import ast
import csv
import json
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from random import Random
from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.runnables.config import var_child_runnable_config
from langgraph.graph import START, MessagesState, StateGraph
from sqlalchemy import event, text

from app.agents import AgentRegistry
from app.db import Database
from app.services import demo_service
from app.services.capa_agent_service import capa_runs
from app.services.demo_source import TRACE_FILE, read_trace
from app.services.rca_service import rca_runs
from tests.db.test_demo import (
    _close_851,
    demo_registry,  # noqa: F401 (fixture)
)
from tests.db.test_seed import (
    SeedDb,
    _load_demo,
    _login,
    _ok,
    seed_database,  # noqa: F401 (fixture)
    seed_db,  # noqa: F401 (fixture)
)

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[1]
TABLETING = 3
LOWER = Decimal(95)
SYNTHETIC = [str(n) for n in range(768, 838)]
"""합성 배치 70건. 838(2026-11-12) 앞날에 하루 하나씩 만든다."""
DEVIATED = SYNTHETIC[::7]
"""그중 하한 미달 10건."""
N_BATCHES, N_INCIDENTS, N_WITH_LOSS = 100, 12, 76
"""손실 기록은 CSV로 넣은 배치에만 있다 (시연 6 + 합성 70). 과거 24건에는 없다."""

EVAL_BATCHES = (
    " FROM capa_eval_batch e"
    " JOIN rca_report r USING (rca_id)"
    " JOIN incident_report i USING (incident_id)"
    " JOIN manufacturing_order f ON f.order_id = i.order_id"
    " JOIN manufacturing_order o ON o.order_id = e.order_id"
)
"""평가 배치(e, o) → 사건(i)과 일탈 배치(f)."""

DOCUMENTS = (
    " FROM incident_report i JOIN manufacturing_order o USING (order_id)"
    " LEFT JOIN rca_report r USING (incident_id) LEFT JOIN capa_plan c USING (rca_id)"
    " LEFT JOIN capa_effectiveness_review v USING (capa_id)"
    " LEFT JOIN completion_report f USING (incident_id)"
)

FOREIGN_KEYS = """
    SELECT c.conname, c.conrelid::regclass, c.confrelid::regclass,
           string_agg(format('a.%I = b.%I', x.attname, y.attname), ' AND '),
           string_agg(format('a.%I IS NOT NULL', x.attname), ' AND ')
    FROM pg_constraint c
    CROSS JOIN LATERAL unnest(c.conkey, c.confkey) k(p, f)
    JOIN pg_attribute x ON x.attrelid = c.conrelid AND x.attnum = k.p
    JOIN pg_attribute y ON y.attrelid = c.confrelid AND y.attnum = k.f
    WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace
    GROUP BY c.oid, c.conname
"""


# ── 데이터 준비 ──────────────────────────────────────────────────────────────


def _write_csvs(folder: Path, seed: int) -> dict[str, tuple[int, int]]:
    """배치별 CSV를 쓰고 정답 (양품, 이론 수량)을 돌려준다."""
    with TRACE_FILE.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, delimiter=";")
        columns = list(reader.fieldnames or [])
        source = [r for r in reader if r["batch"] == "850"]
    samples = [i for i, r in enumerate(source) if r["record_type"] == "tableting"]
    last = max(samples, key=lambda i: int(source[i]["sample_seq"]))
    produced, waste = int(source[last]["produced"]), int(source[last]["waste"])
    stamp = re.compile(r"\d{8} \d{2}:\d{2}")
    rng, answers = Random(seed), {}
    for n, batch in enumerate(SYNTHETIC):
        shift = timedelta(days=82 - n)  # 850은 11월 24일, 837이 11월 11일
        rows = []
        for row in source:
            row = {**row, "batch": batch}
            if row["reject_qty_interval"] not in ("", "N/A", None):
                row["reject_qty_interval"] = "0"
            for key, value in row.items():
                if value and stamp.fullmatch(value):
                    at = datetime.strptime(value, "%d%m%Y %H:%M") - shift
                    row[key] = at.strftime("%d%m%Y %H:%M")
            rows.append(row)
        extra = rng.randint(0, 900)  # 폐기를 늘려 이론 수량도 배치마다 다르게
        rows[last]["waste"] = str(waste + extra)
        rejected = rng.randint(5500, 8000) if batch in DEVIATED else rng.randint(100, 2500)
        where = rng.sample(samples, 50)
        for i in where:
            rows[i]["reject_qty_interval"] = str(rejected // 50)
        rows[where[0]]["reject_qty_interval"] = str(rejected // 50 + rejected % 50)
        with (folder / f"{batch}.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, columns, delimiter=";")
            writer.writeheader()
            writer.writerows(rows)
        answers[batch] = (produced - rejected, produced + waste + extra)
    return answers


async def _close(client: AsyncClient, db: SeedDb, incident: int) -> None:
    """발생보고서 승인부터 종결까지 API로 (RCA·CAPA는 대본)."""
    await _login(client, "pro")
    await _ok(client, "POST", f"/incidents/{incident}/approve")
    await rca_runs.wait(incident)
    await _ok(client, "POST", f"/rca/{incident}/report/submit")
    await _login(client, "qa")
    await _ok(client, "POST", f"/rca/{incident}/report/approve")
    [[rca]] = db.rows(f"SELECT rca_id FROM rca_report WHERE incident_id = {incident}")
    await capa_runs.wait(int(rca))
    capa, done = f"/capa/{incident}", f"/completion/{incident}"
    await _ok(client, "POST", f"{capa}/approve")
    await _ok(client, "POST", f"/demo/capa/{incident}/actions")
    await capa_runs.wait(int(rca))
    await _ok(client, "PATCH", f"{capa}/effectiveness", {"review_opinion": "재발 없음"})
    await _ok(client, "POST", f"{capa}/effectiveness/approve")
    await _ok(client, "POST", f"{capa}/report/approve")
    body = {"final_disposition": "출하 승인", "qa_review_comment": "CAPA 유효"}
    await _ok(client, "PATCH", done, body)
    await _ok(client, "POST", f"{done}/approve")


class Writes:
    """DB 쓰기 건수. 에이전트 그래프 안에서는 LangGraph가 실행 설정(contextvar)을 걸어 둔다."""

    def __init__(self, db: Database) -> None:
        self.total = self.in_agent = 0
        event.listen(db._engine.sync_engine, "before_cursor_execute", self._seen)

    def _seen(self, _conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if re.match(r"\s*(INSERT|UPDATE|DELETE)", statement, re.I):
            self.total += 1
            self.in_agent += var_child_runnable_config.get() is not None


async def _in_agent(work: Callable[[], Awaitable[Any]]) -> None:
    """`work`를 그래프 노드 안에서 실행한다 (쓰기 감지가 실제로 되는지 보는 용도)."""

    async def node(state: MessagesState) -> dict:
        await work()
        return {}

    graph = StateGraph(MessagesState)
    graph.add_node("node", node)
    graph.add_edge(START, "node")
    await graph.compile().ainvoke({"messages": []})


# ── 검사: 위반 목록을 돌려준다 ──────────────────────────────────────────────────


async def _yield_and_quantity(
    client: AsyncClient, db: SeedDb, answers: dict[str, tuple[int, int]]
) -> list[Any]:
    """수율 = 양품 ÷ 이론 수량 × 100 (±0.01%p). 양품 + 손실 = 이론 수량."""
    rows = db.rows(
        "SELECT o.batch_no, o.batch_size, s.actual_output, s.yield_pct, b.batch_yield,"
        " (SELECT sum(l.loss_qty) FROM br_step_loss l"
        "  WHERE l.order_id = s.order_id AND l.step_no = s.step_no"
        "  AND l.scope_type = 'STEP_TOTAL')"
        " FROM br_step s JOIN manufacturing_order o USING (order_id)"
        f" JOIN batch_record b USING (order_id) WHERE s.step_no = {TABLETING}"
    )
    wrong: list[Any] = []
    if len(rows) != N_BATCHES or sum(bool(r[-1]) for r in rows) != N_WITH_LOSS:
        wrong.append(("건수", len(rows), sum(bool(r[-1]) for r in rows)))
    for batch, size, good, *yields, loss in rows:
        card = (await client.get(f"/api/v1/batches/{batch}/card")).json()
        [shown] = [s["yield_pct"] for s in card["steps"] if s["step_no"] == TABLETING]
        answer = answers.get(batch, (Decimal(good), Decimal(size)))
        if (Decimal(good), Decimal(size)) != answer:
            wrong.append((batch, "생산량", good, size, answer))
        if loss and Decimal(good) + Decimal(loss) != Decimal(size):
            wrong.append((batch, "양품 + 손실", good, loss, size))
        expected = Decimal(answer[0]) / Decimal(answer[1]) * 100
        if any(abs(Decimal(y) - expected) > Decimal("0.01") for y in (*yields, shown)):
            wrong.append((batch, "수율", expected, yields, shown))
    return wrong


def _identifiers(db: SeedDb) -> list[Any]:
    """번호 중복 없음. 배치 번호는 세 자리, 문서 번호는 종류별 머리글 + 배치 번호."""
    wrong: list[Any] = []
    numbers = (
        ("manufacturing_order", "batch_no", "o.batch_no", "^[0-9]{3}$"),
        ("incident_report", "incident_no", "i.incident_no", "^INC-.*-' || o.batch_no || '$"),
        ("rca_report", "rca_no", "r.rca_no", "^RCA-.*-' || o.batch_no || '$"),
        ("capa_plan", "capa_no", "c.capa_no", "^CAPA-.*-' || o.batch_no || '$"),
        ("completion_report", "completion_no", "f.completion_no", "^CR-.*' || o.batch_no || '$"),
    )
    for table, column, value, pattern in numbers:
        wrong += db.rows(f"SELECT {column} FROM {table} GROUP BY 1 HAVING count(*) > 1")
        source = " FROM manufacturing_order o" if table == "manufacturing_order" else DOCUMENTS
        wrong += db.rows(f"SELECT {value} {source} WHERE {value} !~ ('{pattern}')")
    return wrong


def _references(db: SeedDb) -> list[Any]:
    """끊긴 외래키, 짝 없는 문서."""
    wrong: list[Any] = []
    for name, table, parent, match, not_null in db.rows(FOREIGN_KEYS):
        if db.rows(
            f"SELECT 1 FROM {table} a WHERE {not_null}"
            f" AND NOT EXISTS (SELECT 1 FROM {parent} b WHERE {match}) LIMIT 1"
        ):
            wrong.append(name)
    wrong += db.rows(
        f"SELECT i.incident_no {DOCUMENTS} WHERE i.status = '완료' AND"
        " (r.rca_id IS NULL OR c.capa_id IS NULL OR v.capa_id IS NULL OR f.incident_id IS NULL"
        "  OR NOT EXISTS (SELECT 1 FROM capa_eval_batch e WHERE e.rca_id = r.rca_id)"
        "  OR NOT EXISTS (SELECT 1 FROM capa_action a WHERE a.rca_id = r.rca_id))"
    )
    wrong += db.rows(
        "SELECT a.rca_id FROM capa_action a LEFT JOIN capa_plan p USING (rca_id)"
        " WHERE p.rca_id IS NULL"
    )
    # 하한 미달 배치 = 사건이 있는 배치, 모두 종결
    wrong += db.rows(
        "SELECT o.batch_no, i.status FROM manufacturing_order o"
        f" JOIN br_step s ON s.order_id = o.order_id AND s.step_no = {TABLETING}"
        " LEFT JOIN incident_report i ON i.order_id = o.order_id"
        f" WHERE (s.yield_pct < {LOWER}) <> (i.status IS NOT DISTINCT FROM '완료')"
    )
    return wrong


def _time_order(db: SeedDb) -> list[Any]:
    """발생 → 발생보고 → RCA → CAPA → 유효성 평가 → 종결."""
    wrong = db.rows(
        f"SELECT i.incident_no {DOCUMENTS} WHERE (i.occurred_from <= i.discovered_at"
        " AND i.discovered_at <= i.reported_at AND i.reported_at <= i.approved_at"
        " AND i.approved_at <= r.started_at AND r.started_at <= r.ended_at"
        " AND r.ended_at::date <= c.written_date AND c.written_date <= c.approved_date"
        " AND c.approved_date <= v.approved_at::date AND v.approved_at <= f.written_at"
        " AND v.approved_at <= c.report_approved_at AND c.report_approved_at <= f.qa_approved_at"
        " AND f.written_at <= f.qa_approved_at) IS NOT TRUE"
    )
    [[count]] = db.rows("SELECT count(*) FROM incident_report")
    return wrong if count == str(N_INCIDENTS) else [*wrong, ("사건 수", count)]


def _saved_ids(db: SeedDb) -> list[Any]:
    """서버가 저장한 에이전트 결과의 사건·배치가 실행한 사건과 같고 실재한다."""
    wrong = db.rows(
        "SELECT n.run_id FROM rca_agent_run n LEFT JOIN incident_report i USING (incident_id)"
        " LEFT JOIN rca_report r USING (incident_id)"
        " WHERE i.incident_id IS NULL OR r.rca_id IS NULL"
    )
    wrong += db.rows(
        "SELECT n.run_id FROM capa_agent_run n LEFT JOIN capa_plan c USING (rca_id)"
        " WHERE c.rca_id IS NULL"
    )
    # 평가 배치는 같은 제품의 다른 배치
    return wrong + db.rows(
        f"SELECT f.batch_no, o.batch_no {EVAL_BATCHES}"
        " WHERE o.order_id = f.order_id OR o.ps_id <> f.ps_id"
    )


def _eval_step(db: SeedDb) -> list[Any]:
    """평가 배치가 연결된 공정에 수율 기록이 있다 (schema.sql: 이 공정 번호로 수율을 조회한다)."""
    return db.rows(
        f"SELECT f.batch_no, o.batch_no, e.step_no {EVAL_BATCHES}"
        " JOIN br_step s ON s.order_id = e.order_id AND s.step_no = e.step_no"
        " WHERE s.yield_pct IS NULL"
    )


KNOWN_STEP = [["717", "718", "1"]]
"""dump.sql의 알려진 결함. 타정은 3번 공정이다. 다른 값이 나오면 실패한다."""


def _eval_time(db: SeedDb) -> list[Any]:
    """평가 배치는 조치를 수행한 뒤에 끝난 배치다 (날짜 단위). 합성 배치는 날짜를 지어내서 뺀다."""
    return db.rows(
        f"SELECT DISTINCT f.batch_no, o.batch_no, s.work_end::date, a.actual_done_date"
        f" {EVAL_BATCHES}"
        " JOIN br_step s ON s.order_id = e.order_id AND s.step_no = i.step_no"
        " JOIN capa_action a ON (a.rca_id, a.cause_no, a.action_type)"
        " = (e.rca_id, e.cause_no, e.action_type)"
        " WHERE s.work_end::date < a.actual_done_date"
        f" AND f.batch_no <> ALL('{{{','.join(SYNTHETIC)}}}')"
    )


@pytest.mark.parametrize("run", [1, 2, 3], ids=lambda n: f"run{n}")
async def test_consistency(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    subtests: pytest.Subtests,
    run: int,
) -> None:
    db = seed_db
    db.load()
    writes = Writes(seed_database)
    await _close_851(client, db)
    answers = _write_csvs(tmp_path, seed=run)

    def read(batch_no: str, *, with_trial: bool) -> Any:
        path = tmp_path / f"{batch_no}.csv" if batch_no in answers else TRACE_FILE
        return read_trace(batch_no, with_trial=with_trial, path=path)

    monkeypatch.setattr(demo_service, "read_trace", read)
    for batch in SYNTHETIC:
        monkeypatch.setitem(demo_service.PREVIOUS_BATCH, batch, "850")
    await _login(client, "pro")
    incidents = [(await _load_demo(client, batch))["incident_id"] for batch in SYNTHETIC]
    for incident in filter(None, incidents):
        await _close(client, db, incident)

    from_agent = (writes.total > 0, writes.in_agent)

    async def write() -> None:
        async with seed_database.transaction() as session:
            await session.execute(text("DELETE FROM notification WHERE false"))

    await write()
    outside = writes.in_agent
    await _in_agent(write)
    detects = (outside, writes.in_agent) == (from_agent[1], from_agent[1] + 1)

    results = {
        "결과 1. 생산량·수율": await _yield_and_quantity(client, db, answers),
        "결과 2. 식별자": _identifiers(db),
        "결과 3. 참조·고아 문서": _references(db),
        "결과 4. 시각 순서": _time_order(db),
        "도구 1. 저장된 사건·배치 ID": _saved_ids(db),
        "도구 2. 에이전트의 직접 DB 쓰기": []
        if from_agent == (True, 0) and detects
        else [from_agent, detects],
        "연결 1. 평가 배치의 공정": _eval_step(db),
        "연결 2. 평가 배치의 생산 시점": _eval_time(db),
    }
    for name, wrong in results.items():
        print(f"\n[TC-07 {run}회] {name}: {'통과' if not wrong else f'실패 {wrong}'}", end="")
        with subtests.test(name):
            if name == "연결 1. 평가 배치의 공정" and wrong == KNOWN_STEP:
                pytest.xfail("시연 데이터 결함: dump.sql이 717의 평가 배치를 1번 공정에 연결한다")
            assert wrong == []


def test_agents_cannot_reach_the_database() -> None:
    """app/agents는 DB 세션·ORM·저장 코드를 import하지 않는다 (벡터 검색만 예외)."""
    allowed = {"app.repositories.vector_search_repository", "app.agents.memory"}
    bad = []
    for path in (ROOT / "app" / "agents").rglob("*.py"):
        if path.name == "memory.py":  # 대화 기억 저장소 (문서가 아니다)
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            bad += [
                (path.name, n)
                for n in names
                if re.match(r"(sqlalchemy|psycopg|app\.(db|models|repositories|services))\b", n)
                and not any(n.startswith(a) or a.startswith(f"{n}.") for a in allowed)
            ]
    assert bad == []


REAL = sorted(ROOT.glob("scripts/out/tc02-rca/*_run_*.json")) + sorted(
    ROOT.glob("scripts/out/tc03-*[0-9]/*_rca.json")
)


@pytest.mark.skipif(not REAL, reason="TC-02·03 실행 결과가 없음")
def test_real_ai_documents_use_real_batches() -> None:
    """TC-02·03에서 실제 AI가 쓴 RCA: 대상 배치가 맞고, 인용한 배치 번호가 모두 실재한다."""
    real = {str(n) for r in (range(704, 719), range(838, 853)) for n in r}
    wrong, cited = [], 0
    for path in REAL:
        data = json.loads(path.read_text())
        result = data["result"]
        if result["focus"]["batch_no"] != data["batch"]:
            wrong.append((path.name, "대상", result["focus"]["batch_no"]))
        if not result["rca_no"].endswith(f"-{data['batch']}"):
            wrong.append((path.name, "번호", result["rca_no"]))
        numbers = re.findall(
            r"배치\s*(\d{3})(?!\d|\.\d|\s*N\b)", json.dumps(result, ensure_ascii=False)
        )
        numbers += [c["batch_no"] for c in result["similar_cases"]]
        cited += len(numbers)
        wrong += [(path.name, "인용", n) for n in numbers if n not in real]
    print(f"\n[TC-07 AI 문서] {len(REAL)}개, 인용한 배치 번호 {cited}건, 오류 {len(wrong)}건")
    assert wrong == []
