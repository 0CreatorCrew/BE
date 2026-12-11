"""RCA API — 실제 PostgreSQL 18 (testcontainers) + 대본 RCA 그래프.

그래프는 LLM 없이 진행 단계(1~6)를 내보내고 실제 컨텍스트로 만든 `RcaResult`를 돌려준다.
서비스의 백그라운드 실행·진행 저장·결과 저장·다시 분석 규칙과
진행 SSE(이탈·재진입 시 실제 진행과 같은 스냅샷)를 확인한다.
"""

import asyncio
import json
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.graph import START, StateGraph
from sqlalchemy import insert, select, text, update

from app.agents import Agent, AgentRegistry
from app.agents.progress import emit_step
from app.agents.rca.state import CONTEXT_KEY, RcaState
from app.agents.tools._tooling import as_context
from app.api.deps import get_agent_registry
from app.core.config import get_settings
from app.db import Database
from app.main import app
from app.models import (
    CapaPlan,
    IncidentReport,
    Notification,
    People,
    RcaAgentRun,
    RcaDataSource,
    RcaFiveWhy,
    RcaHypothesis,
    RcaReport,
    RcaReportFieldEdit,
    RcaRootCause,
)
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.agent import EndUser
from app.schemas.investigation import EvidenceRef
from app.schemas.rca import PHASE_LABELS, RcaProgressResponse, RcaStartRequest
from app.schemas.rca_agent import (
    EvidenceRow,
    HypothesisOutcome,
    RcaResult,
    ReportDraft,
    RootCauseResult,
    WhyEvidence,
    WhyStep,
)
from app.services import background
from app.services.agent_service import AgentService
from app.services.investigation_context_service import InvestigationContextService
from app.services.rca_service import RcaService, rca_runs
from tests.conftest import build_model_probe, other_model
from tests.db.accounts import login, password_hash
from tests.db.test_investigation_context import _seed

pytestmark = pytest.mark.anyio

INCIDENT = 1
URL = f"/api/v1/rca/{INCIDENT}"


def _result(ctx: Any, observed: str) -> RcaResult:
    # 시연 데이터(test_seed)에는 셋업 시간이 없다.
    variable = "setup_duration_min" if "setup_duration_min" in ctx.variables else "ejection_max"
    info = ctx.variables[variable]
    why = WhyStep(
        seq=1,
        question="왜 수율이 낮았나",
        answer=f"{info.label}이(가) 평소보다 컸다",
        confirmation="확인",
        evidence=[
            WhyEvidence(
                kind="stat",
                summary="z=4.1",
                tool="compare_to_usual",
                variables=[variable],
                ref=EvidenceRef(
                    kind="db", label="평소 값 비교", ref=f"compare_to_usual:{variable}"
                ),
            )
        ],
    )
    return RcaResult(
        hypotheses=[
            HypothesisOutcome(
                code="H2",
                category_6m="방법",
                title="셋업 장기화",
                statement="셋업이 길어져 폐기가 늘었다",
                key_variables=[variable],
                key_value="212분",
                review_status="채택",
                priority=1,
                score=0.71,
                rationale="확인 Why 1개",
                cause_label="R1",
                whys=[why, why.model_copy(update={"seq": 2, "confirmation": "추정"})],
                stop_reason="설정값 기록 없음",
            ),
            HypothesisOutcome(
                code="H1",
                category_6m="자재",
                title="주성분 로트",
                statement="로트 차이",
                review_status="보류",
                priority=2,
                score=0.3,
                rationale="근거 부족",
            ),
            HypothesisOutcome(
                code="H6",
                category_6m="환경",
                title="작업실 온습도",
                statement="온습도 기록 없음",
                review_status="미확인",
                priority=3,
                score=0.0,
                rationale="데이터 없음",
            ),
        ],
        root_causes=[
            RootCauseResult(
                cause_no=1,
                category_6m="방법",
                title="셋업 장기화",
                cause_desc="셋업이 212분으로 길어져 폐기가 늘었다",
                adoption_evidence="셋업 시간 z=4.1",
                hypothesis_codes=["H2"],
                primary_code="H2",
            )
        ],
        evidence_rows=[
            EvidenceRow(
                category_6m="방법",
                source_system=info.source_system,
                data_item=info.label,
                current_value="212분",
                usual_value="48분",
                factor_order=1,
                related_causes="R1",
                variable_name=variable,
            ),
            EvidenceRow(
                category_6m="자재",
                source_system="LIMS",
                data_item="주성분 로트",
                current_value="205",
                related_causes="보류",
            ),
        ],
        report=ReportDraft(
            observed_problem=observed,
            investigation_scope="비교 7배치",
            five_why="R1 셋업 장기화",
            other_hypotheses="자재 보류",
            limitations="환경 기록 없음",
        ),
        department=ctx.focus.department,
        evidence_ref="MES 배치 기록",
        summary="R1 셋업 장기화",
    )


CELLS = [
    {"category_6m": c, "hypothesis_code": code, "title": t, "detail": None, "status": "대기"}
    for c, code, t in (("방법", "H2", "셋업 장기화"), ("자재", "H1", "주성분 로트"))
]
RANKED = [
    {"category_6m": "방법", "hypothesis_code": "H2", "status": "결과",
     "cause_label": "R1", "review_status": "채택"},
    {"category_6m": "자재", "hypothesis_code": "H1", "status": "결과",
     "cause_label": None, "review_status": "보류"},
]  # fmt: skip


async def _scripted_progress(
    gates: dict[str, asyncio.Event] | None = None, *, fail: bool = False
) -> None:
    """실제 RCA 노드와 같은 모양의 진행 이벤트 (시작 → 완료, phase).

    gates[이름]이 있으면 그 일을 시작한 뒤 풀릴 때까지 멈춘다 (hypothesize·H2·H1·draft).
    """
    gates = gates or {}

    async def pause(name: str) -> None:
        if name in gates:
            await gates[name].wait()

    def start(stage: int, phase: str, **data: Any) -> None:
        emit_step(stage, PHASE_LABELS[phase], event="start", phase=phase, **data)

    def done(stage: int, phase: str, text: str, **data: Any) -> None:
        emit_step(stage, text, event="done", phase=phase, **data)

    start(1, "compare")
    done(1, "compare", "과거 7배치와 비교: 3개 항목 중 1개가 평소와 달라요")
    start(1, "train")
    done(1, "train", "데이터가 부족해 모델 학습을 건너뛰었어요", skipped=True)
    start(2, "hypothesize")
    await pause("hypothesize")
    done(2, "hypothesize", "원인 가설 2개를 세웠어요", five_why_total=2, cells=CELLS)
    for cell in CELLS:
        start(3, "five_why", **{**cell, "status": "5 Why 중"})
        await pause(cell["hypothesis_code"])
        if fail:
            raise RuntimeError("boom")
        done(
            3,
            "five_why",
            f"5 Why, {cell['category_6m']} '{cell['title']}': 2단계 중 1단계를 근거로 확인했어요",
            stop_reason=f"{cell['title']} 끝",
            **{**cell, "status": "5 Why 끝"},
        )
    start(4, "relate")
    done(4, "relate", "통계 검정: 항목 1개 중 1개가 수율과 유의한 관계예요")
    start(5, "consolidate")
    done(5, "consolidate", "가설 2개를 원인 후보 1개로 묶었어요")
    start(6, "prioritize")
    done(6, "prioritize", "유력한 원인 1개를 찾았어요: R1 셋업 장기화", cells=RANKED)
    start(6, "draft")
    await pause("draft")
    done(6, "draft", "조사 보고서 초안을 작성했어요")


def _fake_rca_graph(observed: str = "B8 타정 수율 96.506%", *, fail: bool = False):
    async def run(state: RcaState) -> dict:
        ctx = as_context(state[CONTEXT_KEY], CONTEXT_KEY)
        await _scripted_progress(fail=fail)
        return {"result": _result(ctx, observed)}

    builder = StateGraph(RcaState)
    builder.add_node("run", run)
    builder.add_edge(START, "run")
    return builder.compile()


def _use_graph(graph) -> AgentRegistry:
    registry = AgentRegistry()
    registry.register("rca", Agent(description="fake", graph_like=graph, chat=False))
    app.dependency_overrides[get_agent_registry] = lambda: registry
    return registry


@pytest.fixture
def rca_registry() -> Iterator[AgentRegistry]:
    yield _use_graph(_fake_rca_graph())
    app.dependency_overrides.pop(get_agent_registry, None)


async def _prepare(db: Database, status: str = "RCA 진행 중") -> None:
    await _seed(db)
    async with db.transaction() as session:
        await session.execute(
            insert(People),
            [
                {
                    "person_id": 7,
                    "person_name": "조사자",
                    "login_id": "user-7",
                    "pwd_hash": password_hash(),
                }
            ],
        )
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status=status, approver_id=7)
        )


async def _run(client: AsyncClient, body: dict | None = None) -> dict:
    response = await client.post(URL, json=body)
    assert response.status_code == 202, response.text
    await rca_runs.wait(INCIDENT)
    return response.json()


async def _count(db: Database, model) -> int:
    async with db.transaction() as session:
        return len(list(await session.scalars(select(model))))


async def test_rca_start_progress_and_result(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)

    accepted = await _run(client)
    assert accepted["run"]["run_no"] == 1
    assert accepted["run"]["status"] == "running"

    progress = await _final_progress(client)
    assert progress["run"]["status"] == "done"
    assert (progress["stage"], progress["stage_label"]) == (6, "분석 완료")
    assert (progress["five_why_done"], progress["five_why_total"]) == (2, 2)
    cells = {c["category_6m"]: c for c in progress["six_m"]}
    assert len(cells) == 6
    assert (cells["방법"]["status"], cells["방법"]["cause_label"]) == ("결과", "R1")
    assert cells["환경"]["status"] == "대기"
    # 시작 이벤트는 화면 목록에서 뺀다 (한 일만)
    assert all(s["data"].get("event") == "done" for s in progress["steps"])
    assert [s["text"] for s in progress["steps"]][-2:] == [
        "유력한 원인 1개를 찾았어요: R1 셋업 장기화",
        "조사 보고서 초안을 작성했어요",
    ]

    result = (await client.get(URL)).json()
    assert result["steps"] == progress["steps"] != []
    assert result["rca_no"] == "RCA-2021-0101-B8"
    assert result["focus"]["batch_no"] == "B8"
    labels = [c["label"] for c in result["cause_candidates"]]
    assert labels == ["R1", "?", "?"]
    assert result["cause_candidates"][0]["hypothesis_codes"] == ["H2"]
    values = [(c["value"], c["value_number"], c["value_unit"]) for c in result["cause_candidates"]]
    assert values == [("212분", 212, "분"), (None, None, None), (None, None, None)]
    assert result["focus"]["process_name"] == "타정"
    [factor] = result["factors"]
    assert (factor["current_value"], factor["usual_value"]) == ("212분", "48분")
    assert (factor["current_number"], factor["usual_number"], factor["unit"]) == (212, 48, "분")
    assert factor["related_causes"] == ["R1"]
    assert factor["series"] and factor["series"][-1]["is_focus"]
    assert [c["cause_label"] for c in result["six_m"] if c["cause_label"]] == ["R1"]
    card = result["five_whys"][0]
    assert (card["hypothesis_code"], card["stop_reason"]) == ("H2", "셋업 장기화 끝")
    assert card["steps"][0]["evidence"][0]["tool"] == "compare_to_usual"
    assert [h["code"] for h in result["hypotheses"]] == ["H2", "H1", "H6"]

    evidence = (await client.get(f"{URL}/evidence", params={"category_6m": "방법"})).json()
    assert evidence["summary"] == "셋업이 길어져 폐기가 늘었다"
    assert len(evidence["rows"]) == 1
    assert evidence["rows"][0]["related_causes"] == ["R1"]
    assert (evidence["current_label"], evidence["usual_label"]) == ("이번", "평소")
    assert evidence["series"][0]["points"]
    material = (await client.get(f"{URL}/evidence", params={"category_6m": "자재"})).json()
    assert (material["current_label"], material["usual_label"]) == ("로트 205", "평소")
    assert material["rows"][0]["related_causes"] == ["보류"]

    async with database.transaction() as session:
        incident = await session.get(IncidentReport, INCIDENT)
        assert incident.status == "RCA 보고서 작성 중"
        report = await session.scalar(select(RcaReport))
        assert report.investigator_id == 7
        root = await session.scalar(select(RcaRootCause))
        h2 = await session.scalar(
            select(RcaHypothesis).where(RcaHypothesis.hypothesis_code == "H2")
        )
        assert root.hypothesis_id == h2.hypothesis_id
        assert float(h2.score) == 0.71
    assert await _count(database, RcaFiveWhy) == 2
    assert await _count(database, RcaDataSource) == 2


async def test_rca_result_compares_similar_cases(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    await _run(client)

    cases = {c["batch_no"]: c for c in (await client.get(URL)).json()["similar_cases"]}
    assert list(cases) == ["B5", "B6", "B7"]  # 같은 주성분 로트 205
    case = cases["B7"]
    assert case["reason"] == "같은 주성분 로트 205"
    assert case["work_start"] == "2021-01-08T12:00:00+09:00"
    blank = {"focus_text": None, "case_text": None}
    assert case["rows"] == [
        {
            "variable": "yield_pct",
            "label": "타정 수율",
            "unit": "%",
            "focus_value": 96.506,
            "case_value": 99.0,
            "usual_value": 99.0,
            "diff": -2.494,
            **blank,
        },
        {
            "variable": "setup_duration_min",
            "label": "셋업 시간",
            "unit": "분",
            "focus_value": 212.0,
            "case_value": 48.0,
            "usual_value": 48.0,
            "diff": 164.0,
            **blank,
        },
        {
            "variable": None,
            "label": "주성분 로트",
            "unit": None,
            "focus_value": None,
            "case_value": None,
            "usual_value": None,
            "diff": None,
            "focus_text": "205",
            "case_text": "205",
        },
    ]
    # B5는 타정 요약이 없다 → 0이 아니라 null
    setup = cases["B5"]["rows"][1]
    assert (setup["focus_value"], setup["case_value"], setup["diff"]) == (212.0, None, None)


async def test_rca_rerun_keeps_edited_fields(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    # 수율 감지 모듈이 만든 알림: 이상 추세 → 수율 일탈, 일탈은 읽음
    for notification_type in ("수율 이상", "수율 일탈"):
        response = await client.post(
            "/api/v1/notifications/yield-events",
            json={
                "notification_type": notification_type,
                "order_id": 8,
                "step_no": 3,
                "yield_pct": "96.506",
                "recipient_ids": [7],
            },
        )
        assert response.status_code == 201, response.text
    await login(client, 7)
    deviation_id = response.json()["notifications"][0]["notification_id"]
    read = await client.post(f"/api/v1/notifications/{deviation_id}/read")
    alerts_before = {
        (n["notification_id"], n["read_at"])
        for n in (await client.get("/api/v1/notifications")).json()["items"]
    }
    assert read.status_code == 200 and len(alerts_before) == 2

    await _run(client)
    async with database.transaction() as session:
        report = await session.scalar(select(RcaReport))
        report.observed_problem = "사람이 고친 문장"
        report.limitations = "사람이 고친 한계"
        await session.execute(
            insert(RcaReportFieldEdit),
            [{"rca_id": report.rca_id, "field_key": "observed_problem", "editor_id": 7}],
        )

    _use_graph(_fake_rca_graph("새 문장"))
    accepted = await _run(client)
    assert accepted["run"]["run_no"] == 2

    async with database.transaction() as session:
        report = await session.scalar(select(RcaReport))
        assert report.observed_problem == "사람이 고친 문장"
        assert report.limitations == "환경 기록 없음"
    # 분석 결과는 교체 (쌓이지 않음)
    assert await _count(database, RcaHypothesis) == 3
    assert await _count(database, RcaFiveWhy) == 2
    # 알림은 수율 감지 결과로만 생긴다: 1차·2차 RCA 뒤에도 2건, 읽음 상태 그대로
    assert await _count(database, Notification) == 2
    listed = await client.get("/api/v1/notifications")
    assert {(n["notification_id"], n["read_at"]) for n in listed.json()["items"]} == alerts_before
    assert listed.json()["unread_count"] == 1


@pytest.mark.parametrize("department", ["타정 공정팀", None])
async def test_rca_fills_department_from_incident(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry, department: str | None
) -> None:
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(update(IncidentReport).values(department=department))

    await _run(client)
    async with database.transaction() as session:
        report = await session.scalar(select(RcaReport))
        assert report.department == department
        # 사람이 고친 부서는 다시 분석해도 그대로
        report.department = "품질보증팀"
        await session.execute(
            insert(RcaReportFieldEdit),
            [{"rca_id": report.rca_id, "field_key": "department", "editor_id": 7}],
        )

    await _run(client)
    async with database.transaction() as session:
        assert (await session.scalar(select(RcaReport))).department == "품질보증팀"


async def test_rca_failure_is_recorded(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    _use_graph(_fake_rca_graph(fail=True))
    await _run(client)

    progress = await _final_progress(client)
    assert progress["run"]["status"] == "failed"
    assert progress["steps"][-1]["text"] == "오류로 분석이 멈췄어요. 다시 시작해 주세요"
    assert progress["stage_label"] == "분석 중단"
    assert (await client.get(URL)).status_code == 404
    async with database.transaction() as session:
        assert (await session.get(IncidentReport, INCIDENT)).status == "RCA 진행 중"


async def _assert_conflict(client: AsyncClient, code: str) -> None:
    """RCA를 시작할 수 없는 원인은 문구가 아니라 code로 구별한다."""
    response = await client.post(URL)
    assert response.status_code == 409
    assert response.json()["code"] == code


@pytest.mark.parametrize("status", ["발생보고서 작성 중", "CAPA 진행 중"])
async def test_rca_start_rejects_wrong_status(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry, status: str
) -> None:
    await _prepare(database, status=status)
    await _assert_conflict(client, "rca_invalid_status")


async def test_rca_start_rejects_running_and_capa(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            insert(RcaAgentRun),
            [{"run_id": uuid.uuid4(), "incident_id": INCIDENT, "run_no": 1, "status": "running"}],
        )
    await _assert_conflict(client, "rca_running")

    async with database.transaction() as session:
        await session.execute(update(RcaAgentRun).values(status="done"))
    await _run(client)
    async with database.transaction() as session:
        report = await session.scalar(select(RcaReport))
        await session.execute(
            insert(CapaPlan),
            [
                {
                    "capa_no": "CAPA-1",
                    "plan_version": "1",
                    "written_date": date(2021, 2, 1),
                    "rca_id": report.rca_id,
                    "owner_id": 7,
                }
            ],
        )
    await _assert_conflict(client, "rca_locked")


async def test_rca_stale_run_expires(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    stale = uuid.uuid4()
    async with database.transaction() as session:
        await session.execute(
            insert(RcaAgentRun).values(
                run_id=stale,
                incident_id=INCIDENT,
                run_no=1,
                status="running",
                # DB 시계 기준 (컨테이너 시간대와 테스트 머신 시간대가 다를 수 있음)
                started_at=text("LOCALTIMESTAMP - interval '2 hours'"),
            )
        )

    accepted = await _run(client)
    assert accepted["run"]["run_no"] == 2
    async with database.transaction() as session:
        old = await session.get(RcaAgentRun, stale)
        assert old.status == "failed"
        assert old.steps[-1]["text"] == "시간이 초과돼 분석이 멈췄어요. 다시 시작해 주세요"


async def test_rca_not_found(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    assert (await client.post("/api/v1/rca/999")).status_code == 404
    assert (await client.get(f"{URL}/events")).status_code == 404
    assert (await client.get(URL)).status_code == 404
    assert (await client.post(URL, json={"investigator_id": 0})).status_code == 422


# ── 진행 SSE ────────────────────────────────────────────────────────────────


def _sse_events(body: str) -> list[str]:
    return [line.removeprefix("data: ") for line in body.splitlines() if line.startswith("data: ")]


async def _final_progress(client: AsyncClient) -> dict:
    """끝난 실행의 진행 상태. 실행 중이면 스트림이 닫히지 않으므로 끝난 뒤에만 쓴다."""
    first, last = _sse_events((await client.get(f"{URL}/events")).text)
    assert last == "[DONE]"
    return json.loads(first)["content"]


async def test_rca_events_after_done(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    assert (await client.get(f"{URL}/events")).status_code == 404  # 실행 기록 없음

    await _run(client)
    response = await client.get(f"{URL}/events")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.startswith("retry: 3000")
    first, last = _sse_events(response.text)
    assert last == "[DONE]"
    event = json.loads(first)
    assert event["type"] == "progress"
    assert event["content"]["run"]["status"] == "done"
    # 끝난 실행은 경과 시간이 고정된다
    assert event["content"]["run"]["elapsed_sec"] == event["content"]["run"]["duration_sec"]


async def test_rca_events_stale_run_ends_as_failed(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            insert(RcaAgentRun).values(
                run_id=uuid.uuid4(),
                incident_id=INCIDENT,
                run_no=1,
                status="running",
                started_at=text("LOCALTIMESTAMP - interval '2 hours'"),
            )
        )

    first, last = _sse_events((await client.get(f"{URL}/events")).text)

    assert json.loads(first)["content"]["run"]["status"] == "failed"
    assert last == "[DONE]"


def _paused_rca_graph(gates: dict[str, asyncio.Event]):
    """멈추는 대본 그래프. gates 키: hypothesize, H2·H1(5 Why), draft."""

    async def run(state: RcaState) -> dict:
        ctx = as_context(state[CONTEXT_KEY], CONTEXT_KEY)
        await _scripted_progress(gates)
        return {"result": _result(ctx, "관찰")}

    builder = StateGraph(RcaState)
    builder.add_node("run", run)
    builder.add_edge(START, "run")
    return builder.compile()


async def _snapshot(service: RcaService) -> RcaProgressResponse:
    """지금 진행 상태 (새 구독의 첫 스냅샷)."""
    watch = await service.watch_progress(INCIDENT)
    snapshot = await anext(watch)
    await watch.aclose()
    return snapshot


async def _wait_until(service: RcaService, check) -> RcaProgressResponse:
    for _ in range(250):
        progress = await _snapshot(service)
        if check(progress):
            return progress
        await asyncio.sleep(0.02)
    raise AssertionError(f"progress did not reach the expected state: {progress}")


async def test_rca_events_leave_and_return_match_live_progress(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """구독을 끊어도 분석은 계속된다.

    다시 구독하면 끊긴 사이의 진행까지 담긴 실제 상태부터 받는다.
    """
    await _prepare(database)
    gates = {"H2": asyncio.Event(), "H1": asyncio.Event()}
    registry = AgentRegistry()
    registry.register(
        "rca", Agent(description="paused", graph_like=_paused_rca_graph(gates), chat=False)
    )
    settings = get_settings().model_copy(update={"RCA_PROGRESS_POLL_SECONDS": 0.02})
    service = RcaService(
        database,
        AgentService(registry, settings),
        settings,
        repository_factory=RcaRepository,
        context_service_factory=lambda s: InvestigationContextService(BatchAnalysisRepository(s)),
    )
    monkeypatch.setattr(background, "HEARTBEAT_SECONDS", 0.1)

    await service.start(INCIDENT, RcaStartRequest(), EndUser(id="anonymous", source="anonymous"))
    try:
        await _wait_until(service, lambda p: p.stage == 3)

        # 구독 A: 첫 스냅샷 = 지금 실제 진행 (방법 칸 5 Why 중)
        watch_a = await service.watch_progress(INCIDENT)
        first_a = await anext(watch_a)
        cells = {c.category_6m: c.status for c in first_a.six_m}
        assert (cells["방법"], cells["자재"]) == ("5 Why 중", "대기")
        assert (first_a.five_why_done, first_a.run.status) == (0, "running")
        # 변화가 없으면 연결 유지 신호
        assert await anext(watch_a) is None
        await watch_a.aclose()  # 페이지 이탈

        # 이탈한 동안 분석이 진행된다
        gates["H2"].set()
        live = await _wait_until(service, lambda p: p.five_why_done == 1)
        await asyncio.sleep(0.05)
        assert live.run.elapsed_sec is not None
        assert (await _snapshot(service)).run.elapsed_sec >= live.run.elapsed_sec

        # 구독 B (재진입): 끊긴 사이의 진행이 반영된 실제 상태부터
        watch_b = await service.watch_progress(INCIDENT)
        first_b = await anext(watch_b)
        cells = {c.category_6m: c.status for c in first_b.six_m}
        assert (cells["방법"], cells["자재"]) == ("5 Why 끝", "5 Why 중")
        assert first_b.five_why_done == 1

        gates["H1"].set()
        snapshots = [p async for p in watch_b if p is not None]
    finally:
        for gate in gates.values():
            gate.set()
        await rca_runs.wait(INCIDENT)

    # B는 끝까지 받고 스스로 끝난다 (단계는 줄지 않는다)
    stages = [first_b.stage, *(p.stage for p in snapshots)]
    assert stages == sorted(stages)
    final = snapshots[-1]
    assert (final.run.status, final.stage, final.five_why_done) == ("done", 6, 2)
    assert final == await _snapshot(service)  # 끝난 뒤에는 경과 시간까지 같다
    # A가 끊긴 뒤에도 분석은 끝까지 돌아 결과가 저장됐다
    assert await _count(database, RcaHypothesis) == 3


def _paused_service(database: Database, gates: dict[str, asyncio.Event]) -> RcaService:
    registry = AgentRegistry()
    registry.register(
        "rca", Agent(description="paused", graph_like=_paused_rca_graph(gates), chat=False)
    )
    settings = get_settings().model_copy(update={"RCA_PROGRESS_POLL_SECONDS": 0.02})
    return RcaService(
        database,
        AgentService(registry, settings),
        settings,
        repository_factory=RcaRepository,
        context_service_factory=lambda s: InvestigationContextService(BatchAnalysisRepository(s)),
    )


async def test_rca_stage_label_follows_current_work(database: Database) -> None:
    """'지금 하는 일'은 가장 최근에 시작한 일이다.

    2·6단계 시작 이벤트는 5 Why 수·6M 칸을 바꾸지 않는다."""
    await _prepare(database)
    gates = {name: asyncio.Event() for name in ("hypothesize", "H2", "draft")}
    service = _paused_service(database, gates)
    await service.start(INCIDENT, RcaStartRequest(), EndUser(id="anonymous", source="anonymous"))
    try:
        writing = await _wait_until(service, lambda p: p.stage == 2)
        assert writing.stage_label == "분석 결과로 원인 가설을 세우고 있어요"
        assert [s.text for s in writing.steps] == [
            "과거 7배치와 비교: 3개 항목 중 1개가 평소와 달라요",
            "데이터가 부족해 모델 학습을 건너뛰었어요",
        ]

        gates["hypothesize"].set()
        checking = await _wait_until(service, lambda p: p.stage == 3)
        assert checking.stage_label == (
            "5 Why로 가설 검증 중 (0/2): 통계 분석과 문서 검색으로 확인하고 있어요"
        )
        assert (checking.five_why_done, checking.five_why_total) == (0, 2)
        cells = {c.category_6m: c.status for c in checking.six_m}
        assert (cells["방법"], cells["자재"]) == ("5 Why 중", "대기")

        gates["H2"].set()
        drafting = await _wait_until(
            service, lambda p: p.stage_label == "조사 보고서 초안을 쓰고 있어요"
        )
        assert (drafting.stage, drafting.five_why_done, drafting.five_why_total) == (6, 2, 2)
        cells = {c.category_6m: c for c in drafting.six_m}
        assert (cells["방법"].status, cells["방법"].cause_label) == ("결과", "R1")
        assert all(s.data.get("event") == "done" for s in drafting.steps)
        assert drafting.steps[-1].text == "유력한 원인 1개를 찾았어요: R1 셋업 장기화"

        gates["draft"].set()
        await rca_runs.wait(INCIDENT)
        final = await _snapshot(service)
        assert (final.run.status, final.stage, final.stage_label) == ("done", 6, "분석 완료")
        assert final.steps[-1].text == "조사 보고서 초안을 작성했어요"
    finally:
        for gate in gates.values():
            gate.set()
        await rca_runs.wait(INCIDENT)


async def test_rca_progress_reads_runs_without_start_events(database: Database) -> None:
    """시작 이벤트(phase)가 없는 이전 실행 기록도 오류 없이 단계의 기본 문구로 보인다."""
    await _prepare(database)
    old_steps = [
        {"stage": 1, "text": "자료 모으기, 비교 7배치", "at": "2026-12-01T00:00:00Z",
         "data": {"n_batches": 8}},
        {"stage": 2, "text": "가설 세우기, 2개 남김", "at": "2026-12-01T00:00:01Z",
         "data": {"five_why_total": 2, "cells": CELLS}},
        {"stage": 3, "text": "5 Why, 방법 셋업 장기화", "at": "2026-12-01T00:00:02Z",
         "data": {"event": "start", **CELLS[0]}},
        {"stage": 3, "text": "5 Why, 방법 셋업 장기화", "at": "2026-12-01T00:00:03Z",
         "data": {"event": "done", **CELLS[0]}},
        {"stage": 4, "text": "수율과의 관계 확인", "at": "2026-12-01T00:00:04Z", "data": {}},
    ]  # fmt: skip
    async with database.transaction() as session:
        await session.execute(
            insert(RcaAgentRun).values(
                run_id=uuid.uuid4(),
                incident_id=INCIDENT,
                run_no=1,
                status="running",
                started_at=text("LOCALTIMESTAMP"),
                steps=old_steps,
            )
        )
    progress = await _snapshot(_paused_service(database, {}))
    assert (progress.stage, progress.stage_label) == (
        4,
        "가설이 수율과 관계있는지 통계로 검정하고 있어요",
    )
    assert (progress.five_why_done, progress.five_why_total) == (1, 2)
    assert [s.text for s in progress.steps] == [
        "자료 모으기, 비교 7배치",
        "가설 세우기, 2개 남김",
        "5 Why, 방법 셋업 장기화",
        "수율과의 관계 확인",
    ]


async def test_rca_late_result_after_expiry_is_discarded(database: Database) -> None:
    """시작부터 타임아웃이 지난 실행은 진행 기록이 최근이어도 정리한다 (시작 시각 기준).
    정리된 뒤 끝난 결과는 저장하지 않는다."""
    await _prepare(database)
    gates = {"H2": asyncio.Event(), "H1": asyncio.Event()}
    registry = AgentRegistry()
    registry.register(
        "rca", Agent(description="paused", graph_like=_paused_rca_graph(gates), chat=False)
    )
    settings = get_settings()
    service = RcaService(
        database,
        AgentService(registry, settings),
        settings,
        repository_factory=RcaRepository,
        context_service_factory=lambda s: InvestigationContextService(BatchAnalysisRepository(s)),
    )
    await service.start(INCIDENT, RcaStartRequest(), EndUser(id="anonymous", source="anonymous"))
    try:
        await _wait_until(service, lambda p: p.stage == 3)
        async with database.transaction() as session:
            await session.execute(
                text("UPDATE rca_agent_run SET started_at = LOCALTIMESTAMP - interval '2 hours'")
            )
            assert await RcaRepository(session).expire_stale_runs(INCIDENT, 60) == 1
    finally:
        for gate in gates.values():
            gate.set()
        await rca_runs.wait(INCIDENT)

    assert await _count(database, RcaHypothesis) == 0
    async with database.transaction() as session:
        run = (await session.scalars(select(RcaAgentRun))).one()
        assert run.status == "failed"
        incident = await session.get(IncidentReport, INCIDENT)
        assert incident.status == "RCA 진행 중"


async def test_requested_model_is_ignored(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    seen: list[str] = []
    _use_graph(build_model_probe(seen))
    await _run(client, {"model": other_model()})
    assert seen == [get_settings().DEFAULT_MODEL]
