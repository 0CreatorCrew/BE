"""CAPA 서비스 — 실제 PostgreSQL 18 (testcontainers) + 실제 CAPA 그래프 + 대본 LLM.

시작(RCA가 넘겨온 상태 확인) → 초안 작성 → 승인·반려 → 평가 계획 → 확정까지,
이력·상태 전이·동시 처리 충돌·실패 재시도·확정 규칙을 실제 DB로 확인한다.
"""

import asyncio
from datetime import date, datetime
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app.agents import Agent, AgentRegistry
from app.agents.capa.graph import build_capa_graph
from app.core.config import get_settings
from app.core.exceptions import (
    CapaConflictError,
    CapaInputError,
    CapaNotFoundError,
    IncidentNotFoundError,
)
from app.db import Database
from app.models import (
    CapaAction,
    CapaActionRevision,
    CapaAgentRun,
    CapaPlan,
    IncidentReport,
    People,
    RcaReport,
    RcaRootCause,
)
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.repositories.capa_repository import CapaRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.capa import (
    ApproveRequest,
    CapaReviewResponse,
    CapaStartRequest,
    FinalizeActionRequest,
    FinalizeRequest,
    RejectRequest,
)
from app.schemas.capa_agent import ActionDraft, PlanDraft
from app.services.agent_service import AgentService
from app.services.capa_service import CapaRunManager, CapaService
from app.services.investigation_context_service import InvestigationContextService
from tests.agents.capa.fake_model import ScriptedCapaModel, TaskKey
from tests.db.test_investigation_context import _seed

pytestmark = pytest.mark.anyio

INCIDENT = 1
REVIEWER, ASSIGNEE = 8, 9
CAUSES = (1, 2)
TYPES = ("시정조치", "예방조치")
RCA_NO = "RCA-2021-0102-850"


# ── 대본 모델·서비스 조립 ─────────────────────────────────────────────────────


def _action(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
    return ActionDraft(
        cause_no=key[0],
        action_type=key[1],
        rationale="비교시험에서 밀폐 조건의 치핑이 적었다",
        risk_desc=f"R{key[0]} 위험",
        action_desc=f"R{key[0]} {key[1]} 조치 내용 v{_version(messages)}",
        scope="제품 13",
        containment_proposal="배치 일부 보류" if key[1] == "시정조치" else "",
    )


def _plan(key: TaskKey, messages: list[BaseMessage]) -> PlanDraft:
    return PlanDraft(
        cause_no=key[0],
        action_type=key[1],
        rationale="후속 배치로 확인",
        eval_metric=f"R{key[0]} {key[1]} 평가 지표",
        eval_scope="후속 배치 기록",
        eval_period="후속 배치",
        acceptance_criteria="제안: 치핑 폐기량이 줄었는지 확인",
    )


def _version(messages: list[BaseMessage]) -> int:
    """반려 사유가 입력에 들어 있으면 다시 쓰는 중(v2)."""
    return 2 if "[직전 반려안]" in "".join(str(m.content) for m in messages) else 1


def _no_search(key: TaskKey, messages: list[BaseMessage]) -> AIMessage:
    return AIMessage(content="조사 끝")


def make_service(
    db: Database,
    *,
    structured: dict | None = None,
    delay: float = 0.0,
) -> tuple[CapaService, CapaRunManager, ScriptedCapaModel]:
    scripted = ScriptedCapaModel(
        {ActionDraft: _action, PlanDraft: _plan} | (structured or {}), _no_search, delay=delay
    )

    registry = AgentRegistry()
    registry.register(
        "capa",
        Agent(
            description="test",
            graph_like=build_capa_graph(lambda _name: scripted),
            chat=False,
        ),
    )
    settings = get_settings()
    runs = CapaRunManager()
    service = CapaService(
        db,
        AgentService(registry, settings),
        settings,
        repository_factory=CapaRepository,
        rca_repository_factory=RcaRepository,
        context_service_factory=lambda s: InvestigationContextService(BatchAnalysisRepository(s)),
        runs=runs,
    )
    return service, runs, scripted


async def prepare(
    db: Database, *, status: str = "CAPA 진행 중", causes: tuple[int, ...] = CAUSES
) -> int:
    """시드 + 사람·RCA 보고서·채택 근본원인. 발생보고서는 RCA가 넘겨온 상태. rca_id를 돌려준다."""
    await _seed(db)
    async with db.transaction() as session:
        session.add_all(
            People(person_id=i, person_name=f"사람{i}") for i in (7, REVIEWER, ASSIGNEE)
        )
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status=status)
        )
        report = RcaReport(
            rca_no=RCA_NO,
            started_at=datetime(2021, 1, 2, 9, 0),
            incident_id=INCIDENT,
            investigator_id=7,
            observed_problem="타정 수율이 하한 미만",
            limitations="환경 기록 없음",
        )
        session.add(report)
        await session.flush()
        session.add_all(
            RcaRootCause(
                cause_no=n,
                rca_id=report.rca_id,
                category_6m="방법",
                cause_desc=f"원인 {n}: 용기를 개방한 채 대기해 흡습했다",
                adoption_evidence="개방 조건의 치핑 5.0%, 밀폐 조건 0.6%",
            )
            for n in causes
        )
        return report.rca_id


async def start_and_wait(service: CapaService, runs: CapaRunManager, rca_id: int) -> None:
    await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    await runs.wait(rca_id)


async def decide(service, runs, rca_id, cause_no, action_type, stage, *, approve=True, **kw):
    revision = kw.pop("revision", 1)
    if approve:
        await service.approve(
            INCIDENT, action_type, cause_no, stage, ApproveRequest(expected_revision=revision),
            REVIEWER,
        )  # fmt: skip
    else:
        await service.reject(
            INCIDENT, action_type, cause_no, stage,
            RejectRequest(
                expected_revision=revision, reason=kw.pop("reason", "범위를 명시해 주세요")
            ),
            REVIEWER,
        )  # fmt: skip
    await runs.wait(rca_id)


async def approve_everything(service, runs, rca_id, causes=CAUSES) -> None:
    for stage in ("초안", "평가 계획"):
        for cause_no in causes:
            for action_type in TYPES:
                await decide(service, runs, rca_id, cause_no, action_type, stage)


def action_of(review: CapaReviewResponse, cause_no: int, action_type: str):
    return next(a for a in review.actions if (a.cause_no, a.action_type) == (cause_no, action_type))


def finalize_request(**override) -> FinalizeRequest:
    return FinalizeRequest(
        actions=[
            FinalizeActionRequest(
                action_type=t,
                cause_no=n,
                department="품질보증팀",
                due_date=date(2026, 12, 31),
                assignee_id=ASSIGNEE,
                acceptance_criteria=f"R{n} {t} 합격기준(사람이 확정)",
            )
            for n in CAUSES
            for t in TYPES
        ],
        **override,
    )


async def count(db: Database, model) -> int:
    async with db.transaction() as session:
        return len(list(await session.scalars(select(model))))


# ── 시작 ─────────────────────────────────────────────────────────────────────


async def test_start_writes_a_draft_for_every_cause_and_action_type(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)

    accepted = await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    assert accepted.rca_id == rca_id and accepted.run.run_no == 1
    assert accepted.run.status == "running"
    await runs.wait(rca_id)

    review = await service.get_review(INCIDENT)
    assert review.run.status == "done" and review.capa_no is None
    assert [(a.cause_label, a.code) for a in review.actions] == [
        ("R1", "CA"), ("R1", "PA"), ("R2", "CA"), ("R2", "PA"),
    ]  # fmt: skip
    for a in review.actions:
        assert (a.draft.revision, a.draft.status) == (1, "검토 대기")
        assert a.draft.fields.action_desc and a.draft.fields.scope
        assert a.plan.revision is None and not a.confirmed
    ca = action_of(review, 1, "시정조치")
    assert ca.draft.fields.containment_proposal == "배치 일부 보류"
    assert action_of(review, 1, "예방조치").draft.fields.containment_proposal is None
    assert ca.draft.history[0].run_id == accepted.run.run_id

    # 진행 기록: 안마다 시작·끝, 내용은 담기지 않는다
    async with database.transaction() as session:
        run = await session.get(CapaAgentRun, accepted.run.run_id)
        events = [s["data"]["event"] for s in run.steps]
        # 실시간 start·done 4쌍 + 결과 저장 때 다시 남기는 done 4개
        assert events.count("start") == 4 and events.count("done") == 8
        assert {s["data"]["event"] for s in run.steps} == {"start", "done"}
        assert "조치 내용" not in str(run.steps)
        incident = await session.get(IncidentReport, INCIDENT)
        assert incident.status == "CAPA 진행 중"  # 상태는 CAPA가 바꾸지 않는다


@pytest.mark.parametrize(
    "status",
    ["RCA 진행 중", "RCA 보고서 작성 중", "RCA 보고서 검토 중", "완료보고서 작성 중", "완료"],
)
async def test_start_only_when_rca_has_handed_over(database: Database, status: str) -> None:
    await prepare(database, status=status)
    service, _, _ = make_service(database)
    with pytest.raises(CapaConflictError, match="CAPA works only"):
        await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    assert await count(database, CapaAgentRun) == 0


async def test_start_is_allowed_while_the_capa_report_is_being_written(database: Database) -> None:
    rca_id = await prepare(database, status="CAPA 보고서 작성 중")
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    assert await count(database, CapaActionRevision) == 4


async def test_start_input_errors(database: Database) -> None:
    service, _, _ = make_service(database)
    with pytest.raises(IncidentNotFoundError):
        await service.start(999, CapaStartRequest(), REVIEWER)

    await prepare(database, causes=())
    with pytest.raises(CapaInputError, match="no adopted root cause"):
        await service.start(INCIDENT, CapaStartRequest(), REVIEWER)


async def test_start_without_an_rca_report_is_not_found(database: Database) -> None:
    await _seed(database)
    async with database.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status="CAPA 진행 중")
        )
    service, _, _ = make_service(database)
    with pytest.raises(CapaNotFoundError, match="RCA report"):
        await service.start(INCIDENT, CapaStartRequest(), REVIEWER)


async def test_running_run_blocks_start_until_it_goes_stale(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    async with database.transaction() as session:
        await CapaRepository(session).insert_run(rca_id, uuid4())

    with pytest.raises(CapaConflictError, match="already running"):
        await service.start(INCIDENT, CapaStartRequest(), REVIEWER)

    # 워커가 죽어 running으로 남은 실행은 시간이 지나면 실패로 정리되고 새로 시작된다
    async with database.transaction() as session:
        await session.execute(
            text("UPDATE capa_agent_run SET started_at = LOCALTIMESTAMP - interval '2 hours'")
        )
    accepted = await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    await runs.wait(rca_id)
    assert accepted.run.run_no == 2
    async with database.transaction() as session:
        first = (await session.scalars(select(CapaAgentRun).where(CapaAgentRun.run_no == 1))).one()
        assert first.status == "failed" and "멈춤" in first.steps[-1]["text"]


async def test_start_with_nothing_left_to_write_is_a_conflict(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    with pytest.raises(CapaConflictError, match="nothing to write"):
        await service.start(INCIDENT, CapaStartRequest(), REVIEWER)


# ── 승인 ─────────────────────────────────────────────────────────────────────


async def test_approving_a_draft_writes_the_evaluation_plan_from_the_approved_action(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)

    review = await service.approve(
        INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), REVIEWER
    )
    assert (review.draft.status, review.draft.revision) == ("승인", 1)
    approval = review.draft.history[-1]
    assert (approval.status, approval.reviewer_id, approval.run_id) == ("승인", REVIEWER, None)
    assert approval.fields.action_desc is None  # 내용은 검토 대기 행에만 있다

    await runs.wait(rca_id)
    review = await service.get_review(INCIDENT)
    ca = action_of(review, 1, "시정조치")
    assert (ca.plan.revision, ca.plan.status) == (1, "검토 대기")
    assert ca.plan.fields.eval_metric == "R1 시정조치 평가 지표"
    # 평가 계획은 승인된 조치 내용을 입력으로 받았다
    plan_call = next(
        m
        for k, m in [(c[0], c[1]) for c in scripted.structured_calls]
        if k == (1, "시정조치", "평가 계획")
    )
    assert "R1 시정조치 조치 내용" in "".join(str(m.content) for m in plan_call)
    # 승인하지 않은 안은 평가 계획이 없다
    assert action_of(review, 1, "예방조치").plan.revision is None
    assert (await service.get_review(INCIDENT)).run.run_no == 2  # 후속 작성도 실행 기록이 남는다


async def test_stale_or_repeated_decisions_are_conflicts(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)

    with pytest.raises(CapaConflictError, match="v1, not v2"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=2), REVIEWER
        )
    # 초안이 승인되기 전에는 평가 계획을 처리할 수 없다
    with pytest.raises(CapaConflictError, match="not waiting"):
        await service.approve(
            INCIDENT, "시정조치", 1, "평가 계획", ApproveRequest(expected_revision=1), REVIEWER
        )
    await service.approve(
        INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), REVIEWER
    )
    with pytest.raises(CapaConflictError, match="not waiting"):  # 두 번째 화면의 같은 요청
        await service.reject(
            INCIDENT, "시정조치", 1, "초안",
            RejectRequest(expected_revision=1, reason="늦은 반려"), REVIEWER,
        )  # fmt: skip
    await runs.wait(rca_id)
    with pytest.raises(CapaNotFoundError, match="cause 9"):
        await service.approve(
            INCIDENT, "시정조치", 9, "초안", ApproveRequest(expected_revision=1), REVIEWER
        )
    async with database.transaction() as session:
        rows = list(await session.scalars(
            select(CapaActionRevision).where(
                CapaActionRevision.cause_no == 1,
                CapaActionRevision.action_type == "시정조치",
                CapaActionRevision.stage == "초안",
            ).order_by(CapaActionRevision.seq)
        ))  # fmt: skip
    assert [(r.seq, r.revision, r.status) for r in rows] == [(1, 1, "검토 대기"), (2, 1, "승인")]


async def test_decisions_need_the_capa_stage(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    async with database.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status="RCA 보고서 검토 중")
        )
    with pytest.raises(CapaConflictError, match="CAPA works only"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), REVIEWER
        )
    # 조회는 상태와 무관하다
    assert len((await service.get_review(INCIDENT)).actions) == 4


# ── 반려 ─────────────────────────────────────────────────────────────────────


async def test_rejecting_rewrites_with_the_reason_as_a_new_version(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)

    review = await service.reject(
        INCIDENT, "예방조치", 2, "초안",
        RejectRequest(expected_revision=1, reason="적용 범위를 명시해 주세요"), REVIEWER,
    )  # fmt: skip
    assert review.draft.status == "반려"
    await runs.wait(rca_id)

    pa = action_of(await service.get_review(INCIDENT), 2, "예방조치")
    assert [(e.revision, e.status) for e in pa.draft.history] == [
        (1, "검토 대기"), (1, "반려"), (2, "검토 대기"),
    ]  # fmt: skip
    rejection = pa.draft.history[1]
    assert (rejection.reason, rejection.reviewer_id) == ("적용 범위를 명시해 주세요", REVIEWER)
    assert (pa.draft.revision, pa.draft.status) == (2, "검토 대기")
    assert pa.draft.history[0].fields.action_desc != pa.draft.history[2].fields.action_desc
    assert pa.plan.revision is None  # 반려된 안은 평가 계획으로 넘어가지 않는다

    # 다시 쓸 때 반려 사유와 이전 안이 입력에 들어갔다
    rewrite = [c for c in scripted.structured_calls if c[0] == (2, "예방조치", "초안")][-1][1]
    text_ = "".join(str(m.content) for m in rewrite)
    assert "적용 범위를 명시해 주세요" in text_ and "[직전 반려안]" in text_
    # 다른 안은 그대로다
    assert action_of(await service.get_review(INCIDENT), 2, "시정조치").draft.revision == 1


async def test_a_rewritten_version_can_be_approved_only_at_its_own_revision(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await decide(service, runs, rca_id, 1, "시정조치", "초안", approve=False)
    with pytest.raises(CapaConflictError, match="v2, not v1"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), REVIEWER
        )
    await service.approve(
        INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=2), REVIEWER
    )
    await runs.wait(rca_id)
    plan = action_of(await service.get_review(INCIDENT), 1, "시정조치").plan
    assert plan.status == "검토 대기"


# ── 실패와 재시도 ────────────────────────────────────────────────────────────


async def test_failed_action_is_written_again_by_starting_again(database: Database) -> None:
    rca_id = await prepare(database)
    failures = {"left": 1}

    def flaky(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        if key == (2, "예방조치", "초안") and failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("secret internal detail")
        return _action(key, messages)

    service, runs, scripted = make_service(database, structured={ActionDraft: flaky})
    await start_and_wait(service, runs, rca_id)

    review = await service.get_review(INCIDENT)
    assert review.run.status == "done"  # 일부만 실패해도 나머지는 남는다
    assert action_of(review, 2, "예방조치").draft.revision is None
    assert sum(a.draft.revision == 1 for a in review.actions) == 3
    async with database.transaction() as session:
        run = await session.get(CapaAgentRun, review.run.run_id)
        failed = [s for s in run.steps if s["data"].get("event") == "failed"]
        assert [(s["data"]["cause_no"], s["data"]["action_type"]) for s in failed] == [
            (2, "예방조치")
        ]
        assert "작성 중 오류" in failed[0]["text"] and "secret" not in str(run.steps)

    before = len(scripted.structured_calls)
    await start_and_wait(service, runs, rca_id)  # 못 쓴 것만 다시
    assert len(scripted.structured_calls) - before == 1
    review = await service.get_review(INCIDENT)
    assert all(a.draft.status == "검토 대기" for a in review.actions)
    assert review.run.run_no == 2


async def test_run_where_every_action_fails_is_marked_failed(database: Database) -> None:
    rca_id = await prepare(database)

    def boom(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        raise RuntimeError("boom")

    service, runs, _ = make_service(database, structured={ActionDraft: boom})
    await start_and_wait(service, runs, rca_id)
    review = await service.get_review(INCIDENT)
    assert review.run.status == "failed"
    assert await count(database, CapaActionRevision) == 0
    await start_and_wait_again(service, runs, rca_id)


async def start_and_wait_again(service, runs, rca_id) -> None:
    """모두 실패한 뒤에도 다시 시작할 수 있다 (running이 아니므로)."""
    accepted = await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    assert accepted.run.run_no == 2
    await runs.wait(rca_id)


async def test_shutdown_marks_running_work_as_cancelled(database: Database) -> None:
    await prepare(database)
    service, runs, _ = make_service(database, delay=30.0)
    accepted = await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    await asyncio.sleep(0.2)
    await runs.cancel_all()
    async with database.transaction() as session:
        run = await session.get(CapaAgentRun, accepted.run.run_id)
        assert run.status == "cancelled" and run.steps[-1]["text"] == "작성이 취소됨"
    assert await count(database, CapaActionRevision) == 0


# ── 확정 ─────────────────────────────────────────────────────────────────────


async def test_finalize_creates_the_plan_and_actions_from_approved_versions(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await decide(service, runs, rca_id, 1, "시정조치", "초안", approve=False)  # v2가 승인된다
    await decide(service, runs, rca_id, 1, "시정조치", "초안", revision=2)
    for cause_no in CAUSES:
        for action_type in TYPES:
            if (cause_no, action_type) != (1, "시정조치"):
                await decide(service, runs, rca_id, cause_no, action_type, "초안")
    for cause_no in CAUSES:
        for action_type in TYPES:
            await decide(service, runs, rca_id, cause_no, action_type, "평가 계획")

    response = await service.finalize(INCIDENT, finalize_request(plan_version="v1.1"), REVIEWER)
    assert (response.capa_no, response.plan_version, response.action_count) == (
        "CAPA-2021-0102-850", "v1.1", 4,
    )  # fmt: skip
    assert response.owner_id == REVIEWER and response.written_date == date.today()

    async with database.transaction() as session:
        plan = (await session.scalars(select(CapaPlan))).one()
        assert plan.rca_id == rca_id and plan.approver_id is None and plan.approved_date is None
        actions = {
            (a.cause_no, a.action_type): a for a in await session.scalars(select(CapaAction))
        }
    assert len(actions) == 4
    ca = actions[(1, "시정조치")]
    # 조치 내용은 승인된 v2, 평가 계획은 승인된 v1, 합격기준·담당은 확정 요청의 값
    assert ca.action_desc.endswith("v2") and ca.risk_desc == "R1 위험" and ca.scope == "제품 13"
    assert ca.eval_metric == "R1 시정조치 평가 지표" and ca.eval_period == "후속 배치"
    assert ca.acceptance_criteria == "R1 시정조치 합격기준(사람이 확정)"
    assert (ca.department, ca.due_date, ca.assignee_id) == (
        "품질보증팀",
        date(2026, 12, 31),
        ASSIGNEE,
    )
    assert ca.status == "미착수" and ca.effectiveness is None
    assert actions[(2, "예방조치")].action_desc.endswith("v1")

    review = await service.get_review(INCIDENT)
    assert review.capa_no == "CAPA-2021-0102-850" and all(a.confirmed for a in review.actions)
    # 이력은 그대로 남는다 (반려 사유 포함)
    assert [e.status for e in action_of(review, 1, "시정조치").draft.history] == [
        "검토 대기", "반려", "검토 대기", "승인",
    ]  # fmt: skip

    # 확정된 뒤에는 더 시작·결정·확정할 수 없고 RCA도 잠긴다 (has_capa_plan)
    with pytest.raises(CapaConflictError, match="already finalized"):
        await service.finalize(INCIDENT, finalize_request(), REVIEWER)
    with pytest.raises(CapaConflictError, match="already finalized"):
        await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    with pytest.raises(CapaConflictError, match="already finalized"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=2), REVIEWER
        )
    async with database.transaction() as session:
        assert await RcaRepository(session).has_capa_plan(rca_id)


async def test_finalize_needs_every_action_approved_in_both_stages(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)

    with pytest.raises(CapaConflictError, match="not approved yet"):
        await service.finalize(INCIDENT, finalize_request(), REVIEWER)

    for cause_no in CAUSES:  # 초안만 승인하고 평가 계획은 검토 대기
        for action_type in TYPES:
            await decide(service, runs, rca_id, cause_no, action_type, "초안")
    with pytest.raises(CapaConflictError, match="not approved yet") as caught:
        await service.finalize(INCIDENT, finalize_request(), REVIEWER)
    assert "평가 계획" in str(caught.value)
    assert await count(database, CapaPlan) == 0 and await count(database, CapaAction) == 0


async def test_finalize_input_errors_leave_nothing_behind(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await approve_everything(service, runs, rca_id)

    partial = finalize_request()
    partial.actions.pop()
    with pytest.raises(CapaInputError, match="every adopted cause"):
        await service.finalize(INCIDENT, partial, REVIEWER)

    unknown = finalize_request()
    unknown.actions[0].assignee_id = 999
    with pytest.raises(CapaInputError, match="assignee not found: \\[999\\]"):
        await service.finalize(INCIDENT, unknown, REVIEWER)

    extra = finalize_request()
    extra.actions[0].cause_no = 7
    with pytest.raises(CapaInputError, match="unexpected"):
        await service.finalize(INCIDENT, extra, REVIEWER)
    assert await count(database, CapaPlan) == 0 and await count(database, CapaAction) == 0

    await service.finalize(INCIDENT, finalize_request(), REVIEWER)  # 고친 요청은 통과
    assert await count(database, CapaAction) == 4


# ── 저장소·스키마 제약 ───────────────────────────────────────────────────────


async def test_repository_numbers_events_and_the_schema_rejects_bad_rows(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    key = {"rca_id": rca_id, "cause_no": 1, "action_type": "시정조치", "stage": "초안"}
    async with database.transaction() as session:
        repo = CapaRepository(session)
        first = await repo.insert_revision(**key, status="검토 대기", revision=1)
        second = await repo.insert_revision(**key, status="승인", revision=1, reviewer_id=REVIEWER)
        other = await repo.insert_revision(
            **{**key, "stage": "평가 계획"}, status="검토 대기", revision=1
        )
        assert (first.seq, second.seq, other.seq) == (1, 2, 1)  # 조치·단계마다 따로 센다
        assert first.evidence == []

    for bad in (
        {"status": "반려", "revision": 2},  # 반려는 사유 필수
        {"status": "반려", "revision": 2, "reason": "  "},
        {"status": "보류", "revision": 2},
        {"status": "검토 대기", "revision": 0},
        {"status": "검토 대기", "revision": 2, "action_type": "CA"},
        {"status": "검토 대기", "revision": 2, "cause_no": 99},  # 채택 근본원인이 아님
        {"status": "승인", "revision": 2, "reviewer_id": 12345},  # 없는 사람
    ):
        with pytest.raises(IntegrityError):
            async with database.transaction() as session:
                await CapaRepository(session).insert_revision(**{**key, **bad})

    async with database.transaction() as session:  # 같은 순번을 두 요청이 저장하면 한쪽만 된다
        session.add(CapaActionRevision(**key, seq=1, revision=3, status="검토 대기", evidence=[]))
        with pytest.raises(IntegrityError):
            await session.flush()


# ── 실행 기록과 저장 보호 ─────────────────────────────────────────────────────


async def test_progress_record_failure_does_not_discard_written_actions(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    rca_id = await prepare(database)

    async def broken(self, run_id, step) -> None:
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(CapaRepository, "append_step", broken)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    saved = await count(database, CapaActionRevision)
    assert saved > 0
    async with database.transaction() as session:
        run = (await session.scalars(select(CapaAgentRun))).one()
        assert run.status == "done"
        # 실시간 단계가 유실돼도 결과가 저장된 안마다 닫는 단계가 남는다
        done = [s for s in run.steps if s["data"].get("event") == "done"]
        assert len(done) == saved


async def test_result_is_discarded_when_the_incident_left_the_capa_stage(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database, delay=0.3)
    await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    await asyncio.sleep(0.1)
    async with database.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status="RCA 보고서 검토 중")
        )
    await runs.wait(rca_id)
    assert await count(database, CapaActionRevision) == 0
    async with database.transaction() as session:
        run = (await session.scalars(select(CapaAgentRun))).one()
        assert run.status == "cancelled"


async def test_run_closed_as_stale_is_not_reopened_by_a_late_result(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database, delay=0.3)
    await service.start(INCIDENT, CapaStartRequest(), REVIEWER)
    await asyncio.sleep(0.1)
    async with database.transaction() as session:
        await session.execute(
            text("UPDATE capa_agent_run SET started_at = LOCALTIMESTAMP - interval '2 hours'")
        )
        assert await CapaRepository(session).expire_stale_runs(rca_id, 60) == 1
    await runs.wait(rca_id)
    assert await count(database, CapaActionRevision) == 0
    async with database.transaction() as session:
        run = (await session.scalars(select(CapaAgentRun))).one()
        assert run.status == "failed"


async def test_step_times_use_the_database_clock(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    async with database.transaction() as session:
        run = (await session.scalars(select(CapaAgentRun))).one()
        assert run.steps
        for step in run.steps:
            at = datetime.fromisoformat(step["at"])
            assert at.tzinfo is None  # started_at·finished_at과 같은 기준
            assert run.started_at <= at <= run.finished_at
