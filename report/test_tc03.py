"""TC-03 (FR-03): 근본원인별 CA·PA, 조치 전후 비교 유효성 평가, 품질 담당자 종결.

    uv run pytest report/test_tc03.py -s                 # LLM 안 씀 (대본 Agent, 약 30초)
    RUN_LLM_TC=1 uv run pytest report/test_tc03.py -s    # + 717·851 1회씩 (실제 LLM, 과금)

① CAPA 계획과 조치마다 추적 번호가 있고, 필수 기록(계획, 실행 상태, 후속 배치 모니터링, 품질
  담당자 평가)이 시나리오마다 90% 이상 채워진다.
② 조치 전후 배치 수율 비교와 품질 담당자의 종합 판정(효과적·미흡·추가 관찰)을 확인할 수 있고,
  품질 담당자의 승인으로 종결된다.
(본문) 채택 원인마다 CA·PA가 있고, 사전 합격기준과 조치 전후 근본원인 지표를 볼 수 있다.

  조치마다 근거 문서(사내 SOP 또는 KGMP, 지난 사례 인용은 제외)가 1건 이상 있다.

시간·토큰과 근거 문서 중 KGMP 건수는 참고로만 출력한다 (합격 여부와 무관).

717은 시연 API가 조치 수행을 지원하지 않아, 조치 완료 기록을 DB에 직접 넣는다 (현장 입력 대신).
결과는 scripts/out/tc03-capa/{배치}.json에 남긴다 (gitignore).
"""

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.agents import AgentRegistry, agent_registry
from app.core.config import get_settings
from app.core.embeddings import get_embedder
from app.db import Database
from app.db.vector import vector_database
from app.services.capa_agent_service import capa_runs
from app.services.rca_service import rca_runs
from tests.db.test_demo import _approve_capa, _write_capa, demo_registry  # noqa: F401
from tests.db.test_seed import (
    SeedDb,
    _load_demo,
    _login,
    _ok,
    seed_database,  # noqa: F401 (fixture)
    seed_db,  # noqa: F401 (fixture)
)

pytestmark = pytest.mark.anyio
llm = pytest.mark.skipif(not os.getenv("RUN_LLM_TC"), reason="RUN_LLM_TC=1일 때만 (과금)")

OUT = Path(__file__).resolve().parents[1] / "scripts" / "out" / "tc03-capa"
AFTER = {"717": "718", "851": "852"}
MIN_COMPLETE = 0.9
JUDGMENTS = {"효과적", "미흡", "추가 관찰"}
REOPEN = (
    "TRUNCATE rca_report, completion_report CASCADE;"
    " UPDATE incident_report SET status = 'RCA 진행 중' WHERE incident_no = 'INC-SIM-17-717'"
)
DONE = (
    "UPDATE capa_action SET status = '완료', actual_done_date = current_date,"
    " status_updated_date = current_date, execution_evidence = '시험 수행 기록'"
    " WHERE actual_done_date IS NULL"
)


@pytest.fixture(scope="module")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module", autouse=True)
async def _one_loop(anyio_backend: str):
    """모듈 전체가 이벤트 루프 하나를 쓴다 (캐시된 LLM 클라이언트가 닫힌 루프에 묶이지 않게)."""
    yield


# ── 판정 주입 (LLM 안 씀) ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("yield_pct", "effectiveness", "overall"),
    [(None, "판단 보류", "추가 관찰"), (94.0, "미흡", "미흡"), (98.0, "유효", "효과적")],
    ids=["no-batch", "below-limit", "good"],
)
async def test_injected_judgment(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,  # noqa: F811
    yield_pct: float | None,
    effectiveness: str,
    overall: str,
) -> None:
    """조치 후 배치(852)의 수율을 바꿔 넣으면 판정도 그에 맞게 바뀐다."""
    seed_db.load()
    incident, rca = await _approve_capa(client, seed_db)
    if yield_pct is None:
        # 시연 조치 API는 852를 적재하므로, 조치 후 배치가 없는 경우는 수행 기록을 직접 넣는다
        seed_db.rows(DONE)
        await _ok(client, "POST", f"/capa/{incident}")
    else:
        await _load_demo(client, "852")
        seed_db.rows(
            f"UPDATE br_step SET yield_pct = {yield_pct} WHERE step_no = 3 AND order_id ="
            " (SELECT order_id FROM manufacturing_order WHERE batch_no = '852')"
        )
        await _ok(client, "POST", f"/demo/capa/{incident}/actions")
    await capa_runs.wait(rca)
    got = {r[0] for r in seed_db.rows("SELECT effectiveness FROM capa_action WHERE rca_id = 2")}
    final = seed_db.rows(
        "SELECT overall_judgment FROM capa_effectiveness_review r"
        f" JOIN capa_plan p USING (capa_id) WHERE p.rca_id = {rca}"
    )
    print(f"\n[TC-03 주입] 조치 후 {yield_pct}% → {got}, 종합 {final}")
    assert (got, final) == ({effectiveness}, [[overall]])


# ── 근본원인 지표 비교 (LLM 안 씀) ───────────────────────────────────────────

METRICS = {
    "ipc_powder_container_open": "용기 개방 시간(분)",
    "ipc_powder_container_wait": "용기 대기 시간(분)",
    "ipc_powder_container_moisture": "투입 수분(%)",
    "ejection_max": "최대 배출력(N)",
}
"""정답 원인(용기 개방 대기 → 흡습 → 배출력 상승)의 단계별 지표. 모두 낮을수록 좋다."""
OPEN, MAX_OPEN = "ipc_powder_container_open", 3.0
"""SOP 6.2의 개방 시간 상한(분)."""
# fmt: off
METRIC_ANSWERS = {  # 일탈 배치 → 지표 → (조치 전, 조치 후)
    "717": dict(zip(METRICS, [(19.2, 3.0), (33.6, 25.0), (3.394, 3.1), (295.7, 155.0)],
                    strict=True)),
    "851": dict(zip(METRICS, [(18.2, 3.0), (32.6, 25.0), (3.382, 3.1), (288.0, 155.0)],
                    strict=True)),
}
# fmt: on
type Metrics = dict[str, tuple[float | None, float | None]]


def _metrics(db: SeedDb, batch: str) -> Metrics:
    """타정 공정의 (일탈 배치 값, 조치 후 배치 값). IPC는 용기별 평균. 기록이 없으면 None."""
    values = {
        (b, name): float(value)
        for b, name, value in db.rows(
            "SELECT o.batch_no, 'ipc_' || i.item_code, avg(r.measured_value)"
            " FROM br_ipc_result r JOIN ipc_item i USING (ipc_item_id)"
            " JOIN manufacturing_order o USING (order_id)"
            " WHERE r.step_no = 3 AND r.measured_value IS NOT NULL GROUP BY 1, 2"
            " UNION ALL SELECT o.batch_no, 'ejection_max', t.ejection_max"
            " FROM br_tableting_summary t JOIN manufacturing_order o USING (order_id)"
            " WHERE t.step_no = 3 AND t.ejection_max IS NOT NULL"
        )
    }
    return {m: (values.get((batch, m)), values.get((AFTER[batch], m))) for m in METRICS}


def _judge_metric(name: str, before: float | None, after: float | None) -> str:
    """지표 하나의 자동 판정. 개선: 조치 전보다 낮고, 개방 시간은 SOP 상한 이하."""
    if before is None or after is None:
        return "판단 보류"
    if after >= before or (name == OPEN and after > MAX_OPEN):
        return "미흡"
    return "유효"


def _judge_metrics(metrics: Metrics) -> tuple[str, dict[str, str]]:
    """(종합, 지표별). 하나라도 미흡이면 미흡, 아니고 보류가 있으면 판단 보류."""
    each = {name: _judge_metric(name, *values) for name, values in metrics.items()}
    verdicts = set(each.values())
    total = next((v for v in ("미흡", "판단 보류") if v in verdicts), "유효")
    return total if each else "판단 보류", each


def _wrong_cards(cards: list[dict[str, Any]], truth: Metrics) -> list[str]:
    """앱의 지표 카드 중 원본과 값이 다른 것."""

    def close(shown: float | None, true: float | None) -> bool:
        return None not in (shown, true) and shown == pytest.approx(true, rel=0.01)

    return [
        c["variable"]
        for c in cards
        if c["variable"] in truth
        and not all(map(close, (c["before"], c["after"]), truth[c["variable"]]))
    ]


@pytest.mark.parametrize("batch", ["717", "851"])
async def test_root_cause_metrics(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,  # noqa: F811
    batch: str,
) -> None:
    """근본원인 지표로 조치 효과를 자동 판정하고, 나빠진 값·없는 값을 넣으면 판정이 바뀐다."""
    seed_db.load()
    if batch == "851":
        incident, rca = await _approve_capa(client, seed_db)
        # 대본 RCA에는 지표가 없어 R1에 연결해 넣는다 (카드는 이 표를 보고 만든다)
        seed_db.rows(
            "INSERT INTO rca_data_source"
            " (rca_id, source_system, data_item, variable_name, related_causes)"
            f" SELECT {rca}, '기타', v, v, 'R1'"
            f" FROM unnest(ARRAY{list(METRICS)}) AS t(v)"
        )
        await _ok(client, "POST", f"/demo/capa/{incident}/actions")  # 852도 적재한다
        await capa_runs.wait(rca)
        cards = (await _ok(client, "GET", f"/capa/{incident}/effectiveness"))["metrics"]
        assert METRICS.keys() <= {c["variable"] for c in cards}
        assert not _wrong_cards(cards, _metrics(seed_db, batch))

    got = _metrics(seed_db, batch)
    total, each = _judge_metrics(got)
    for name, (a, b) in got.items():
        print(
            f"\n[TC-03 지표] {batch}→{AFTER[batch]} {METRICS[name]}: {a} → {b} {each[name]}", end=""
        )
    print(f"\n[TC-03 지표] {batch} 종합 판정: {total}")
    for name, answer in METRIC_ANSWERS[batch].items():
        assert got[name] == pytest.approx(answer, abs=0.001), METRICS[name]
    assert total == "유효"

    # 나빠진 값·없는 값을 넣으면 판정이 바뀌는지
    for name, (before, _) in got.items():
        for value, want in ((before, "미흡"), (None, "판단 보류")):
            total, each = _judge_metrics({**got, name: (before, value)})
            assert (total, each[name]) == (want, want), name
    assert _judge_metrics({**got, OPEN: (got[OPEN][0], MAX_OPEN)})[0] == "유효"
    assert _judge_metrics({**got, OPEN: (got[OPEN][0], MAX_OPEN + 0.1)})[0] == "미흡"
    mixed = {**got, OPEN: (None, None), "ejection_max": (155.0, 300.0)}
    assert _judge_metrics(mixed)[0] == "미흡"
    assert _judge_metrics({})[0] == "판단 보류"
    assert _wrong_cards([{"variable": OPEN, "before": got[OPEN][0], "after": 99.0}], got) == [OPEN]


# ── 시나리오 (CAPA 보고서 → 조치 → 평가 → 종결) ─────────────────────────────

type Checks = dict[str, tuple[bool, Any]]


def _true_yield(db: SeedDb, batch: str) -> float:
    """원본 기록(양품 수 / 제조지시 수량)으로 계산한 타정 수율."""
    [[value]] = db.rows(
        "SELECT s.actual_output / o.batch_size * 100 FROM br_step s"
        f" JOIN manufacturing_order o USING (order_id) WHERE o.batch_no = '{batch}'"
        " AND s.step_no = 3"
    )
    return float(value)


def _records(
    report: dict[str, Any],
    records: list[dict[str, Any]],
    evals: list[dict[str, Any]],
    review: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """① 필수 기록: 묶음 → 칸 → 값. 값이 비었으면 빠진 기록이다."""
    plan = report["sections"]["plan"]
    planned = ("risk_desc", "action_desc", "scope", "department", "due_date", "assignee",
               "eval_metric", "eval_scope", "eval_period", "acceptance_criteria")  # fmt: skip
    tracked = ("status", "status_updated_date", "actual_done_date", "execution_evidence")
    evaluated = ("evaluated_at", "eval_result", "effectiveness", "judgment_basis")
    monitoring: dict[str, Any] = {}
    for r in records:
        batches = r["eval_batches"]
        monitoring[f"{r['action_id']}.후속 배치"] = batches
        for key in ("batch_no", "yield_pct", "yield_lower_limit", "work_end"):
            monitoring[f"{r['action_id']}.{key}"] = bool(batches) and all(
                b[key] is not None for b in batches
            )
    for e in evals:
        prefix = "CA" if e["action_type"] == "시정조치" else "PA"
        monitoring |= {f"{prefix}-R{e['cause_no']}-01.{k}": e[k] for k in evaluated}
    return {
        "계획": {
            **{k: plan[k] for k in ("capa_no", "plan_version", "written_date", "owner")},
            **{k: plan[k] for k in ("approver", "approved_date")},
            "report_approved_at": report["report_approved_at"],
            **{f"{a['action_id']}.{k}": a[k] for a in plan["actions"] for k in planned},
        },
        "실행 상태": {f"{r['action_id']}.{k}": r[k] for r in records for k in tracked},
        "후속 배치 모니터링": monitoring,
        "품질 담당자 평가": {
            k: review[k]
            for k in (
                "evidence_summary",
                "review_opinion",
                "overall_judgment",
                "reviewer",
                "approved_at",
            )  # fmt: skip
        },
    }


def _completeness(groups: dict[str, dict[str, Any]]) -> tuple[float, list[str]]:
    """(채운 비율, 빠진 칸)."""
    cells = {f"{group}/{k}": v for group, items in groups.items() for k, v in items.items()}
    missing = [k for k, v in cells.items() if not v]
    return (len(cells) - len(missing)) / len(cells), missing


async def _scenario(
    client: AsyncClient, db: SeedDb, batch: str, incident: int, rca: int
) -> tuple[Checks, dict[str, Any]]:
    """CAPA 보고서 초안이 있는 사건을 종결까지 진행하고 ①②를 검사한다. 품질 담당자로 시작한다."""
    capa = f"/capa/{incident}"
    status = f"SELECT status FROM incident_report WHERE incident_id = {incident}"

    async def code(url: str) -> int:
        return (await client.post(f"/api/v1{url}")).status_code

    # 조치 수행 → 평가 초안
    await _ok(client, "POST", f"{capa}/approve")
    if batch == "851":
        await _ok(client, "POST", f"/demo{capa}/actions")  # 852도 적재한다
    else:
        db.rows(DONE)
        await _ok(client, "POST", capa)
    await capa_runs.wait(rca)

    # 종결: 품질 담당자의 평가 전에는 막히고, 다른 역할은 승인하지 못한다
    blocked = [await code(f"/completion/{incident}/approve")]
    await _login(client, "pro")
    blocked.append(await code(f"{capa}/effectiveness/approve"))
    blocked.append(await code(f"/completion/{incident}/approve"))
    [[before_close]] = db.rows(status)
    await _login(client, "qa")
    draft = (await _ok(client, "GET", f"{capa}/effectiveness"))["review"]
    opinion = {"review_opinion": "사전 합격기준에 따라 조치 전후 배치를 비교해 확인함"}
    await _ok(client, "PATCH", f"{capa}/effectiveness", opinion)
    await _ok(client, "POST", f"{capa}/effectiveness/approve")
    blocked.append(await code(f"/completion/{incident}/approve"))  # CAPA 보고서 승인 전
    await _ok(client, "POST", f"{capa}/report/approve")
    final = {"final_disposition": "출하 승인", "qa_review_comment": "CAPA 유효성 확인"}
    await _ok(client, "PATCH", f"/completion/{incident}", final)
    await _ok(client, "POST", f"/completion/{incident}/approve")
    [closed] = db.rows(
        "SELECT i.status, f.qa_approver_id = i.qa_id, f.qa_approved_at IS NOT NULL"
        " FROM incident_report i JOIN completion_report f USING (incident_id)"
        f" WHERE i.incident_id = {incident}"
    )

    # 종결 뒤 남은 기록
    report = await _ok(client, "GET", capa)
    records = (await _ok(client, "GET", f"{capa}/actions"))["items"]
    page = await _ok(client, "GET", f"{capa}/effectiveness")
    [[raw]] = db.rows(
        "SELECT replace(json_agg(q)::jsonb::text, '|', '/') FROM (SELECT cause_no, action_type,"
        f" evaluated_at, effectiveness, coalesce(eval_result, '') <> '' AS eval_result,"
        " coalesce(judgment_basis, '') <> '' AS judgment_basis"
        f" FROM capa_action WHERE rca_id = {rca}) q"
    )
    evals = json.loads(raw)
    plan, review = report["sections"]["plan"], page["review"]
    ids = [a["action_id"] for a in plan["actions"]]
    wanted = {f"{t}-{c['label']}-01" for c in plan["root_causes"] for t in ("CA", "PA")}
    groups = _records(report, records, evals, review)
    rate, missing = _completeness(groups)
    by_group = {name: f"{_completeness({name: g})[0]:.0%}" for name, g in groups.items()}
    chart = {p["batch_no"]: p for p in page["yield_chart"]}
    before, after = chart.get(batch), chart.get(AFTER[batch])
    shown = [float(p["yield_pct"]) if p and p["yield_pct"] else None for p in (before, after)]
    truth = [_true_yield(db, b) for b in (batch, AFTER[batch])]
    cards = {
        c["label"]: (c["before"], c["after"])
        for c in page["metrics"]
        if None not in (c["before"], c["after"])
    }
    [[qa_name]] = db.rows("SELECT person_name FROM people WHERE login_id = 'qa'")

    checks: Checks = {
        "① 추적 번호": (
            bool(report["capa_no"])
            and bool(ids)
            and len(ids) == len(set(ids))
            and all(re.fullmatch(r"(CA|PA)-R\d+-01", i) for i in ids)
            and sorted(r["action_id"] for r in records) == sorted(ids),
            f"{report['capa_no']} {ids}",
        ),
        "① 필수 기록 90% 이상": (
            rate >= MIN_COMPLETE,
            f"{rate:.1%} {by_group} 빠진 칸 {missing}",
        ),
        "② 조치 전후 수율 비교": (
            None not in shown
            and (before["phase"], after["phase"]) == ("일탈", "조치 후")
            and all(abs(a - b) <= 0.1 for a, b in zip(shown, truth, strict=True)),
            f"{batch} {shown[0]}% → {AFTER[batch]} {shown[1]}%",
        ),
        "② 품질 담당자 종합 판정": (
            review["overall_judgment"] in JUDGMENTS
            and bool(review["reviewer"])
            and review["reviewer"]["person_name"] == qa_name
            and bool(review["approved_at"])
            and draft["reviewer"] is None,
            f"{review['overall_judgment']} ({(review['reviewer'] or {}).get('person_name')})",
        ),
        "② 품질 담당자 승인으로 종결": (
            closed == ["완료", "t", "t"]
            and before_close == "CAPA 진행 중"
            and all(c in (403, 404, 409) for c in blocked),
            f"{closed[0]}, 앞선 승인 차단 {blocked}",
        ),
        "본문: 원인마다 CA·PA": (bool(wanted) and set(ids) == wanted, sorted(wanted)),
        "본문: 사전 합격기준": (
            bool(plan["actions"]) and all(a["acceptance_criteria"] for a in plan["actions"]),
            f"{len(plan['actions'])}건",
        ),
        "본문: 근본원인 지표 전후 비교": (bool(cards), cards),
    }
    saved = {"report": report, "records": records, "effectiveness": page, "evals": evals}
    return checks, saved


def _show(title: str, checks: Checks) -> list[str]:
    """항목별 결과를 출력하고 실패한 항목을 돌려준다."""
    print(f"\n[TC-03 {title}]")
    for name, (ok, note) in checks.items():
        print(f"  {'O' if ok else 'X'} {name} {note}")
    return [name for name, (ok, _) in checks.items() if not ok]


async def test_scripted_scenario(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    demo_registry: AgentRegistry,  # noqa: F811
) -> None:
    """851을 대본 Agent로 종결까지 (LLM 안 씀). 검사 코드와 종결 API를 확인한다."""
    seed_db.load()
    incident, rca = await _write_capa(client, seed_db)
    checks, _ = await _scenario(client, seed_db, "851", incident, rca)
    checks.pop("본문: 근본원인 지표 전후 비교")  # 대본 RCA에는 지표가 없다 (위 지표 테스트가 본다)
    assert not _show("851 대본", checks)
    # 빈 칸이 10%를 넘으면 미달로 잡는지
    assert _completeness({"a": {"x": 1, "y": None}}) == (0.5, ["a/y"])


# ── 실제 LLM ─────────────────────────────────────────────────────────────────


class RunLog(logging.Handler):
    """`agent run finished` 로그의 토큰 합 (참고용)."""

    def __init__(self) -> None:
        super().__init__()
        self.tokens = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage() == "agent run finished":
            for key in ("input_tokens", "output_tokens"):
                self.tokens += getattr(record, key, None) or 0


@pytest.fixture
async def run_log():
    settings = get_settings()
    vector_database.connect(
        settings.QDRANT_URL,
        settings.QDRANT_API_KEY.get_secret_value(),
        timeout=settings.QDRANT_TIMEOUT_SECONDS,
    )
    get_embedder()
    agent_registry.attach_memory(InMemorySaver(), InMemoryStore())
    handler = RunLog()
    log = logging.getLogger("app.services.agent_service")
    log.addHandler(handler)
    yield handler
    log.removeHandler(handler)
    await vector_database.disconnect()


def _uncited(report: dict[str, Any]) -> list[str]:
    """직접 인용한 사내 SOP·KGMP가 없는 조치."""
    cited = {a for e in report["document_evidence"] if not e["reference"] for a in e["action_ids"]}
    return [
        a["action_id"] for a in report["sections"]["plan"]["actions"] if a["action_id"] not in cited
    ]


def test_uncited() -> None:
    """근거가 없거나 지난 사례만 인용한 조치를 잡는다 (LLM 안 씀)."""
    ids = ["CA-R1-01", "PA-R1-01", "CA-R2-01"]
    report = {
        "sections": {"plan": {"actions": [{"action_id": i} for i in ids]}},
        "document_evidence": [
            {"reference": False, "action_ids": ids[:1]},
            {"reference": True, "action_ids": ids[1:2]},
        ],
    }
    assert _uncited(report) == ids[1:]


@llm
@pytest.mark.parametrize("batch", ["717", "851"])
async def test_tc03(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    seed_database: Database,  # noqa: F811
    run_log: RunLog,
    batch: str,
) -> None:
    seed_db.load()
    started = time.perf_counter()
    # RCA → 승인 → CAPA 보고서 초안
    if batch == "851":
        incident, rca = await _write_capa(client, seed_db)
    else:
        seed_db.rows(REOPEN)
        [[found]] = seed_db.rows(
            "SELECT incident_id FROM incident_report WHERE incident_no = 'INC-SIM-17-717'"
        )
        incident = int(found)
        await _login(client, "pro")
        await _ok(client, "POST", f"/rca/{incident}", {})
        await rca_runs.wait(incident)
        await _ok(client, "POST", f"/rca/{incident}/report/submit")
        await _login(client, "qa")
        await _ok(client, "POST", f"/rca/{incident}/report/approve")
        [[rca]] = seed_db.rows(f"SELECT rca_id FROM rca_report WHERE incident_id = {incident}")
        rca = int(rca)
        await capa_runs.wait(rca)

    checks, saved = await _scenario(client, seed_db, batch, incident, rca)
    seconds = time.perf_counter() - started
    kgmp = [e["location"] for e in saved["report"]["document_evidence"] if e["source"] == "kgmp"]
    OUT.mkdir(parents=True, exist_ok=True)
    result = {
        "checks": checks,
        "kgmp": kgmp,
        "seconds": round(seconds, 1),
        "tokens": run_log.tokens,
    }
    (OUT / f"{batch}.json").write_text(
        json.dumps({**result, **saved}, ensure_ascii=False, indent=1)
    )
    failed = _show(batch, checks)
    uncited = _uncited(saved["report"])
    print(f"  {'X' if uncited else 'O'} 본문: 조치별 근거 문서 (없는 조치 {uncited})")
    print(f"  (참고) KGMP 인용 {len(kgmp)}건 {kgmp}")
    print(f"  (참고) RCA부터 종결까지 {seconds:.0f}초, 토큰 {run_log.tokens:,}")
    assert not failed
    assert not uncited
