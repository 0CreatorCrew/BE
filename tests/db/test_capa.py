"""CAPA 서비스 — 실제 PostgreSQL 18 (testcontainers) + 실제 CAPA 그래프 + 대본 LLM.

자동 흐름: RCA 승인 → 초안·평가 계획 → CAPA 보고서 확정, CAPA 보고서 승인 → 수행 기록 → 수행 완료
→ 유효성 평가 초안(승인은 품질 담당자). 상태 검사·실패 재시도·저장 보호를 실제 DB로 확인한다.
"""

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from sqlalchemy import URL, select, text, update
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
    CompletionReport,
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
"""이 배치의 품질 담당자 (incident_report.qa_id). CAPA Agent 다시 시작은 이 사람만 한다."""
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


async def count(db: Database, model) -> int:
    async with db.transaction() as session:
        return len(list(await session.scalars(select(model))))


async def run_auto(service: CapaAgentService, runs: RunManager, rca_id: int) -> None:
    await service.start_auto(INCIDENT, QA)
    await runs.wait(rca_id)


start_and_wait = run_auto


async def build_capa_report(database: Database, service, runs, rca_id) -> None:
    """RCA 승인 뒤 자동 흐름 → CAPA 보고서 확정 → 품질 담당자 승인 (→ CAPA 진행 중, 조치 대기)."""
    await service.start_after_approval(INCIDENT)
    await runs.wait(rca_id)
    approved = await CapaService(database).approve(INCIDENT, QA)
    assert approved.status == "CAPA 진행 중"


async def record_execution(database: Database, **where) -> None:
    """설비 담당자의 수행 기록이 SQL로 들어온다 (실제 완료일)."""
    async with database.transaction() as session:
        await session.execute(
            update(CapaAction)
            .filter_by(**where)
            .values(actual_done_date=date(2026, 12, 1), execution_evidence="작업 기록")
        )


# ── 시작 ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "status",
    ["RCA 진행 중", "RCA 보고서 작성 중", "RCA 보고서 검토 중", "완료보고서 작성 중", "완료"],
)
async def test_start_only_when_rca_has_handed_over(database: Database, status: str) -> None:
    await prepare(database, status=status)
    service, _, _ = make_service(database)
    with conflict("capa_invalid_status"):
        await service.start_auto(INCIDENT, QA)
    assert await count(database, CapaAgentRun) == 0


@pytest.mark.parametrize(
    "profile",
    [
        QA.model_copy(update={"person_id": ASSIGNEE}),  # 다른 품질 담당자
        QA.model_copy(update={"role": "공정 엔지니어"}),  # 같은 사람이라도 역할이 다름
    ],
)
async def test_only_the_assigned_qa_can_restart(database: Database, profile: UserProfile) -> None:
    await prepare(database)
    service, _, _ = make_service(database)
    with pytest.raises(PermissionDeniedError):
        await service.start_auto(INCIDENT, profile)
    assert await count(database, CapaAgentRun) == 0


async def test_start_input_errors(database: Database) -> None:
    service, _, _ = make_service(database)
    with pytest.raises(IncidentNotFoundError):
        await service.start_auto(999, QA)

    await prepare(database, causes=())
    with pytest.raises(CapaInputError, match="채택된 근본원인이 없습니다"):
        await service.start_auto(INCIDENT, QA)


async def test_start_without_an_rca_report_is_not_found(database: Database) -> None:
    await _seed(database)
    await set_status(database, "CAPA 보고서 작성 중")
    service, _, _ = make_service(database)
    with pytest.raises(CapaNotFoundError, match="RCA 보고서"):
        await service.start_auto(INCIDENT, QA)


async def test_running_run_blocks_start_until_it_goes_stale(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    async with database.transaction() as session:
        await CapaAgentRepository(session).insert_run(rca_id, uuid4())

    with conflict("capa_running"):
        await service.start_auto(INCIDENT, QA)

    # 워커가 죽어 running으로 남은 실행은 시간이 지나면 실패로 정리되고 새로 시작된다
    async with database.transaction() as session:
        await session.execute(
            text("UPDATE capa_agent_run SET started_at = LOCALTIMESTAMP - interval '2 hours'")
        )
    accepted = await service.start_auto(INCIDENT, QA)
    await runs.wait(rca_id)
    assert accepted.run.run_no == 2
    async with database.transaction() as session:
        first = (await session.scalars(select(CapaAgentRun).where(CapaAgentRun.run_no == 1))).one()
        assert first.status == "failed" and "멈춤" in first.steps[-1]["text"]


# ── CAPA 보고서 (RCA 승인 뒤) ─────────────────────────────────────────────────


async def test_auto_flow_builds_the_capa_report_without_review(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)
    async with database.transaction() as session:
        before = (await session.get(IncidentReport, INCIDENT)).updated_at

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
        assert incident.updated_at > before  # 보고서 목록의 최근 갱신
        notices = list(
            await session.scalars(select(Notification).order_by(Notification.notification_id))
        )
        assert [(n.notification_type, n.recipient_id) for n in notices] == [
            ("CAPA 완료", ASSIGNEE),
            ("CAPA 완료", REVIEWER),
        ]
        assert notices[0].title == "CAPA 분석 완료, Batch B8"
        assert notices[0].summary.startswith("타정 CAPA-2021-0102-850 분석이 끝났습니다")
        assert await RcaRepository(session).has_capa_work(rca_id)  # RCA 다시 분석을 막는다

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


async def test_failed_action_is_written_again_in_the_same_flow(database: Database) -> None:
    rca_id = await prepare(database)
    failures = {"left": 1}

    def flaky(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        if key == (2, "예방조치", "초안") and failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("secret internal detail")
        return _action(key, messages)

    service, runs, _ = make_service(database, structured={ActionDraft: flaky})
    await run_auto(service, runs, rca_id)
    assert await count(database, CapaAction) == 4
    async with database.transaction() as session:
        steps = [s for r in await session.scalars(select(CapaAgentRun)) for s in r.steps]
    failed = [s for s in steps if s["data"].get("event") == "failed"]
    assert [(s["data"]["cause_no"], s["data"]["action_type"]) for s in failed] == [(2, "예방조치")]
    assert "secret" not in str(steps)


async def test_flow_where_every_action_fails_builds_nothing(database: Database) -> None:
    rca_id = await prepare(database)

    def boom(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        raise RuntimeError("boom")

    service, runs, scripted = make_service(database, structured={ActionDraft: boom})
    await run_auto(service, runs, rca_id)
    assert await count(database, CapaPlan) == 0
    assert await count(database, CapaActionRevision) == 0
    async with database.transaction() as session:
        assert {r.status for r in await session.scalars(select(CapaAgentRun))} == {"failed"}

    scripted.structured[ActionDraft] = _action  # 고친 뒤 POST /capa/{id}
    await run_auto(service, runs, rca_id)
    assert await count(database, CapaPlan) == 1


async def test_shutdown_marks_running_work_as_cancelled(database: Database) -> None:
    rca_id = await prepare(database)
    service, runs, scripted = make_service(database, delay=30.0)
    accepted = await service.start_auto(INCIDENT, QA)
    await asyncio.sleep(0.2)
    await runs.cancel_all()
    async with database.transaction() as session:
        run = await session.get(CapaAgentRun, accepted.run.run_id)
        assert run.status == "cancelled" and run.steps[-1]["text"] == "작성이 취소됨"
    assert await count(database, CapaActionRevision) == 0

    scripted.delay = 0.0  # 재시작 뒤 다시 시작하면 끝까지 간다
    await run_auto(service, runs, rca_id)
    assert await count(database, CapaPlan) == 1


@pytest.mark.parametrize(("limit", "parallel"), [(1, False), (4, True)])
async def test_max_concurrency_limits_flows_written_at_once(
    database: Database, limit: int, parallel: bool
) -> None:
    rca_id = await prepare(database)
    service, runs, scripted = make_service(database, delay=0.05, CAPA_MAX_CONCURRENCY=limit)
    await run_auto(service, runs, rca_id)
    assert (scripted.max_active > 1) is parallel
    assert await count(database, CapaAction) == 4


async def test_watcher_drafts_an_rca_approval_that_missed_the_hook(database: Database) -> None:
    """RCA 승인 직후 시작이 실패해도 감시 작업이 CAPA 초안을 만든다. 실행이 있으면 다시 안 본다."""
    rca_id = await prepare(database)
    service, runs, _ = make_service(database)

    assert await service.draft_missed_approvals() == [INCIDENT]
    assert await service.draft_missed_approvals() == []  # 실행 기록이 생김
    await runs.wait(rca_id)
    async with database.transaction() as session:
        assert (await session.scalars(select(CapaPlan))).one().rca_id == rca_id
    assert await service.draft_missed_approvals() == []


# ── 수행 완료 → 유효성 평가 초안 ─────────────────────────────────────────────


async def test_execution_records_start_the_evaluation_and_draft_the_review(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    later = await add_later_batches(database, [98.9, 99.2])
    service, runs, _ = make_service(database)
    await build_capa_report(database, service, runs, rca_id)

    # CAPA 보고서 승인만으로는 평가하지 않는다 — 수행 기록을 기다린다
    assert await service.evaluate_done_actions() == []
    await record_execution(database, cause_no=1)
    assert await service.evaluate_done_actions() == []  # 일부만 수행됨
    with conflict("capa_actions_pending"):  # 다시 시작 API로도 시작하지 않는다
        await service.start_auto(INCIDENT, QA)
    assert await service.start_evaluation(INCIDENT) is False
    async with database.transaction() as session:  # 일부만 수행됐으면 완료·알림도 없다
        assert set(await session.scalars(select(CapaAction.status))) == {"미착수"}
        types = await session.scalars(select(Notification.notification_type))
        assert "CAPA 수행 완료" not in set(types)
    await record_execution(database)

    assert await service.evaluate_done_actions() == [INCIDENT]
    await runs.wait(rca_id)

    async with database.transaction() as session:
        actions = list(await session.scalars(select(CapaAction)))
        assert {(a.status, a.effectiveness) for a in actions} == {("완료", "유효")}
        assert {a.actual_done_date for a in actions} == {date(2026, 12, 1)}  # 기록 값 유지
        assert all(a.eval_result and a.judgment_basis and a.evaluated_at for a in actions)
        assert await count(database, CapaEvalBatch) == 4 * len(later)
        summary = (await session.scalars(select(CapaEffectivenessReview))).one()
        assert summary.overall_judgment == "효과적" and "CA-R1-01 유효" in summary.evidence_summary
        # 초안까지만: 평가 의견·승인은 품질 담당자가 한다
        assert (summary.review_opinion, summary.reviewer_id, summary.approved_at) == (None,) * 3
        assert (await session.get(IncidentReport, INCIDENT)).status == "CAPA 진행 중"
        assert list(await session.scalars(select(CompletionReport))) == []
        notices = list(
            await session.execute(
                select(Notification.notification_type, Notification.recipient_id)
                .where(Notification.notification_type.not_in(["CAPA 완료", "CAPA 승인"]))
                .order_by(Notification.notification_id)
            )
        )
    assert [tuple(n) for n in notices] == [
        ("CAPA 수행 완료", REVIEWER),
        ("유효성 평가", ASSIGNEE),
        ("유효성 평가", REVIEWER),
    ]
    assert await service.evaluate_done_actions() == []  # 한 번만
    with conflict("capa_nothing_to_write"):
        await service.start_auto(INCIDENT, QA)


async def test_evaluation_keeps_what_the_qa_saved_first(database: Database) -> None:
    """품질 담당자가 먼저 저장한 칸은 Agent 초안이 덮어쓰지 않고, 빈 칸만 채운다."""
    rca_id = await prepare(database, causes=(1,))
    await add_later_batches(database, [98.9])
    service, runs, _ = make_service(database)
    await build_capa_report(database, service, runs, rca_id)
    async with database.transaction() as session:
        plan = (await session.scalars(select(CapaPlan))).one()
        await CapaAgentRepository(session).upsert_review(
            plan.capa_id, {"overall_judgment": "추가 관찰", "review_opinion": "더 본다"}
        )
    await record_execution(database)

    assert await service.start_evaluation(INCIDENT) is True
    await runs.wait(rca_id)
    async with database.transaction() as session:
        review = (await session.scalars(select(CapaEffectivenessReview))).one()
    assert (review.overall_judgment, review.review_opinion) == ("추가 관찰", "더 본다")
    assert "CA-R1-01 유효" in review.evidence_summary


async def test_evaluation_without_later_batches_is_on_hold(database: Database) -> None:
    rca_id = await prepare(database, causes=(1,))
    service, runs, _ = make_service(database)
    await build_capa_report(database, service, runs, rca_id)
    await record_execution(database)
    assert await service.evaluate_done_actions() == [INCIDENT]
    await runs.wait(rca_id)
    async with database.transaction() as session:
        effectiveness = set(await session.scalars(select(CapaAction.effectiveness)))
    assert effectiveness == {"판단 보류"}


async def test_evaluation_uses_the_confirmed_capa_action(database: Database) -> None:
    """CAPA 보고서에서 고친 조치 내용·합격기준이 유효성 평가 프롬프트에 들어간다."""
    rca_id = await prepare(database, causes=(1,))
    await add_later_batches(database, [98.9])
    service, runs, scripted = make_service(database)
    await service.start_after_approval(INCIDENT)
    await runs.wait(rca_id)
    async with database.transaction() as session:
        await session.execute(
            update(CapaAction)
            .where(CapaAction.action_type == "시정조치")
            .values(action_desc="사람이 고친 조치", acceptance_criteria="수율 98.0% 이상")
        )
    await CapaService(database).approve(INCIDENT, QA)
    await record_execution(database)
    await service.evaluate_done_actions()
    await runs.wait(rca_id)

    prompts = {
        key[1]: "".join(str(m.content) for m in messages)
        for key, messages in scripted.structured_calls
        if key[2] == "유효성 평가"
    }
    assert "사람이 고친 조치" in prompts["시정조치"] and "수율 98.0% 이상" in prompts["시정조치"]
    assert "사람이 고친 조치" not in prompts["예방조치"]


async def test_flows_survive_a_restart_with_the_postgres_checkpointer(
    postgres_url: URL, database: Database
) -> None:
    rca_id = await prepare(database, causes=(1,))
    await add_later_batches(database, [98.9])
    async with open_postgres_memory(conninfo(postgres_url)) as memory:
        service, runs, _ = make_service(database, checkpointer=memory.checkpointer)
        await build_capa_report(database, service, runs, rca_id)
        thread = await flow(service, rca_id, 1, "시정조치")
        assert thread.interrupts[0]["kind"] == "execution"  # 조치 대기
        assert thread.values.get(CONTEXT_KEY) is None  # 큰 컨텍스트는 checkpoint에 남지 않는다

    # 풀·그래프·서비스를 새로 만든다 (재시작 가정)
    await record_execution(database)
    async with open_postgres_memory(conninfo(postgres_url)) as memory:
        service, runs, scripted = make_service(database, checkpointer=memory.checkpointer)
        assert await service.evaluate_done_actions() == [INCIDENT]
        await runs.wait(rca_id)
    assert {k[2] for k, _ in scripted.structured_calls} == {"유효성 평가"}
    async with database.transaction() as session:
        assert (await session.scalars(select(CapaEffectivenessReview))).one().overall_judgment


def thread_of(rca_id: int, cause_no: int, action_type: str) -> str:
    return capa_agent_service.thread_id_for(rca_id, cause_no, action_type)


async def flow(service: CapaAgentService, rca_id: int, cause_no: int, action_type: str):
    return await service._agent_service.get_thread("capa", thread_of(rca_id, cause_no, action_type))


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
    async with database.transaction() as session:
        saved = len(  # Agent가 쓴 안 (자동 승인 기록은 빼고)
            list(
                await session.scalars(
                    select(CapaActionRevision).where(CapaActionRevision.status == "검토 대기")
                )
            )
        )
        assert saved > 0
        runs_ = list(await session.scalars(select(CapaAgentRun)))  # 단계마다 실행 1건
        assert {r.status for r in runs_} == {"done"}
        # 실시간 단계가 유실돼도 결과가 저장된 안마다 닫는 단계가 남는다
        done = [s for r in runs_ for s in r.steps if s["data"].get("event") == "done"]
        assert len(done) == saved


async def test_result_is_discarded_when_the_incident_left_the_capa_stage(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    service, runs, _ = make_service(database, delay=0.3)
    await service.start_auto(INCIDENT, QA)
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
    await service.start_auto(INCIDENT, QA)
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
        runs_ = list(await session.scalars(select(CapaAgentRun)))  # 단계마다 실행 1건
        assert any(run.steps for run in runs_)
        # API로 나가므로 시간대가 붙은 UTC(Z)다
        assert all(step["at"].endswith("Z") for run in runs_ for step in run.steps)
        # tz 없는 started_at·finished_at(DB 세션 시간대)과 같은 시계다
        inside = await session.scalar(
            text(
                "SELECT bool_and(CAST(e ->> 'at' AS timestamptz) "
                "BETWEEN CAST(started_at AS timestamptz) AND CAST(finished_at AS timestamptz)) "
                "FROM capa_agent_run, jsonb_array_elements(steps) AS e"
            )
        )
        assert inside is True
