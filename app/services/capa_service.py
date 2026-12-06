"""CAPA 초안 작성·검토(승인·반려)·확정.

넘겨받는 기준: 발생보고서 상태가 `CAPA 진행 중`(또는 `CAPA 보고서 작성 중`)이고 RCA에 채택
근본원인이 있을 때만 시작한다. 상태를 바꾸는 일은 이 서비스가 하지 않는다 (다른 모듈 담당).

```
POST start   → 안(원인 × 조치 유형 × 단계) 중 아직 못 쓴 것을 백그라운드로 쓴다 (202)
                 초안 → 검토 대기 ─ 승인 → 평가 계획 자동 작성 → 검토 대기 ─ 승인
                          └ 반려(사유) → 반려 사유를 넣어 다시 작성 → 검토 대기 (새 버전)
POST finalize → 모든 원인의 CA·PA가 두 단계 모두 승인된 뒤, 담당자·부서·기한·합격기준을 받아
                 capa_plan + capa_action으로 확정 (한 번에)
```
- 안 하나의 상태는 이력의 마지막 이벤트로 정한다 (`StageState`). 쓸 안은 `pending_tasks`가
  이력만 보고 정하므로 실패한 안은 `start`를 다시 부르면 그것만 다시 쓴다.
- 사람의 결정은 `expected_revision`이 현재 검토 대기 버전과 같을 때만 받는다.
  같은 버전을 두 화면에서 처리하면 먼저 저장한 쪽만 반영되고 나머지는 409.
- 트랜잭션: 요청 단위 세션을 쓰지 않고 단계마다 `Database.transaction()`으로 짧게 연다.
  LLM이 도는 동안 트랜잭션을 열어 두지 않는다. 같은 발생보고서의 변경은 행 잠금으로 순서를 맞춘다.
- 알림은 만들지 않는다.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.capa.state import CONTEXT_KEY
from app.agents.capa.write import MAX_TOOL_CALLS_KEY
from app.core.config import Settings
from app.core.exceptions import (
    CapaConflictError,
    CapaInputError,
    CapaNotFoundError,
    IncidentNotFoundError,
    ModelNotAvailableError,
)
from app.core.llm_models import AllModelEnum
from app.core.logging_config import bind_log_context
from app.db import Database
from app.models import CapaActionRevision, CapaAgentRun, IncidentReport, RcaReport, RcaRootCause
from app.repositories.capa_repository import CapaRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.agent import EndUser
from app.schemas.capa import (
    ActionReview,
    ApproveRequest,
    CapaPlanResponse,
    CapaProgressResponse,
    CapaReviewResponse,
    CapaRun,
    CapaRunAccepted,
    CapaStartRequest,
    CapaTaskProgress,
    FinalizeRequest,
    RejectRequest,
    RevisionEvent,
    RevisionFields,
    StageReview,
)
from app.schemas.capa_agent import (
    ACTION_CODES,
    ActionContent,
    ActionType,
    CapaCause,
    CapaFailure,
    CapaItemResult,
    CapaResult,
    CapaTask,
    PlanContent,
    RejectedRevision,
    Stage,
)
from app.schemas.investigation import AgentStep, EvidenceRef
from app.services.agent_service import AgentService
from app.services.investigation_context_service import InvestigationContextService

logger = logging.getLogger(__name__)

AGENT_ID = "capa"
START_STATUSES = ("CAPA 진행 중", "CAPA 보고서 작성 중")
"""CAPA를 시작·검토·확정할 수 있는 발생보고서 상태 (RCA가 넘겨온 뒤)."""
ACTION_TYPES: tuple[ActionType, ...] = ("시정조치", "예방조치")
DRAFT: Stage = "초안"
PLAN: Stage = "평가 계획"
WAITING, APPROVED, REJECTED = "검토 대기", "승인", "반려"

CONTENT_FIELDS = (
    "risk_desc",
    "action_desc",
    "scope",
    "containment_proposal",
    "eval_metric",
    "eval_scope",
    "eval_period",
    "acceptance_criteria",
    "rationale",
)
APPROVED_ACTION_FIELDS = ("risk_desc", "action_desc", "scope")
"""평가 계획을 쓸 때 LLM에 넘기는 승인된 조치 내용."""

HEARTBEAT_SECONDS = 15.0
"""진행 SSE에서 변화가 없을 때 연결 유지 신호를 보내는 간격."""
MAX_STREAM_SECONDS = 600.0
"""진행 SSE 한 연결의 최대 길이. 지나면 닫고 EventSource 재연결 → 스냅샷부터 다시."""

type RepositoryFactory = Callable[[AsyncSession], CapaRepository]
type RcaRepositoryFactory = Callable[[AsyncSession], RcaRepository]
type ContextServiceFactory = Callable[[AsyncSession], InvestigationContextService]
type ProgressKey = tuple[str, int]
"""(실행 상태 목록, 진행 기록 수의 합). 진행 스냅샷이 바뀌었는지 판단한다."""
type StageKey = tuple[int, str, str]
"""(원인 번호, 조치 유형, 단계)"""


class CapaRunManager:
    """워커 프로세스 안에서 도는 CAPA 작성 태스크. 승인 뒤 평가 계획, 반려 뒤 재작성이 있어서
    RCA당 여러 개일 수 있다."""

    def __init__(self) -> None:
        self._tasks: dict[int, set[asyncio.Task[None]]] = {}

    def spawn(self, rca_id: int, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro, name=f"capa:{rca_id}")
        self._tasks.setdefault(rca_id, set()).add(task)
        task.add_done_callback(lambda t: self._forget(rca_id, t))

    def _forget(self, rca_id: int, task: asyncio.Task[None]) -> None:
        tasks = self._tasks.get(rca_id)
        if tasks is not None:
            tasks.discard(task)
            if not tasks:
                del self._tasks[rca_id]

    async def wait(self, rca_id: int) -> None:
        """테스트용. 새로 생긴 태스크까지 끝나길 기다린다. 예외는 실행 기록에 남으므로 삼킨다."""
        while tasks := list(self._tasks.get(rca_id, ())):
            await asyncio.gather(*tasks, return_exceptions=True)

    async def cancel_all(self) -> None:
        """종료 시 남은 실행을 취소한다. 각 실행은 cancelled로 기록하고 끝난다."""
        tasks = [t for group in self._tasks.values() for t in group]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


capa_runs = CapaRunManager()


# ── 이력으로 상태 읽기 (순수 함수) ────────────────────────────────────────────


@dataclass(frozen=True)
class StageState:
    """한 조치·단계의 이력(seq 순서)과 거기서 읽는 현재 상태."""

    rows: tuple[CapaActionRevision, ...] = ()

    @property
    def last(self) -> CapaActionRevision | None:
        return self.rows[-1] if self.rows else None

    @property
    def status(self) -> str | None:
        return self.last.status if self.last else None

    @property
    def revision(self) -> int:
        return self.last.revision if self.last else 0

    @property
    def content(self) -> CapaActionRevision | None:
        """가장 최근 버전의 검토 대기 행 (안의 내용은 이 행에만 있다)."""
        for row in reversed(self.rows):
            if row.status == WAITING:
                return row
        return None


def group_states(revisions: Iterable[CapaActionRevision]) -> dict[StageKey, StageState]:
    grouped: dict[StageKey, list[CapaActionRevision]] = {}
    for row in revisions:
        grouped.setdefault((row.cause_no, row.action_type, row.stage), []).append(row)
    return {
        key: StageState(tuple(sorted(rows, key=lambda r: r.seq))) for key, rows in grouped.items()
    }


def _fields(row: CapaActionRevision | None) -> dict[str, str]:
    if row is None:
        return {}
    return {k: v for k in CONTENT_FIELDS if (v := getattr(row, k)) is not None}


def _rejected(state: StageState) -> RejectedRevision | None:
    last = state.last
    if last is None or last.status != REJECTED:
        return None
    return RejectedRevision(reason=last.reason or "", fields=_fields(state.content))


def pending_tasks(
    causes: Sequence[RcaRootCause],
    states: dict[StageKey, StageState],
    *,
    only: tuple[int, str] | None = None,
) -> list[CapaTask]:
    """이력만 보고 지금 써야 할 안을 정한다.

    초안이 없거나 반려됨 → 초안. 초안이 승인됐고 평가 계획이 없거나 반려됨 → 평가 계획.
    검토 대기 중이거나 승인된 안은 건드리지 않는다. 실패해서 이력이 안 남은 안도 여기서 다시 잡힌다.
    """
    tasks: list[CapaTask] = []
    for cause in causes:
        for action_type in ACTION_TYPES:
            if only is not None and only != (cause.cause_no, action_type):
                continue
            draft = states.get((cause.cause_no, action_type, DRAFT), StageState())
            if draft.last is None or draft.status == REJECTED:
                tasks.append(
                    CapaTask(
                        cause_no=cause.cause_no,
                        action_type=action_type,
                        stage=DRAFT,
                        rejected=_rejected(draft),
                    )
                )
            elif draft.status == APPROVED:
                plan = states.get((cause.cause_no, action_type, PLAN), StageState())
                if plan.last is None or plan.status == REJECTED:
                    approved = _fields(draft.content)
                    tasks.append(
                        CapaTask(
                            cause_no=cause.cause_no,
                            action_type=action_type,
                            stage=PLAN,
                            approved_action={
                                k: v for k, v in approved.items() if k in APPROVED_ACTION_FIELDS
                            },
                            rejected=_rejected(plan),
                        )
                    )
    return tasks


class CapaService:
    def __init__(
        self,
        database: Database,
        agent_service: AgentService,
        settings: Settings,
        *,
        repository_factory: RepositoryFactory,
        rca_repository_factory: RcaRepositoryFactory,
        context_service_factory: ContextServiceFactory,
        runs: CapaRunManager = capa_runs,
    ) -> None:
        self._database = database
        self._agent_service = agent_service
        self._settings = settings
        self._repository = repository_factory
        self._rca_repository = rca_repository_factory
        self._context_service = context_service_factory
        self._runs = runs

    # ── 공통 ─────────────────────────────────────────────────────────────────

    def _check_model(self, model: AllModelEnum | None) -> None:
        if model is not None and model not in self._settings.available_models:
            raise ModelNotAvailableError(model)

    async def _load(
        self, session: AsyncSession, incident_id: int, *, lock: bool
    ) -> tuple[IncidentReport, RcaReport, list[RcaRootCause]]:
        """발생보고서(잠금) + RCA 보고서 + 채택 근본원인. CAPA를 열 수 있는 상태인지도 본다."""
        rca = self._rca_repository(session)
        incident = await (rca.lock_incident(incident_id) if lock else rca.get_incident(incident_id))
        if incident is None:
            raise IncidentNotFoundError(incident_id)
        report = await rca.get_report(incident_id)
        if report is None:
            raise CapaNotFoundError(incident_id, "RCA report")
        return incident, report, await rca.list_root_causes(report.rca_id)

    @staticmethod
    async def _require_editable(
        repo: CapaRepository, incident: IncidentReport, report: RcaReport
    ) -> None:
        """CAPA를 열 수 있는 상태이고 아직 확정되지 않았을 때만 시작·결정·확정할 수 있다."""
        if incident.status not in START_STATUSES:
            raise CapaConflictError(
                f"Incident {incident.incident_id} is '{incident.status}'; "
                f"CAPA works only in {list(START_STATUSES)}"
            )
        if await repo.get_plan(report.rca_id) is not None:
            raise CapaConflictError(
                f"CAPA for incident {incident.incident_id} is already finalized"
            )

    # ── 시작 ─────────────────────────────────────────────────────────────────

    async def start(
        self, incident_id: int, request: CapaStartRequest, person_id: int
    ) -> CapaRunAccepted:
        """아직 못 쓴 안을 백그라운드로 쓴다. 쓸 것이 없으면 409."""
        self._check_model(request.model)
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                await self._require_editable(repo, incident, report)
                if not causes:
                    raise CapaInputError(
                        f"RCA for incident {incident_id} has no adopted root cause"
                    )
                await repo.expire_stale_runs(report.rca_id, self._settings.CAPA_RUN_TIMEOUT_SECONDS)
                if await repo.get_running_run(report.rca_id) is not None:
                    raise CapaConflictError(f"CAPA for incident {incident_id} is already running")
                states = group_states(await repo.list_revisions(report.rca_id))
                tasks = pending_tasks(causes, states)
                if not tasks:
                    raise CapaConflictError(f"CAPA for incident {incident_id} has nothing to write")
                run = await repo.insert_run(report.rca_id, uuid4())
                accepted = CapaRunAccepted(
                    incident_id=incident_id, rca_id=report.rca_id, run=_run(run)
                )
        except IntegrityError as exc:  # 다른 워커와 동시에 시작 (run_no UNIQUE)
            _raise_unless_unique(exc)
            raise CapaConflictError(f"CAPA for incident {incident_id} is already running") from exc
        self._spawn(incident_id, accepted.rca_id, accepted.run, tasks, request.model, person_id)
        return accepted

    def _spawn(
        self,
        incident_id: int,
        rca_id: int,
        run: CapaRun,
        tasks: list[CapaTask],
        model: AllModelEnum | None,
        person_id: int,
    ) -> None:
        self._runs.spawn(
            rca_id,
            self._execute(
                incident_id,
                rca_id,
                run_id=run.run_id,
                run_no=run.run_no,
                tasks=tasks,
                model=model,
                person_id=person_id,
            ),
        )

    async def _execute(
        self,
        incident_id: int,
        rca_id: int,
        *,
        run_id: UUID,
        run_no: int,
        tasks: list[CapaTask],
        model: AllModelEnum | None,
        person_id: int,
    ) -> None:
        bind_log_context(incident_id=incident_id, rca_id=rca_id)
        try:
            async with self._database.transaction() as session:
                rca = self._rca_repository(session)
                report = await rca.get_report(incident_id)
                causes = [
                    CapaCause(
                        cause_no=c.cause_no,
                        category_6m=c.category_6m,
                        cause_desc=c.cause_desc,
                        adoption_evidence=c.adoption_evidence,
                    )
                    for c in await rca.list_root_causes(rca_id)
                ]
                context = await self._context_service(session).build_context(incident_id)
            notes = (
                [t for t in (report.observed_problem, report.limitations) if t] if report else []
            )

            async def on_custom(event: Any) -> None:
                step = _step_from_event(event)
                if step is None:
                    return
                # 진행 기록 실패가 이미 끝난 안의 LLM 결과까지 버리게 하지 않는다.
                try:
                    async with self._database.transaction() as session:
                        await self._repository(session).append_step(run_id, step)
                except Exception:
                    logger.warning("capa step not saved", extra={"error_type": "step_write"})

            state = await self._agent_service.run_state(
                AGENT_ID,
                {CONTEXT_KEY: context, "causes": causes, "tasks": tasks, "notes": notes},
                end_user=EndUser(id=str(person_id), source="auth"),
                model=model,
                thread_id=f"capa:{rca_id}:{run_no}",
                run_id=run_id,
                on_custom=on_custom,
                max_concurrency=self._settings.CAPA_MAX_CONCURRENCY,
                agent_config={MAX_TOOL_CALLS_KEY: self._settings.CAPA_MAX_TOOL_CALLS_PER_ACTION},
            )
            result: CapaResult = state["result"]
            async with self._database.transaction() as session:
                # 잠금 순서: 발생보고서 → 실행 (start·_decide와 같다)
                incident = await self._rca_repository(session).lock_incident(incident_id)
                repo = self._repository(session)
                if not await repo.lock_running_run(run_id):
                    logger.warning("capa result discarded", extra={"reason": "run already ended"})
                    return
                status, steps = await self._save(repo, incident, rca_id, run_id, result)
                await repo.finish_run(run_id, status, steps)
        except asyncio.CancelledError:
            await self._finish_safely(run_id, "cancelled", "작성이 취소됨")
            raise
        except Exception as exc:
            logger.exception("capa run failed", extra={"error_type": type(exc).__name__})
            await self._finish_safely(run_id, "failed", "작성 중 오류로 멈춤")

    async def _save(
        self,
        repo: CapaRepository,
        incident: IncidentReport | None,
        rca_id: int,
        run_id: UUID,
        result: CapaResult,
    ) -> tuple[str, list[dict[str, Any]]]:
        """그래프 결과를 검토 대기 버전으로 저장한다 (발생보고서는 잠긴 상태).
        그새 더 쓸 필요가 없어진 안은 버린다."""
        if (
            incident is None
            or incident.status not in START_STATUSES
            or await repo.get_plan(rca_id) is not None
        ):
            # 쓰는 동안 발생보고서가 CAPA를 열 수 없는 상태가 됐거나 확정됐다.
            logger.warning("capa result discarded", extra={"reason": "incident closed"})
            return "cancelled", [
                {
                    "stage": 0,
                    "text": "CAPA 상태가 바뀌어 결과를 저장하지 않음",
                    "data": {"event": "cancelled"},
                }
            ]
        states = group_states(await repo.list_revisions(rca_id))
        saved = 0
        for item in result.items:
            state = states.get((item.cause_no, item.action_type, item.stage), StageState())
            if not _needs_content(item, state, states):
                continue
            fields, evidence = _item_fields(item)
            await repo.insert_revision(
                rca_id=rca_id,
                cause_no=item.cause_no,
                action_type=item.action_type,
                stage=item.stage,
                status=WAITING,
                revision=state.revision + 1,
                fields=fields,
                evidence=evidence,
                run_id=run_id,
            )
            saved += 1
        # 실시간 진행 단계가 유실돼도 저장된 안이 실패로 보이지 않게 결과로 닫는 단계를 남긴다.
        steps = [_result_step(i) for i in result.items]
        steps += [_result_step(f, f.reason) for f in result.failures]
        status = "failed" if result.failures and not result.items else "done"
        logger.info(
            "capa result saved",
            extra={"saved": saved, "failed": len(result.failures), "status": status},
        )
        return status, steps

    async def _finish_safely(self, run_id: UUID, status: str, text_: str) -> None:
        step = {"stage": 0, "text": text_, "data": {"event": status}}
        try:
            async with self._database.transaction() as session:
                await self._repository(session).finish_run(run_id, status, [step])
        except Exception:
            logger.exception("capa run status not saved", extra={"status": status})

    # ── 승인·반려 ────────────────────────────────────────────────────────────

    async def approve(
        self,
        incident_id: int,
        action_type: ActionType,
        cause_no: int,
        stage: Stage,
        request: ApproveRequest,
        person_id: int,
    ) -> ActionReview:
        """검토 대기 버전을 승인한다. 초안이면 승인된 조치로 평가 계획을 바로 쓰기 시작한다."""
        return await self._decide(
            incident_id, action_type, cause_no, stage, request, person_id,
            status=APPROVED, reason=None,
        )  # fmt: skip

    async def reject(
        self,
        incident_id: int,
        action_type: ActionType,
        cause_no: int,
        stage: Stage,
        request: RejectRequest,
        person_id: int,
    ) -> ActionReview:
        """검토 대기 버전을 반려한다. 반려 사유를 넣어 바로 다시 쓰기 시작한다 (새 버전)."""
        return await self._decide(
            incident_id, action_type, cause_no, stage, request, person_id,
            status=REJECTED, reason=request.reason,
        )  # fmt: skip

    async def _decide(
        self,
        incident_id: int,
        action_type: ActionType,
        cause_no: int,
        stage: Stage,
        request: ApproveRequest,
        person_id: int,
        *,
        status: str,
        reason: str | None,
    ) -> ActionReview:
        self._check_model(request.model)
        expected_revision = request.expected_revision
        follow_up: tuple[int, CapaRun, list[CapaTask]] | None = None
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                await self._require_editable(repo, incident, report)
                if cause_no not in {c.cause_no for c in causes}:
                    raise CapaNotFoundError(incident_id, f"cause {cause_no}")
                states = group_states(await repo.list_revisions(report.rca_id))
                state = states.get((cause_no, action_type, stage), StageState())
                if state.status != WAITING:
                    raise CapaConflictError(
                        f"{action_type} R{cause_no} {stage} is not waiting for review"
                    )
                if state.revision != expected_revision:
                    raise CapaConflictError(
                        f"{action_type} R{cause_no} {stage} is at v{state.revision}, "
                        f"not v{expected_revision}"
                    )
                await repo.insert_revision(
                    rca_id=report.rca_id,
                    cause_no=cause_no,
                    action_type=action_type,
                    stage=stage,
                    status=status,
                    revision=state.revision,
                    reason=reason,
                    reviewer_id=person_id,
                )
                states = group_states(await repo.list_revisions(report.rca_id))
                tasks = pending_tasks(causes, states, only=(cause_no, action_type))
                if tasks:
                    run = await repo.insert_run(report.rca_id, uuid4())
                    follow_up = (report.rca_id, _run(run), tasks)
        except IntegrityError as exc:  # 같은 순번을 다른 요청이 먼저 저장
            _raise_unless_unique(exc)
            raise CapaConflictError(
                f"{action_type} R{cause_no} {stage} was already decided"
            ) from exc
        if follow_up is not None:
            rca_id, run, tasks = follow_up
            self._spawn(incident_id, rca_id, run, tasks, request.model, person_id)
        logger.info(
            "capa decision",
            extra={"incident_id": incident_id, "decision": status, "stage": stage},
        )
        review = await self.get_review(incident_id)
        return next(
            a for a in review.actions if (a.cause_no, a.action_type) == (cause_no, action_type)
        )

    # ── 확정 ─────────────────────────────────────────────────────────────────

    async def finalize(
        self, incident_id: int, request: FinalizeRequest, person_id: int
    ) -> CapaPlanResponse:
        """모든 CA·PA가 두 단계 승인을 마쳤을 때 담당자·부서·기한·합격기준을 받아 확정한다."""
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                await self._require_editable(repo, incident, report)
                rca_id = report.rca_id

                wanted = {(c.cause_no, t) for c in causes for t in ACTION_TYPES}
                given = {(a.cause_no, a.action_type) for a in request.actions}
                if given != wanted:
                    raise CapaInputError(
                        "finalize needs every adopted cause × action type once; "
                        f"missing {sorted(wanted - given)}, unexpected {sorted(given - wanted)}"
                    )
                states = group_states(await repo.list_revisions(rca_id))
                not_ready = [
                    f"{a.action_type} R{a.cause_no} {stage}"
                    for a in request.actions
                    for stage in (DRAFT, PLAN)
                    if states.get((a.cause_no, a.action_type, stage), StageState()).status
                    != APPROVED
                ]
                if not_ready:
                    raise CapaConflictError(f"not approved yet: {not_ready}")
                known = await repo.existing_person_ids(
                    [a.assignee_id for a in request.actions] + [person_id]
                )
                unknown = sorted({a.assignee_id for a in request.actions} - known)
                if unknown:
                    raise CapaInputError(f"assignee not found: {unknown}")

                plan = await repo.insert_plan(
                    rca_id=rca_id,
                    capa_no=capa_number(report.rca_no),
                    plan_version=request.plan_version,
                    written_date=date.today(),
                    owner_id=person_id,
                )
                rows = []
                for a in request.actions:
                    draft = states[(a.cause_no, a.action_type, DRAFT)].content
                    evaluation = states[(a.cause_no, a.action_type, PLAN)].content
                    rows.append(
                        {
                            "action_type": a.action_type,
                            "cause_no": a.cause_no,
                            "rca_id": rca_id,
                            "risk_desc": draft.risk_desc,
                            "action_desc": draft.action_desc,
                            "scope": draft.scope,
                            "department": a.department,
                            "due_date": a.due_date,
                            "eval_metric": evaluation.eval_metric,
                            "eval_scope": evaluation.eval_scope,
                            "eval_period": evaluation.eval_period,
                            "acceptance_criteria": a.acceptance_criteria,
                            "assignee_id": a.assignee_id,
                        }
                    )
                await repo.insert_actions(rows)
                response = CapaPlanResponse(
                    capa_id=plan.capa_id,
                    capa_no=plan.capa_no,
                    plan_version=plan.plan_version,
                    written_date=plan.written_date,
                    owner_id=plan.owner_id,
                    action_count=len(rows),
                )
        except IntegrityError as exc:  # 다른 요청이 먼저 확정 (rca_id·capa_no UNIQUE)
            _raise_unless_unique(exc)
            raise CapaConflictError(
                f"CAPA for incident {incident_id} is already finalized"
            ) from exc
        logger.info(
            "capa finalized", extra={"incident_id": incident_id, "actions": response.action_count}
        )
        return response

    # ── 진행 ─────────────────────────────────────────────────────────────────

    async def get_progress(self, incident_id: int) -> CapaProgressResponse:
        _, _, progress = await self._read_progress(incident_id)
        return progress

    async def watch_progress(self, incident_id: int) -> AsyncIterator[CapaProgressResponse | None]:
        """진행 구독. 첫 스냅샷을 먼저 읽어 404를 스트림 시작 전에 낸다.

        DB에 저장된 진행 기록(`capa_agent_run`)만 본다. 첫 스냅샷, 이후 기록이 바뀔 때마다 전체
        스냅샷을 내고, 실행 중인 작성이 없어지면 마지막 스냅샷 뒤에 끝난다. `None`은 연결 유지 신호.
        구독이 끊겨도 작성(`capa_runs`)에는 영향이 없다.
        """
        rca_id, key, first = await self._read_progress(incident_id)
        return self._watch(rca_id, key, first)

    async def _read_progress(
        self, incident_id: int
    ) -> tuple[int, ProgressKey, CapaProgressResponse]:
        async with self._database.transaction() as session:
            _, report, _ = await self._load(session, incident_id, lock=False)
            repo = self._repository(session)
            await repo.expire_stale_runs(report.rca_id, self._settings.CAPA_RUN_TIMEOUT_SECONDS)
            key, progress = await self._snapshot(repo, incident_id, report.rca_id)
            return report.rca_id, key, progress

    async def _snapshot(
        self, repo: CapaRepository, incident_id: int, rca_id: int
    ) -> tuple[ProgressKey, CapaProgressResponse]:
        marker = await repo.progress_marker(rca_id)
        if marker is None:
            raise CapaNotFoundError(incident_id, "CAPA run")
        latest = await repo.get_latest_run(rca_id)
        running = await repo.list_running_runs(rca_id)
        key = (marker["statuses"], marker["n_steps"])
        progress = fold_progress(
            incident_id, rca_id, latest, running, latest_elapsed_sec=marker["latest_elapsed_sec"]
        )
        return key, progress

    async def _watch(
        self, rca_id: int, key: ProgressKey, first: CapaProgressResponse
    ) -> AsyncIterator[CapaProgressResponse | None]:
        yield first
        if not first.writing:
            return
        loop = asyncio.get_running_loop()
        opened = last_sent = loop.time()
        while loop.time() - opened < MAX_STREAM_SECONDS:
            await asyncio.sleep(self._settings.CAPA_PROGRESS_POLL_SECONDS)
            changed = await self._poll_progress(first.incident_id, rca_id, key)
            if changed is None:
                if loop.time() - last_sent >= HEARTBEAT_SECONDS:
                    last_sent = loop.time()
                    yield None
                continue
            key, progress = changed
            last_sent = loop.time()
            yield progress
            if not progress.writing:
                return

    async def _poll_progress(
        self, incident_id: int, rca_id: int, key: ProgressKey
    ) -> tuple[ProgressKey, CapaProgressResponse] | None:
        """표식이 바뀌었을 때만 실행을 읽어 접는다. 오래 걸린 실행은 먼저 failed로 정리한다."""
        async with self._database.transaction() as session:
            repo = self._repository(session)
            marker = await repo.progress_marker(rca_id)
            if marker is None:
                return None
            timeout = self._settings.CAPA_RUN_TIMEOUT_SECONDS
            if marker["running_sec"] > timeout:
                await repo.expire_stale_runs(rca_id, timeout)
                marker = await repo.progress_marker(rca_id)
            if (marker["statuses"], marker["n_steps"]) == key:
                return None
            return await self._snapshot(repo, incident_id, rca_id)

    # ── 조회 ─────────────────────────────────────────────────────────────────

    async def get_review(self, incident_id: int) -> CapaReviewResponse:
        async with self._database.transaction() as session:
            repo = self._repository(session)
            _, report, causes = await self._load(session, incident_id, lock=False)
            revisions = await repo.list_revisions(report.rca_id)
            run = await repo.get_latest_run(report.rca_id)
            plan = await repo.get_plan(report.rca_id)
            confirmed = {
                (a.cause_no, a.action_type) for a in await repo.list_actions(report.rca_id)
            }
        states = group_states(revisions)
        return CapaReviewResponse(
            incident_id=incident_id,
            rca_id=report.rca_id,
            run=_run(run) if run is not None else None,
            actions=[
                ActionReview(
                    action_type=t,
                    code=ACTION_CODES[t],
                    cause_no=c.cause_no,
                    cause_label=f"R{c.cause_no}",
                    category_6m=c.category_6m,
                    cause_desc=c.cause_desc,
                    draft=_stage_review(DRAFT, states.get((c.cause_no, t, DRAFT))),
                    plan=_stage_review(PLAN, states.get((c.cause_no, t, PLAN))),
                    confirmed=(c.cause_no, t) in confirmed,
                )
                for c in causes
                for t in ACTION_TYPES
            ],
            capa_no=plan.capa_no if plan is not None else None,
        )


# ── 변환 ─────────────────────────────────────────────────────────────────────


UNIQUE_VIOLATION = "23505"


def _raise_unless_unique(exc: IntegrityError) -> None:
    """동시 요청 충돌(UNIQUE)만 409로 바꾼다. FK·CHECK 위반은 예상 밖 오류라 그대로 올린다."""
    if getattr(exc.orig, "sqlstate", None) != UNIQUE_VIOLATION:
        raise exc


def capa_number(rca_no: str) -> str:
    """RCA 번호에서 만든다 (RCA 1건당 CAPA 1건). 예: RCA-2021-0102-850 → CAPA-2021-0102-850."""
    return f"CAPA-{rca_no.removeprefix('RCA-')}"[:50]


def _needs_content(
    item: CapaItemResult, state: StageState, states: dict[StageKey, StageState]
) -> bool:
    """이 안에 새 검토 대기 버전을 쓸 차례인가. 이미 검토 대기·승인이면 쓰지 않는다."""
    if not (state.last is None or state.status == REJECTED):
        return False
    if item.stage == PLAN:
        draft = states.get((item.cause_no, item.action_type, DRAFT), StageState())
        return draft.status == APPROVED
    return True


def _result_step(item: CapaItemResult | CapaFailure, reason: str | None = None) -> dict:
    """결과를 저장할 때 남기는 진행 단계 — 실시간 단계가 유실돼도 안의 상태가 맞게 한다."""
    label = f"R{item.cause_no} {item.action_type} {item.stage}"
    data: dict[str, Any] = {
        "event": "failed" if reason else "done",
        "cause_no": item.cause_no,
        "action_type": item.action_type,
        "task_stage": item.stage,
    }
    if not reason:
        data["ok"] = True
    return {"stage": 1, "text": f"{label}: {reason}" if reason else label, "data": data}


def _item_fields(item: CapaItemResult) -> tuple[dict[str, str | None], list[dict[str, Any]]]:
    content: ActionContent | PlanContent | None = item.action if item.stage == DRAFT else item.plan
    if content is None:  # 그래프가 stage에 맞는 칸을 채우지 않음
        raise ValueError(f"item for {item.stage} has no content")
    return content.model_dump(exclude={"evidence"}), [e.model_dump() for e in content.evidence]


def _revision_fields(row: CapaActionRevision) -> RevisionFields:
    return RevisionFields(
        **{k: getattr(row, k) for k in CONTENT_FIELDS},
        evidence=[EvidenceRef.model_validate(e) for e in row.evidence or []],
    )


def _stage_review(stage: Stage, state: StageState | None) -> StageReview:
    if state is None or state.last is None:
        return StageReview(stage=stage)
    content = state.content
    return StageReview(
        stage=stage,
        revision=state.revision,
        status=state.status,
        fields=_revision_fields(content) if content is not None else None,
        history=[
            RevisionEvent(
                seq=r.seq,
                revision=r.revision,
                status=r.status,
                reason=r.reason,
                fields=_revision_fields(r),
                run_id=r.run_id,
                reviewer_id=r.reviewer_id,
                recorded_at=r.recorded_at,
            )
            for r in state.rows
        ],
    )


def _run(run: CapaAgentRun, elapsed_sec: float | None = None) -> CapaRun:
    duration = None
    if run.finished_at is not None:
        duration = round((run.finished_at - run.started_at).total_seconds(), 1)
    return CapaRun(
        run_id=run.run_id,
        run_no=run.run_no,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_sec=duration,
        elapsed_sec=elapsed_sec,
    )


def fold_progress(
    incident_id: int,
    rca_id: int,
    latest: CapaAgentRun | None,
    running: Sequence[CapaAgentRun],
    *,
    latest_elapsed_sec: float,
) -> CapaProgressResponse:
    """실행 기록의 진행 단계(steps)를 안별 상태로 접는다. 결정적이고 DB·LLM을 모른다.

    대상은 실행 중인 실행들과 가장 최근 실행이다. 같은 안은 실행 순서대로 나중 기록이 이긴다.
    """
    if latest is None:
        raise CapaNotFoundError(incident_id, "CAPA run")
    runs = {r.run_id: r for r in (*running, latest)}
    states: dict[StageKey, str] = {}
    for run in sorted(runs.values(), key=lambda r: r.run_no):
        started: set[StageKey] = set()
        for step in run.steps or []:
            data = step.get("data") or {}
            event, cause_no = data.get("event"), data.get("cause_no")
            if cause_no is None or event not in ("start", "done", "failed"):
                continue
            key = (cause_no, data["action_type"], data["task_stage"])
            if event == "start":
                states[key] = "writing"
                started.add(key)
            elif event == "failed" or data.get("ok") is False:
                states[key] = "failed"
            else:
                states[key] = "done"
        if run.status != "running":
            # 끝난 실행에서 done 없이 남은 안은 취소·실패·만료로 멈춘 것이다.
            for key in started:
                if states.get(key) == "writing":
                    states[key] = "failed"
    tasks = [
        CapaTaskProgress(
            cause_no=cause_no,
            cause_label=f"R{cause_no}",
            action_type=action_type,
            code=ACTION_CODES[action_type],
            stage=stage,
            state=state,
        )
        for (cause_no, action_type, stage), state in sorted(
            states.items(), key=lambda kv: (kv[0][0], ACTION_TYPES.index(kv[0][1]), kv[0][2])
        )
    ]
    return CapaProgressResponse(
        incident_id=incident_id,
        rca_id=rca_id,
        writing=bool(running),
        running_runs=len(running),
        run=_run(latest, latest_elapsed_sec),
        tasks=tasks,
    )


def _step_from_event(event: Any) -> dict[str, Any] | None:
    """custom 스트림 이벤트(ChatMessage, content=[{type: agent_step, …}]) → steps 원소."""
    content = getattr(event, "content", None)
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return None
    step = {k: v for k, v in content[0].items() if k != "type"}
    return AgentStep.model_validate(step).model_dump(mode="json")
