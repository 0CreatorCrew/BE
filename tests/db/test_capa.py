"""CAPA 서비스 — 실제 PostgreSQL 18 (testcontainers) + 실제 CAPA 그래프 + 대본 LLM.

시작(RCA가 넘겨온 상태 확인) → 초안 작성 → 승인·반려 → 평가 계획 → 확정까지,
이력·상태 전이·동시 처리 충돌·실패 재시도·확정 규칙을 실제 DB로 확인한다.
"""

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from sqlalchemy import URL, func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.agents.capa.state import CONTEXT_KEY
from app.agents.memory import conninfo, open_postgres_memory
from app.core.config import get_settings
from app.core.exceptions import (
    CapaConflictError,
    CapaInputError,
    CapaNotFoundError,
    IncidentNotFoundError,
    PermissionDeniedError,
)
from app.db import Database
from app.models import (
    BatchRecord,
    BrStep,
    CapaAction,
    CapaActionRevision,
    CapaAgentRun,
    CapaEffectivenessReview,
    CapaEvalBatch,
    CapaPlan,
    IncidentReport,
    ManufacturingOrder,
    MoStep,
    Notification,
    People,
    RcaReport,
    RcaRootCause,
)
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.repositories.capa_agent_repository import CapaAgentRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.auth import UserProfile
from app.schemas.capa_agent import ActionDraft, EvalDraft, PlanDraft
from app.schemas.capa_review import (
    ApproveRequest,
    CapaReviewResponse,
    CapaStartRequest,
    FinalizeActionRequest,
    FinalizeRequest,
    RejectRequest,
)
from app.schemas.incident import ReportApproveRequest
from app.services import capa_agent_service
from app.services.agent_service import AgentService
from app.services.background import RunManager
from app.services.capa_agent_service import CapaAgentService
from app.services.capa_service import CapaService
from app.services.investigation_context_service import InvestigationContextService
from tests.agents.capa.fake_model import ScriptedCapaModel, TaskKey, capa_registry
from tests.db.test_investigation_context import N_BATCHES, TABLETING, _seed

pytestmark = pytest.mark.anyio

INCIDENT = 1
REVIEWER, ASSIGNEE = 8, 9
QA = UserProfile(person_id=REVIEWER, login_id="reviewer", person_name="사람8", role="품질 담당자")
"""이 배치의 품질 담당자 (incident_report.qa_id). CAPA Agent의 시작·결정·확정은 이 사람만 한다."""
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


def _evaluate(key: TaskKey, messages: list[BaseMessage]) -> EvalDraft:
    return EvalDraft(
        cause_no=key[0],
        action_type=key[1],
        rationale="조치 후 배치 수율로 확인",
        eval_result=f"R{key[0]} {key[1]} 조치 후 배치 결과",
        judgment_basis=f"R{key[0]} {key[1]} 판정 근거",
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
    checkpointer=None,
    **settings_update,
) -> tuple[CapaAgentService, RunManager, ScriptedCapaModel]:
    scripted = ScriptedCapaModel(
        {ActionDraft: _action, PlanDraft: _plan, EvalDraft: _evaluate} | (structured or {}),
        _no_search,
        delay=delay,
    )

    registry = capa_registry(scripted, checkpointer)
    settings = get_settings().model_copy(update=settings_update)
    runs = RunManager("capa")
    service = CapaAgentService(
        db,
        AgentService(registry, settings),
        settings,
        repository_factory=CapaAgentRepository,
        rca_repository_factory=RcaRepository,
        context_service_factory=lambda s: InvestigationContextService(BatchAnalysisRepository(s)),
        runs=runs,
    )
    return service, runs, scripted


# 실행을 오래 멈춘 것처럼 만든다: 시작·진행 기록 시각을 모두 과거로.
LONG_IDLE = (
    "started_at = LOCALTIMESTAMP - interval '2 hours', "
    "steps = (SELECT coalesce(jsonb_agg(jsonb_set(e, '{at}', '\"2000-01-01T00:00:00\"')), "
    "'[]'::jsonb) FROM jsonb_array_elements(steps) AS e)"
)


async def prepare(
    db: Database, *, status: str = "CAPA 보고서 작성 중", causes: tuple[int, ...] = CAUSES
) -> int:
    """시드 + 사람·RCA 보고서·채택 근본원인. 발생보고서는 RCA 보고서가 승인된 상태이고 품질
    담당자는 REVIEWER. rca_id를 돌려준다."""
    await _seed(db)
    async with db.transaction() as session:
        session.add_all(
            People(person_id=i, person_name=f"사람{i}") for i in (7, REVIEWER, ASSIGNEE)
        )
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status=status, qa_id=REVIEWER, engineer_id=ASSIGNEE, department="생산1팀")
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


async def add_later_batches(db: Database, yields: list[float]) -> list[str]:
    """일탈 배치(B8) 뒤에 같은 제품·공정으로 만든 배치 = 조치 후 배치. 배치 번호를 돌려준다."""
    after = datetime(2021, 1, 1, 8, 0) + timedelta(days=N_BATCHES + 1)
    orders = [N_BATCHES + 1 + i for i in range(len(yields))]
    async with db.transaction() as session:
        session.add_all(
            ManufacturingOrder(
                order_id=oid, ps_id=1, batch_no=f"B{oid}", batch_size=1920000,
                batch_size_unit="정", campaign_id=1,
            )
            for oid in orders
        )  # fmt: skip
        await session.flush()
        session.add_all(
            MoStep(step_no=TABLETING, order_id=oid, yield_lower_limit=97.684, process_id=TABLETING)
            for oid in orders
        )
        session.add_all(BatchRecord(record_id=oid, order_id=oid) for oid in orders)
        await session.flush()
        session.add_all(
            BrStep(
                step_no=TABLETING, order_id=oid, yield_pct=y,
                work_start=after + timedelta(days=i, hours=4),
                work_end=after + timedelta(days=i, hours=20),
            )
            for i, (oid, y) in enumerate(zip(orders, yields, strict=True))
        )  # fmt: skip
    return [f"B{oid}" for oid in orders]


@contextmanager
def conflict(code: str):
    """409. 화면은 문구가 아니라 `code`로 원인을 구별한다."""
    with pytest.raises(CapaConflictError) as caught:
        yield caught
    assert caught.value.code == code, caught.value.code


async def set_status(db: Database, status: str) -> None:
    async with db.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status=status)
        )


async def start_and_wait(service: CapaAgentService, runs: RunManager, rca_id: int) -> None:
    await service.start(INCIDENT, CapaStartRequest(), QA)
    await runs.wait(rca_id)


async def decide(service, runs, rca_id, cause_no, action_type, stage, *, approve=True, **kw):
    revision = kw.pop("revision", 1)
    if approve:
        await service.approve(
            INCIDENT, action_type, cause_no, stage, ApproveRequest(expected_revision=revision),
            QA,
        )  # fmt: skip
    else:
        await service.reject(
            INCIDENT, action_type, cause_no, stage,
            RejectRequest(
                expected_revision=revision, reason=kw.pop("reason", "범위를 명시해 주세요")
            ),
            QA,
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

    accepted = await service.start(INCIDENT, CapaStartRequest(), QA)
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
        assert incident.status == "CAPA 보고서 작성 중"  # 상태는 CAPA Agent가 바꾸지 않는다


@pytest.mark.parametrize(
    "status",
    ["RCA 진행 중", "RCA 보고서 작성 중", "RCA 보고서 검토 중", "완료보고서 작성 중", "완료"],
)
async def test_start_only_when_rca_has_handed_over(database: Database, status: str) -> None:
    await prepare(database, status=status)
    service, _, _ = make_service(database)
    with conflict("capa_invalid_status"):
        await service.start(INCIDENT, CapaStartRequest(), QA)
    assert await count(database, CapaAgentRun) == 0


@pytest.mark.parametrize(
    "profile",
    [
        QA.model_copy(update={"person_id": ASSIGNEE}),  # 다른 품질 담당자
        QA.model_copy(update={"role": "공정 엔지니어"}),  # 같은 사람이라도 역할이 다름
    ],
)
async def test_only_the_assigned_qa_can_start(database: Database, profile: UserProfile) -> None:
    await prepare(database)
    service, _, _ = make_service(database)
    with pytest.raises(PermissionDeniedError):
        await service.start(INCIDENT, CapaStartRequest(), profile)
    assert await count(database, CapaAgentRun) == 0


async def test_start_input_errors(database: Database) -> None:
    service, _, _ = make_service(database)
    with pytest.raises(IncidentNotFoundError):
        await service.start(999, CapaStartRequest(), QA)

    await prepare(database, causes=())
    with pytest.raises(CapaInputError, match="채택된 근본원인이 없습니다"):
        await service.start(INCIDENT, CapaStartRequest(), QA)


async def test_start_without_an_rca_report_is_not_found(database: Database) -> None:
    await _seed(database)
    await set_status(database, "CAPA 보고서 작성 중")
    service, _, _ = make_service(database)
    with pytest.raises(CapaNotFoundError, match="RCA 보고서"):
        await service.start(INCIDENT, CapaStartRequest(), QA)


async def test_running_run_blocks_start_until_it_goes_stale(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    async with database.transaction() as session:
        await CapaAgentRepository(session).insert_run(rca_id, uuid4())

    with conflict("capa_running"):
        await service.start(INCIDENT, CapaStartRequest(), QA)

    # 워커가 죽어 running으로 남은 실행은 시간이 지나면 실패로 정리되고 새로 시작된다
    async with database.transaction() as session:
        await session.execute(
            text("UPDATE capa_agent_run SET started_at = LOCALTIMESTAMP - interval '2 hours'")
        )
    accepted = await service.start(INCIDENT, CapaStartRequest(), QA)
    await runs.wait(rca_id)
    assert accepted.run.run_no == 2
    async with database.transaction() as session:
        first = (await session.scalars(select(CapaAgentRun).where(CapaAgentRun.run_no == 1))).one()
        assert first.status == "failed" and "멈춤" in first.steps[-1]["text"]


async def test_start_with_nothing_left_to_write_is_a_conflict(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    with conflict("capa_nothing_to_write"):
        await service.start(INCIDENT, CapaStartRequest(), QA)


# ── 승인 ─────────────────────────────────────────────────────────────────────


async def test_approving_a_draft_writes_the_evaluation_plan_from_the_approved_action(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)

    review = await service.approve(
        INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), QA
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

    with conflict("capa_stale_revision"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=2), QA
        )
    # 초안이 승인되기 전에는 평가 계획을 처리할 수 없다
    with conflict("capa_not_waiting"):
        await service.approve(
            INCIDENT, "시정조치", 1, "평가 계획", ApproveRequest(expected_revision=1), QA
        )
    await service.approve(INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), QA)
    with conflict("capa_not_waiting"):  # 두 번째 화면의 같은 요청
        await service.reject(
            INCIDENT, "시정조치", 1, "초안",
            RejectRequest(expected_revision=1, reason="늦은 반려"), QA,
        )  # fmt: skip
    await runs.wait(rca_id)
    with pytest.raises(CapaNotFoundError, match="R9"):
        await service.approve(
            INCIDENT, "시정조치", 9, "초안", ApproveRequest(expected_revision=1), QA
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
    await set_status(database, "RCA 보고서 검토 중")
    with conflict("capa_invalid_status"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), QA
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
        RejectRequest(expected_revision=1, reason="적용 범위를 명시해 주세요"), QA,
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
    with conflict("capa_stale_revision"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), QA
        )
    await service.approve(INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=2), QA)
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
    accepted = await service.start(INCIDENT, CapaStartRequest(), QA)
    assert accepted.run.run_no == 2
    await runs.wait(rca_id)


async def test_shutdown_marks_running_work_as_cancelled(database: Database) -> None:
    await prepare(database)
    service, runs, _ = make_service(database, delay=30.0)
    accepted = await service.start(INCIDENT, CapaStartRequest(), QA)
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

    response = await service.finalize(INCIDENT, finalize_request(plan_version="v1.1"), QA)
    assert (response.capa_no, response.plan_version, response.action_count) == (
        "CAPA-2021-0102-850", "v1.1", 4,
    )  # fmt: skip
    assert response.owner_id == REVIEWER

    async with database.transaction() as session:
        assert response.written_date == await session.scalar(select(func.current_date()))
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

    # 확정 뒤 CAPA 보고서 승인 전: 다시 확정할 수 없고, 흐름은 조치 대기라 할 일이 없고,
    # 결정할 안도 없다. RCA도 잠긴다 (has_capa_work)
    with conflict("capa_finalized"):
        await service.finalize(INCIDENT, finalize_request(), QA)
    with conflict("capa_nothing_to_write"):
        await service.start(INCIDENT, CapaStartRequest(), QA)
    with conflict("capa_not_waiting"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=2), QA
        )
    async with database.transaction() as session:
        assert await RcaRepository(session).has_capa_work(rca_id)


async def finish_actions(database: Database) -> None:
    """조치 수행 결과가 DB에 기록됨 (시나리오: SQL로 넣는다)."""
    async with database.transaction() as session:
        await session.execute(
            update(CapaAction).values(status="완료", actual_done_date=date(2026, 12, 7))
        )


async def approve_capa_report(database: Database, service: CapaAgentService):
    """보고서 화면의 CAPA 보고서 승인 (→ CAPA 진행 중) → 조치 수행 결과가 DB에 기록됨(완료)
    → CAPA Agent가 유효성 평가를 시작한다."""
    async with database.transaction() as session:
        version = (await session.get(IncidentReport, INCIDENT)).updated_at
    approved = await CapaService(database).approve(
        INCIDENT, ReportApproveRequest(version=version), QA
    )
    await finish_actions(database)
    await service.start(INCIDENT, CapaStartRequest(), QA)
    return approved


async def test_capa_report_approval_evaluates_every_action_with_later_batches(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    later = await add_later_batches(database, [98.9, 99.2])
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await approve_everything(service, runs, rca_id)
    await service.finalize(INCIDENT, finalize_request(), QA)

    # CAPA 보고서 승인 = 조치 완료로 가정 → 시작하면 유효성 평가를 쓴다
    approved = await approve_capa_report(database, service)
    assert approved.status == "CAPA 진행 중"
    await runs.wait(rca_id)

    review = await service.get_review(INCIDENT)
    for a in review.actions:
        assert (a.evaluation.revision, a.evaluation.status) == (1, "검토 대기")
        assert a.evaluation.fields.effectiveness == "유효"  # 판정은 서버가 정한다
        assert [b.batch_no for b in a.evaluation.fields.eval_batches] == later

    # 초안·평가 계획은 이제 결정할 수 없고, 평가만 받는다
    with conflict("capa_invalid_status"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), QA
        )
    for cause_no in CAUSES:
        for action_type in TYPES:
            await decide(service, runs, rca_id, cause_no, action_type, "유효성 평가")

    async with database.transaction() as session:
        actions = list(await session.scalars(select(CapaAction)))
        assert {(a.effectiveness, a.status) for a in actions} == {("유효", "완료")}
        assert all(a.eval_result and a.judgment_basis and a.evaluated_at for a in actions)
        assert await count(database, CapaEvalBatch) == 4 * len(later)
        summary = (await session.scalars(select(CapaEffectivenessReview))).one()
        incident = await session.get(IncidentReport, INCIDENT)
    # 보고서 단위 평가 초안: 종합 판정·근거 요약만, 평가 의견과 완료는 품질 담당자가 한다
    assert summary.overall_judgment == "효과적" and "CA-R1-01 유효" in summary.evidence_summary
    assert summary.review_opinion is None and summary.approved_at is None
    assert incident.status == "CAPA 진행 중"
    review = await service.get_review(INCIDENT)
    assert all(a.evaluation.status == "승인" for a in review.actions)
    with conflict("capa_nothing_to_write"):
        await service.start(INCIDENT, CapaStartRequest(), QA)


async def test_evaluation_without_later_batches_is_on_hold(database: Database) -> None:
    rca_id = await prepare(database, causes=(1,))
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await approve_everything(service, runs, rca_id, causes=(1,))
    one = finalize_request()
    one.actions = [a for a in one.actions if a.cause_no == 1]
    await service.finalize(INCIDENT, one, QA)
    await approve_capa_report(database, service)
    await runs.wait(rca_id)
    review = await service.get_review(INCIDENT)
    assert {a.evaluation.fields.effectiveness for a in review.actions} == {"판단 보류"}


async def test_later_batches_fall_back_to_the_manufacturing_date(database: Database) -> None:
    """공정 종료 시각이 없으면 제조일로 일탈 배치 다음 배치를 찾는다 (없다고 보류하지 않는다)."""
    await prepare(database, causes=(1,))
    later = await add_later_batches(database, [98.9, 99.2])
    async with database.transaction() as session:
        repo = BatchAnalysisRepository(session)
        focus = await repo.get_focus_batch(INCIDENT)
        focus_day = focus["work_end"].date()
        await session.execute(
            update(BrStep)
            .where(BrStep.order_id.in_([focus["order_id"], N_BATCHES + 1]))
            .values(work_end=None)
        )
        await session.execute(
            update(BatchRecord)
            .where(BatchRecord.order_id == focus["order_id"])
            .values(mfg_date=focus_day)
        )
        await session.execute(
            update(BatchRecord)
            .where(BatchRecord.order_id == N_BATCHES + 1)
            .values(mfg_date=focus_day + timedelta(days=2))
        )
    async with database.transaction() as session:
        repo = BatchAnalysisRepository(session)
        focus = await repo.get_focus_batch(INCIDENT)
        assert focus["work_end"] is None
        rows = await repo.list_next_batches(focus, limit=5)
    assert [r["batch_no"] for r in rows] == later


async def test_evaluation_uses_the_confirmed_capa_action(database: Database) -> None:
    """CAPA 보고서에서 고친 조치 내용·합격기준이 유효성 평가 프롬프트에 들어간다."""
    rca_id = await prepare(database, causes=(1,))
    await add_later_batches(database, [98.9])
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await approve_everything(service, runs, rca_id, causes=(1,))
    one = finalize_request()
    one.actions = [a for a in one.actions if a.cause_no == 1]
    await service.finalize(INCIDENT, one, QA)
    async with database.transaction() as session:
        await session.execute(
            update(CapaAction)
            .where(CapaAction.action_type == "시정조치")
            .values(action_desc="사람이 고친 조치", acceptance_criteria="수율 98.0% 이상")
        )
    await approve_capa_report(database, service)
    await runs.wait(rca_id)

    prompts = {
        key[1]: "".join(str(m.content) for m in messages)
        for key, messages in scripted.structured_calls
        if key[2] == "유효성 평가"
    }
    assert "사람이 고친 조치" in prompts["시정조치"] and "수율 98.0% 이상" in prompts["시정조치"]
    assert "사람이 고친 조치" not in prompts["예방조치"]


async def test_finalize_needs_every_action_approved_in_both_stages(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)

    with conflict("capa_not_approved"):
        await service.finalize(INCIDENT, finalize_request(), QA)

    for cause_no in CAUSES:  # 초안만 승인하고 평가 계획은 검토 대기
        for action_type in TYPES:
            await decide(service, runs, rca_id, cause_no, action_type, "초안")
    with conflict("capa_not_approved") as caught:
        await service.finalize(INCIDENT, finalize_request(), QA)
    assert "평가 계획" in str(caught.value)
    assert await count(database, CapaPlan) == 0 and await count(database, CapaAction) == 0


async def test_finalize_input_errors_leave_nothing_behind(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await approve_everything(service, runs, rca_id)

    partial = finalize_request()
    partial.actions.pop()
    with pytest.raises(CapaInputError, match="하나씩"):
        await service.finalize(INCIDENT, partial, QA)

    unknown = finalize_request()
    unknown.actions[0].assignee_id = 999
    with pytest.raises(CapaInputError, match="없는 담당자입니다: 999"):
        await service.finalize(INCIDENT, unknown, QA)

    extra = finalize_request()
    extra.actions[0].cause_no = 7
    with pytest.raises(CapaInputError, match="남음: R"):
        await service.finalize(INCIDENT, extra, QA)
    assert await count(database, CapaPlan) == 0 and await count(database, CapaAction) == 0

    await service.finalize(INCIDENT, finalize_request(), QA)  # 고친 요청은 통과
    assert await count(database, CapaAction) == 4


# ── 저장소·스키마 제약 ───────────────────────────────────────────────────────


async def test_repository_numbers_events_and_the_schema_rejects_bad_rows(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    key = {"rca_id": rca_id, "cause_no": 1, "action_type": "시정조치", "stage": "초안"}
    async with database.transaction() as session:
        repo = CapaAgentRepository(session)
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
                await CapaAgentRepository(session).insert_revision(**{**key, **bad})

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

    monkeypatch.setattr(CapaAgentRepository, "append_step", broken)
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
    await service.start(INCIDENT, CapaStartRequest(), QA)
    await asyncio.sleep(0.1)
    await set_status(database, "RCA 보고서 검토 중")
    await runs.wait(rca_id)
    assert await count(database, CapaActionRevision) == 0
    async with database.transaction() as session:
        run = (await session.scalars(select(CapaAgentRun))).one()
        assert run.status == "cancelled"


async def test_run_closed_as_stale_is_not_reopened_by_a_late_result(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database, delay=0.3)
    await service.start(INCIDENT, CapaStartRequest(), QA)
    await asyncio.sleep(0.1)
    async with database.transaction() as session:
        await session.execute(text(f"UPDATE capa_agent_run SET {LONG_IDLE}"))
        assert await CapaAgentRepository(session).expire_stale_runs(rca_id, 60) == 1
    await runs.wait(rca_id)
    assert await count(database, CapaActionRevision) == 0
    async with database.transaction() as session:
        run = (await session.scalars(select(CapaAgentRun))).one()
        assert run.status == "failed"


async def test_drafts_lock_rca_rerun_before_finalize(database: Database) -> None:
    # 검토 이력이 근본원인을 참조하므로 확정 전이라도 RCA 다시 분석(근본원인 교체)을 막는다
    rca_id = await prepare(database)
    async with database.transaction() as session:
        assert not await RcaRepository(session).has_capa_work(rca_id)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    async with database.transaction() as session:
        assert await RcaRepository(session).has_capa_work(rca_id)


async def test_long_run_that_keeps_recording_steps_is_not_stale(database: Database) -> None:
    rca_id = await prepare(database)
    async with database.transaction() as session:
        repo = CapaAgentRepository(session)
        run = await repo.insert_run(rca_id, uuid4())
        await session.execute(
            text("UPDATE capa_agent_run SET started_at = LOCALTIMESTAMP - interval '2 hours'")
        )
        await repo.append_step(run.run_id, {"stage": 1, "text": "작성 중"})
        assert await repo.expire_stale_runs(rca_id, 60) == 0


async def test_stale_check_does_not_depend_on_the_session_time_zone(database: Database) -> None:
    # at은 UTC(Z), started_at은 tz 없는 세션 시각이다. KST 세션에서도 방금 쓴 기록은 살아 있다
    rca_id = await prepare(database)
    async with database.transaction() as session:
        await session.execute(text("SET LOCAL TimeZone = 'Asia/Seoul'"))
        repo = CapaAgentRepository(session)
        run = await repo.insert_run(rca_id, uuid4())
        await repo.append_step(run.run_id, {"stage": 1, "text": "작성 중"})
        assert await repo.expire_stale_runs(rca_id, 60) == 0


async def test_step_times_use_the_database_clock(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    async with database.transaction() as session:
        run = (await session.scalars(select(CapaAgentRun))).one()
        assert run.steps
        # API로 나가므로 시간대가 붙은 UTC(Z)다
        assert all(step["at"].endswith("Z") for step in run.steps)
        # tz 없는 started_at·finished_at(DB 세션 시간대)과 같은 시계다
        inside = await session.scalar(
            text(
                "SELECT bool_and(CAST(e ->> 'at' AS timestamptz) "
                "BETWEEN CAST(started_at AS timestamptz) AND CAST(finished_at AS timestamptz)) "
                "FROM capa_agent_run, jsonb_array_elements(steps) AS e"
            )
        )
        assert inside is True


# ── 흐름(thread)과 검토 이력 맞추기 ──────────────────────────────────────────


def thread_of(rca_id: int, cause_no: int, action_type: str) -> str:
    return capa_agent_service.thread_id_for(rca_id, cause_no, action_type)


async def flow(service: CapaAgentService, rca_id: int, cause_no: int, action_type: str):
    return await service._agent_service.get_thread("capa", thread_of(rca_id, cause_no, action_type))


async def test_approving_the_plan_waits_for_execution_without_a_new_run(
    database: Database,
) -> None:
    rca_id = await prepare(database, causes=(1,))
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await decide(service, runs, rca_id, 1, "시정조치", "초안")
    calls = len(scripted.structured_calls)

    await decide(service, runs, rca_id, 1, "시정조치", "평가 계획")
    assert len(scripted.structured_calls) == calls  # LLM 없이 조치 대기로 옮기기만 한다
    assert await count(database, CapaAgentRun) == 2  # 시작 + 초안 승인 뒤 평가 계획 작성
    thread = await flow(service, rca_id, 1, "시정조치")
    assert thread.values["stage"] == "유효성 평가"
    assert thread.interrupts[0]["kind"] == "execution"  # CAPA 보고서 승인을 기다린다
    # 다른 안은 여전히 사람을 기다린다
    assert (await flow(service, rca_id, 1, "예방조치")).interrupts[0]["kind"] == "review"


async def test_decision_needs_the_flow_to_be_waiting_at_that_review(database: Database) -> None:
    rca_id = await prepare(database, causes=(1,))
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await service._agent_service.delete_thread("capa", thread_of(rca_id, 1, "시정조치"))

    with conflict("capa_flow_mismatch"):
        await service.approve(
            INCIDENT, "시정조치", 1, "초안", ApproveRequest(expected_revision=1), QA
        )
    assert await count(database, CapaActionRevision) == 2  # 결정은 저장되지 않았다


async def test_lost_thread_is_restored_from_the_history_without_rewriting(
    database: Database,
) -> None:
    # thread가 사라졌다 (memory 백엔드 재시작 등). 다시 쓰면 사람이 본 v1과 다른 v1이 승인된다
    rca_id = await prepare(database, causes=(1,))
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)
    seen = action_of(await service.get_review(INCIDENT), 1, "시정조치").draft.fields
    await service._agent_service.delete_thread("capa", thread_of(rca_id, 1, "시정조치"))
    calls = len(scripted.structured_calls)

    await start_and_wait(service, runs, rca_id)
    assert len(scripted.structured_calls) == calls  # LLM 없이 이력으로 다시 세운다
    review = await service.get_review(INCIDENT)
    assert action_of(review, 1, "시정조치").draft.revision == 1
    assert review.run.status == "done"
    thread = await flow(service, rca_id, 1, "시정조치")
    assert thread.interrupts[0]["content"]["action"]["action_desc"] == seen.action_desc
    assert thread.values.get(CONTEXT_KEY) is None  # 큰 컨텍스트는 checkpoint에 남지 않는다

    await decide(service, runs, rca_id, 1, "시정조치", "초안")  # 이제 결정을 받는다
    thread = await flow(service, rca_id, 1, "시정조치")
    assert thread.values["approved"]["초안"]["action"]["action_desc"] == seen.action_desc
    assert thread.interrupts[0]["stage"] == "평가 계획"


async def test_lost_thread_after_a_decision_continues_with_that_decision(
    database: Database,
) -> None:
    rca_id = await prepare(database, causes=(1,))
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await decide(service, runs, rca_id, 1, "예방조치", "초안", approve=False)
    async with database.transaction() as session:  # v2를 저장한 뒤 결정은 됐지만 흐름이 사라짐
        await CapaAgentRepository(session).insert_revision(
            rca_id=rca_id, cause_no=1, action_type="예방조치", stage="초안",
            status="반려", revision=2, reason="기한을 적어 주세요", reviewer_id=REVIEWER,
        )  # fmt: skip
    await service._agent_service.delete_thread("capa", thread_of(rca_id, 1, "예방조치"))

    await start_and_wait(service, runs, rca_id)
    rewrite = scripted.structured_calls[-1]
    assert rewrite[0] == (1, "예방조치", "초안")
    assert "기한을 적어 주세요" in "".join(str(m.content) for m in rewrite[1])
    pa = action_of(await service.get_review(INCIDENT), 1, "예방조치")
    assert (pa.draft.revision, pa.draft.status) == (3, "검토 대기")  # 번호가 이력에 이어진다


async def test_decision_on_a_flow_that_differs_from_the_history_is_a_conflict(
    database: Database,
) -> None:
    rca_id = await prepare(database, causes=(1,))
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)
    async with database.transaction() as session:  # 이력의 v1 내용이 흐름의 v1과 다르게
        await session.execute(
            update(CapaActionRevision)
            .where(CapaActionRevision.action_type == "시정조치")
            .values(action_desc="사람이 본 안")
        )

    with conflict("capa_flow_mismatch"):
        await decide(service, runs, rca_id, 1, "시정조치", "초안")
    calls = len(scripted.structured_calls)
    await start_and_wait(service, runs, rca_id)  # 이력으로 다시 세운다
    assert len(scripted.structured_calls) == calls
    await decide(service, runs, rca_id, 1, "시정조치", "초안")
    thread = await flow(service, rca_id, 1, "시정조치")
    assert thread.values["approved"]["초안"]["action"]["action_desc"] == "사람이 본 안"


async def test_plan_approval_is_kept_when_moving_the_flow_fails(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    rca_id = await prepare(database, causes=(1,))
    service, runs, _ = make_service(database)
    await start_and_wait(service, runs, rca_id)
    await decide(service, runs, rca_id, 1, "시정조치", "초안")

    async def broken(*args, **kwargs):
        raise RuntimeError("checkpointer down")

    monkeypatch.setattr(service, "_advance", broken)
    await decide(service, runs, rca_id, 1, "시정조치", "평가 계획")
    ca = action_of(await service.get_review(INCIDENT), 1, "시정조치")
    assert ca.plan.status == "승인"  # 결정은 커밋됐다
    assert (await flow(service, rca_id, 1, "시정조치")).interrupts  # 흐름은 아직 멈춰 있다

    monkeypatch.undo()
    await start_and_wait(service, runs, rca_id)  # 다음 start가 승인으로 흐름을 옮긴다
    thread = await flow(service, rca_id, 1, "시정조치")
    assert thread.interrupts[0]["kind"] == "execution"


async def test_start_carries_a_saved_decision_into_the_flow(database: Database) -> None:
    # 결정을 저장한 뒤 흐름을 이어 가기 전에 워커가 죽은 경우
    rca_id = await prepare(database, causes=(1,))
    service, runs, scripted = make_service(database)
    await start_and_wait(service, runs, rca_id)
    async with database.transaction() as session:
        await CapaAgentRepository(session).insert_revision(
            rca_id=rca_id, cause_no=1, action_type="예방조치", stage="초안",
            status="반려", revision=1, reason="범위를 명시해 주세요", reviewer_id=REVIEWER,
        )  # fmt: skip

    await start_and_wait(service, runs, rca_id)
    pa = action_of(await service.get_review(INCIDENT), 1, "예방조치")
    assert [(e.revision, e.status) for e in pa.draft.history] == [
        (1, "검토 대기"), (1, "반려"), (2, "검토 대기"),
    ]  # fmt: skip
    rewrite = scripted.structured_calls[-1]
    assert rewrite[0] == (1, "예방조치", "초안")
    assert "범위를 명시해 주세요" in "".join(str(m.content) for m in rewrite[1])
    # 결정을 기다리는 다른 안은 건드리지 않았다
    assert action_of(await service.get_review(INCIDENT), 1, "시정조치").draft.revision == 1


async def test_start_records_a_pause_that_missed_the_history(database: Database) -> None:
    # 흐름은 검토 대기로 멈췄지만 저장 전에 CAPA 단계를 벗어나 이력이 없는 경우
    rca_id = await prepare(database, causes=(1,))
    service, runs, scripted = make_service(database, delay=0.3)
    await service.start(INCIDENT, CapaStartRequest(), QA)
    await asyncio.sleep(0.1)
    await set_status(database, "RCA 보고서 검토 중")
    await runs.wait(rca_id)
    assert await count(database, CapaActionRevision) == 0
    calls = len(scripted.structured_calls)

    await set_status(database, "CAPA 보고서 작성 중")
    await start_and_wait(service, runs, rca_id)
    assert len(scripted.structured_calls) == calls  # 다시 쓰지 않고 이력만 남긴다
    review = await service.get_review(INCIDENT)
    assert [(a.draft.revision, a.draft.status) for a in review.actions] == [
        (1, "검토 대기"), (1, "검토 대기"),
    ]  # fmt: skip
    assert review.run.status == "done"


async def test_start_after_shutdown_resumes_every_unfinished_flow(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, scripted = make_service(database, delay=30.0)
    await service.start(INCIDENT, CapaStartRequest(), QA)
    await asyncio.sleep(0.2)
    await runs.cancel_all()

    scripted.delay = 0.0
    await start_and_wait(service, runs, rca_id)
    review = await service.get_review(INCIDENT)
    assert all((a.draft.revision, a.draft.status) == (1, "검토 대기") for a in review.actions)


@pytest.mark.parametrize(("limit", "parallel"), [(1, False), (4, True)])
async def test_max_concurrency_limits_flows_written_at_once(
    database: Database, limit: int, parallel: bool
) -> None:
    rca_id = await prepare(database)
    service, runs, scripted = make_service(database, delay=0.05, CAPA_MAX_CONCURRENCY=limit)
    await start_and_wait(service, runs, rca_id)
    assert (scripted.max_active > 1) is parallel
    assert await count(database, CapaActionRevision) == 4


async def test_flows_survive_a_restart_with_the_postgres_checkpointer(
    postgres_url: URL, database: Database
) -> None:
    rca_id = await prepare(database, causes=(1,))
    async with open_postgres_memory(conninfo(postgres_url)) as memory:
        service, runs, _ = make_service(database, checkpointer=memory.checkpointer)
        await start_and_wait(service, runs, rca_id)

    # 풀·그래프·서비스를 새로 만든다 (재시작 가정)
    async with open_postgres_memory(conninfo(postgres_url)) as memory:
        service, runs, scripted = make_service(database, checkpointer=memory.checkpointer)
        await decide(service, runs, rca_id, 1, "시정조치", "초안")
        await decide(service, runs, rca_id, 1, "시정조치", "평가 계획")
        thread = await flow(service, rca_id, 1, "시정조치")

    assert [k for k, _ in scripted.structured_calls] == [(1, "시정조치", "평가 계획")]
    assert thread.interrupts[0]["kind"] == "execution"  # 조치 대기도 재시작 뒤에 남는다
    assert thread.values[CONTEXT_KEY] is None  # 큰 컨텍스트는 checkpoint에 남지 않는다


# ── 자동 흐름 (RCA 승인 뒤 → CAPA 보고서, 조치 완료 뒤 → 유효성 평가) ──────────


async def test_auto_flow_builds_the_capa_report_without_review(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)

    await service.start_after_approval(INCIDENT)  # RCA 보고서 승인 커밋 뒤
    await runs.wait(rca_id)

    async with database.transaction() as session:
        plan = await session.scalar(select(CapaPlan))
        assert plan.capa_no == "CAPA-2021-0102-850" and plan.owner_id == REVIEWER
        actions = list(await session.scalars(select(CapaAction).order_by(CapaAction.cause_no)))
        assert len(actions) == len(CAUSES) * len(TYPES)
        for a in actions:  # 기본값 (보고서 화면에서 고친다)
            assert (a.assignee_id, a.department) == (ASSIGNEE, "생산1팀")
            assert a.due_date == date.today() + timedelta(days=30)
            assert a.acceptance_criteria == "제안: 치핑 폐기량이 줄었는지 확인"
            assert a.action_desc and a.eval_metric and a.status == "미착수"
        decisions = list(
            await session.scalars(
                select(CapaActionRevision).where(CapaActionRevision.status == "승인")
            )
        )
        assert len(decisions) == len(actions) * 2  # 초안·평가 계획, 검토자 없음 = 자동
        assert {d.reviewer_id for d in decisions} == {None}
        incident = await session.get(IncidentReport, INCIDENT)
        assert incident.status == "CAPA 보고서 작성 중"  # 상태는 보고서 서비스가 바꾼다
        notices = list(await session.scalars(select(Notification)))
        assert [(n.notification_type, n.recipient_id) for n in notices] == [
            ("CAPA 보고서", REVIEWER)
        ]
        assert notices[0].title == "CAPA 보고서 검토 요청, Batch B8"
        assert notices[0].summary.endswith("CAPA-2021-0102-850 검토를 요청했습니다")

    # 다시 시작해도 할 일이 없다 (이미 만들어짐)
    with conflict("capa_nothing_to_write"):
        await service.start_auto(INCIDENT, QA)
    # 실패는 승인 응답을 깨지 않는다
    await service.start_after_approval(999)


async def test_auto_flow_waits_for_a_department(database: Database) -> None:
    rca_id = await prepare(database)
    async with database.transaction() as session:
        await session.execute(update(IncidentReport).values(department=None))
    service, runs, _ = make_service(database)
    await service.start_auto(INCIDENT)
    await runs.wait(rca_id)
    assert await count(database, CapaPlan) == 0  # 부서를 모르면 만들지 않는다

    async with database.transaction() as session:
        await session.execute(update(IncidentReport).values(department="생산1팀"))
    accepted = await service.start_auto(INCIDENT, QA)  # POST /capa/{id}: 확정만 남음
    assert accepted.run is None
    assert await count(database, CapaPlan) == 1


async def test_capa_report_approval_starts_the_evaluation_at_once(database: Database) -> None:
    rca_id = await prepare(database)
    later = await add_later_batches(database, [98.9, 99.2])
    service, runs, _ = make_service(database)
    await service.start_auto(INCIDENT)
    await runs.wait(rca_id)
    async with database.transaction() as session:
        version = (await session.get(IncidentReport, INCIDENT)).updated_at
    approve = CapaService(database, on_approved=service.start_after_approval).approve
    await approve(INCIDENT, ReportApproveRequest(version=version), QA)

    # 조치 수행은 가정 → 승인이 커밋되면 감시 주기를 기다리지 않고 바로 평가
    await runs.wait(rca_id)

    async with database.transaction() as session:
        actions = list(await session.scalars(select(CapaAction)))
        assert {a.effectiveness for a in actions} == {"유효"}
        batches = await session.scalars(select(CapaEvalBatch.order_id).distinct())
        assert len(list(batches)) == len(later)
        review = await session.scalar(select(CapaEffectivenessReview))
        assert review.evidence_summary and review.overall_judgment == "효과적"
        assert review.review_opinion is None and review.approved_at is None  # 사람이 쓴다
        notices = await session.scalars(
            select(Notification.recipient_id)
            .where(Notification.notification_type == "유효성 평가 보고서")
            .order_by(Notification.recipient_id)
        )
        assert list(notices) == [REVIEWER, ASSIGNEE]  # 품질 담당자, 공정 엔지니어
    assert await service.evaluate_done_actions() == []  # 한 번만


async def test_watcher_evaluates_an_approval_that_missed_the_hook(database: Database) -> None:
    """승인 직후 시작이 실패해도(워커 재시작 등) 감시 작업이 조치 완료 사건을 평가한다."""
    rca_id = await prepare(database)
    await add_later_batches(database, [98.9, 99.2])
    service, runs, _ = make_service(database)
    await service.start_auto(INCIDENT)
    await runs.wait(rca_id)
    async with database.transaction() as session:
        version = (await session.get(IncidentReport, INCIDENT)).updated_at
    await CapaService(database).approve(INCIDENT, ReportApproveRequest(version=version), QA)

    assert await service.evaluate_done_actions() == [INCIDENT]
    await runs.wait(rca_id)
    assert await service.evaluate_done_actions() == []
