"""RCA API — 실제 PostgreSQL 18 (testcontainers) + 대본 RCA 그래프.

그래프는 LLM 없이 진행 단계(1~6)를 내보내고 실제 컨텍스트로 만든 `RcaResult`를 돌려준다.
서비스의 백그라운드 실행·진행 저장·결과 저장·다시 분석 규칙을 확인한다.
"""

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
from app.db import Database
from app.main import app
from app.models import (
    CapaPlan,
    IncidentReport,
    People,
    RcaAgentRun,
    RcaDataSource,
    RcaFiveWhy,
    RcaHypothesis,
    RcaReport,
    RcaReportFieldEdit,
    RcaRootCause,
)
from app.schemas.investigation import EvidenceRef
from app.schemas.rca_agent import (
    EvidenceRow,
    HypothesisOutcome,
    RcaResult,
    ReportDraft,
    RootCauseResult,
    WhyEvidence,
    WhyStep,
)
from app.services.rca_service import rca_runs
from tests.db.test_investigation_context import _seed

pytestmark = pytest.mark.anyio

INCIDENT = 1
URL = f"/api/v1/rca/{INCIDENT}"


def _result(ctx: Any, observed: str) -> RcaResult:
    variable = ctx.factor_names()[0]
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
        evidence_ref="MES 배치 기록",
        summary="R1 셋업 장기화",
    )


def _fake_rca_graph(observed: str = "B8 타정 수율 96.506%", *, fail: bool = False):
    async def run(state: RcaState) -> dict:
        ctx = as_context(state[CONTEXT_KEY], CONTEXT_KEY)
        emit_step(1, "자료 모으기, 비교 7배치")
        cells = [
            {
                "category_6m": c,
                "hypothesis_code": code,
                "title": t,
                "detail": None,
                "status": "대기",
            }
            for c, code, t in (("방법", "H2", "셋업 장기화"), ("자재", "H1", "주성분 로트"))
        ]
        emit_step(2, "가설 세우기, 2개 남김", five_why_total=2, cells=cells)
        for cell in cells:
            emit_step(3, "5 Why", event="start", **cell)
            if fail:
                raise RuntimeError("boom")
            emit_step(3, "5 Why", event="done", stop_reason=f"{cell['title']} 끝", **cell)
        emit_step(4, "수율과의 관계 확인")
        emit_step(5, "겹치는지 확인, 원인 후보 1개")
        emit_step(
            6,
            "원인 번호 매기기, R1",
            cells=[
                {"category_6m": "방법", "hypothesis_code": "H2", "status": "결과",
                 "cause_label": "R1", "review_status": "채택"},
                {"category_6m": "자재", "hypothesis_code": "H1", "status": "결과",
                 "cause_label": None, "review_status": "보류"},
            ],
        )  # fmt: skip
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
        await session.execute(insert(People), [{"person_id": 7, "person_name": "조사자"}])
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

    progress = (await client.get(f"{URL}/progress")).json()
    assert progress["run"]["status"] == "done"
    assert (progress["stage"], progress["stage_label"]) == (6, "원인 번호 매기기")
    assert (progress["five_why_done"], progress["five_why_total"]) == (2, 2)
    cells = {c["category_6m"]: c for c in progress["six_m"]}
    assert len(cells) == 6
    assert (cells["방법"]["status"], cells["방법"]["cause_label"]) == ("결과", "R1")
    assert cells["환경"]["status"] == "대기"
    # 5 Why 시작 이벤트는 화면 목록에서 뺀다
    assert all(s["data"].get("event") != "start" for s in progress["steps"])

    result = (await client.get(URL)).json()
    assert result["rca_no"] == "RCA-2021-0101-B8"
    assert result["focus"]["batch_no"] == "B8"
    labels = [c["label"] for c in result["cause_candidates"]]
    assert labels == ["R1", "?", "?"]
    assert result["cause_candidates"][0]["hypothesis_codes"] == ["H2"]
    [factor] = result["factors"]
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
    assert evidence["series"][0]["points"]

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


async def test_rca_rerun_keeps_edited_fields(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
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


async def test_rca_failure_is_recorded(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    _use_graph(_fake_rca_graph(fail=True))
    await _run(client)

    progress = (await client.get(f"{URL}/progress")).json()
    assert progress["run"]["status"] == "failed"
    assert progress["steps"][-1]["text"] == "분석 중 오류로 멈춤"
    assert (await client.get(URL)).status_code == 404
    async with database.transaction() as session:
        assert (await session.get(IncidentReport, INCIDENT)).status == "RCA 진행 중"


@pytest.mark.parametrize("status", ["발생보고서 작성 중", "CAPA 진행 중"])
async def test_rca_start_rejects_wrong_status(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry, status: str
) -> None:
    await _prepare(database, status=status)
    assert (await client.post(URL)).status_code == 409


async def test_rca_start_rejects_running_and_capa(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    async with database.transaction() as session:
        await session.execute(
            insert(RcaAgentRun),
            [{"run_id": uuid.uuid4(), "incident_id": INCIDENT, "run_no": 1, "status": "running"}],
        )
    assert (await client.post(URL)).status_code == 409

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
    assert (await client.post(URL)).status_code == 409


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
        assert old.steps[-1]["text"] == "분석이 시간 안에 끝나지 않아 멈춤"


async def test_rca_not_found(
    client: AsyncClient, database: Database, rca_registry: AgentRegistry
) -> None:
    await _prepare(database)
    assert (await client.post("/api/v1/rca/999")).status_code == 404
    assert (await client.get(f"{URL}/progress")).status_code == 404
    assert (await client.get(URL)).status_code == 404
    assert (await client.post(URL, json={"investigator_id": 0})).status_code == 422
