"""CAPA Agent 흐름 진행·검토(승인·반려)·확정·유효성 평가.

보고서 관리(`app/services/report_workflow.py`)의 사건 상태를 따른다. 상태를 바꾸는 일은 보고서
서비스가 하고, 이 서비스는 그 승인 뒤에 자동으로 불린다 (`start_after_approval`).
모든 동작은 이 배치의 품질 담당자만 할 수 있다 (403).

```
[RCA 보고서 승인] → CAPA 보고서 작성 중 → (자동 시작)
안 하나(원인 × CA/PA) = 흐름 그래프 thread 하나 (app/agents/capa/graph.py)
  초안 → 검토 대기 ─ 승인 → 평가 계획 → 검토 대기 ─ 승인 → 조치 대기
                └ 반려(사유) → 다시 작성 (새 버전)
POST finalize → 모든 안이 초안·평가 계획 승인 → capa_plan + capa_action (= CAPA 보고서 초안)
[CAPA 보고서 승인] → CAPA 진행 중 (조치 완료로 가정) → (자동 시작)
  조치 대기 → 유효성 평가(조치 후 배치) → 검토 대기 ─ 승인 → 끝
  안 승인: capa_action 평가 결과·판정 + capa_eval_batch
  모든 안 승인: capa_effectiveness_review 초안 (종합 판정·근거 요약, 평가 의견은 사람이)
[유효성 평가 완료] → 완료보고서 작성 중 (보고서 서비스)
```
- 흐름이 어디까지 왔는지는 thread(checkpointer)가, 사람의 결정은 검토 이력이 정본이다.
  둘이 어긋나면(워커가 중간에 죽음) `start`가 `plan_flow`로 맞춘다.
- 사람의 결정은 `expected_revision`이 현재 검토 대기 버전과 같고 흐름이 그 버전에서 멈춰 있을 때만
  받는다. 같은 버전을 두 화면에서 처리하면 먼저 저장한 쪽만 반영되고 나머지는 409.
- 트랜잭션: 요청 단위 세션을 쓰지 않고 단계마다 `Database.transaction()`으로 짧게 연다.
  LLM이 도는 동안 트랜잭션을 열어 두지 않는다. 같은 발생보고서의 변경은 행 잠금으로 순서를 맞춘다.
- 조치 진행 상태(capa_action.status)는 쓰지 않는다. 알림도 만들지 않는다.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple
from uuid import UUID, uuid4

from langgraph.types import Command
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.capa.evaluation import MAX_EVAL_BATCHES
from app.agents.capa.nodes import ERROR_REASON, WRITING, initial_state, restore_state
from app.agents.capa.state import CONTEXT_KEY
from app.agents.capa.write import MAX_TOOL_CALLS_KEY
from app.core.config import Settings
from app.core.exceptions import (
    AppError,
    CapaConflictError,
    CapaInputError,
    CapaNotFoundError,
    IncidentNotFoundError,
)
from app.core.llm_models import AllModelEnum
from app.core.logging_config import bind_log_context
from app.db import Database
from app.models import CapaActionRevision, CapaAgentRun, IncidentReport, RcaReport, RcaRootCause
from app.repositories.capa_agent_repository import CapaAgentRepository
from app.repositories.incident_repository import IncidentRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.agent import EndUser
from app.schemas.auth import UserProfile
from app.schemas.capa_agent import (
    ACTION_CODES,
    ACTION_TYPES,
    DRAFT,
    EVAL,
    PLAN,
    STAGES,
    ActionContent,
    ActionType,
    CapaCause,
    CapaItemResult,
    EvalContent,
    FlowPause,
    PlanContent,
    ReviewAnswer,
    Stage,
    task_label,
    task_order,
)
from app.schemas.capa_review import (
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
from app.schemas.investigation import EvidenceRef
from app.services import report_workflow as wf
from app.services.agent_service import AgentService, ThreadState
from app.services.background import (
    RunManager,
    finish_safely,
    run_fields,
    step_saver,
    watch_snapshots,
)
from app.services.investigation_context_service import InvestigationContextService

logger = logging.getLogger(__name__)

AGENT_ID = "capa"
# 쓰는 동안 같은 안이 다른 실행에서 이미 검토 대기·승인됐다.
SKIPPED_REASON = "이미 검토 대기·승인된 안이 있어 저장하지 않음"
WRITING_STATUSES = (wf.CAPA_WRITING,)
"""초안·평가 계획 작성·결정, 확정을 받는 사건 상태 (RCA 보고서 승인 뒤, CAPA 보고서 승인 전)."""
EVAL_STATUSES = (wf.CAPA_RUNNING,)
"""유효성 평가 작성·결정을 받는 사건 상태 (CAPA 보고서 승인 = 조치 완료로 가정한 뒤)."""
START_STATUSES = WRITING_STATUSES + EVAL_STATUSES
WAITING, APPROVED, REJECTED = "검토 대기", "승인", "반려"

CONTENT_FIELDS = tuple(k for k in RevisionFields.model_fields if k != "evidence")
"""검토 이력의 내용 칸 (`capa_action_revision`의 같은 이름 열)."""

type RepositoryFactory = Callable[[AsyncSession], CapaAgentRepository]
type RcaRepositoryFactory = Callable[[AsyncSession], RcaRepository]
type ContextServiceFactory = Callable[[AsyncSession], InvestigationContextService]
type ProgressKey = tuple[str, int]
"""(실행 상태 목록, 진행 기록 수의 합). 진행 스냅샷이 바뀌었는지 판단한다."""
type StageKey = tuple[int, str, str]
"""(원인 번호, 조치 유형, 단계)"""


capa_runs = RunManager("capa")
"""CAPA 작성 태스크. 안마다 흐름이 따로 이어지므로 RCA당 여러 개일 수 있다."""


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


def thread_id_for(rca_id: int, cause_no: int, action_type: ActionType) -> str:
    """안 하나의 흐름 thread. 예: capa:3:1:CA."""
    return f"capa:{rca_id}:{cause_no}:{ACTION_CODES[action_type]}"


@dataclass(frozen=True)
class FlowTask:
    """실행 한 번에서 안 하나의 흐름에 할 일.

    - start: 새 흐름 (초안부터). `reset`이면 원인이 바뀐 옛 thread를 먼저 지운다
    - resume: 멈춘 곳에서 `answer`(승인·반려·재시도·조치 완료)로 이어 간다
    - continue: 실행 도중 실패한 thread를 마지막 checkpoint부터 이어 간다
    - record: 그래프는 이미 검토 대기로 멈춰 있고 검토 이력만 빠져 있다 (LLM 없음)
    - restore: thread가 없거나 이력과 달라 이력(정본)으로 흐름을 다시 세운다
      (`restore` = (state, as_node))
    """

    cause: CapaCause
    action_type: ActionType
    stage: str
    step: Literal["start", "resume", "continue", "record", "restore"]
    answer: ReviewAnswer | None = None
    reset: bool = False
    restore: tuple[dict[str, Any], str] | None = None

    @property
    def writes(self) -> bool:
        """LLM으로 안을 쓰는지 = 배치 컨텍스트가 필요한지. 아니면 흐름이 멈추거나 끝나기만 한다
        (이력만 남김, 검토 대기·조치 대기로 되돌림, 평가 계획 승인 → 조치 대기, 평가 승인 → 끝)."""
        if self.step == "record":
            return False
        if self.restore is not None:
            values, as_node = self.restore
            return as_node == "review" and values["status"] == WRITING
        if self.answer is not None and self.answer.decision == APPROVED:
            return self.stage == DRAFT
        return True


class FlowOutcome(NamedTuple):
    """실행 한 번에서 흐름 하나를 진행한 결과: 깨졌으면 사유, 그리고 지금 멈춘 곳(thread)."""

    task: FlowTask
    error: str | None
    thread: ThreadState


def plan_flow(
    cause: CapaCause,
    action_type: ActionType,
    thread: ThreadState,
    states: dict[StageKey, StageState],
    *,
    executed: bool,
) -> FlowTask | None:
    """흐름(thread)과 검토 이력(DB)을 보고 이 안에 지금 할 일을 정한다. 없으면 None.

    흐름이 어디까지 왔는지는 thread가, 사람의 결정은 검토 이력이 정본이다. 둘이 어긋난 경우
    (결정을 저장한 뒤 이어 가기 전에 멈춤, 멈춘 뒤 이력을 저장하기 전에 멈춤)를 여기서 맞춘다.
    `executed`: CAPA 보고서가 승인돼 조치 완료로 가정하는가 (조치 대기 → 유효성 평가).
    그때는 유효성 평가만 한다: 초안·평가 계획은 확정돼 더 쓰거나 결정할 수 없다.
    """
    task = _plan_flow(cause, action_type, thread, states, executed=executed)
    if executed and task is not None and task.stage != EVAL:
        return None
    return task


def _plan_flow(
    cause: CapaCause,
    action_type: ActionType,
    thread: ThreadState,
    states: dict[StageKey, StageState],
    *,
    executed: bool,
) -> FlowTask | None:
    values = thread.values
    if not values or values.get("cause") != cause.model_dump(mode="json"):
        # 이력이 있으면 새로 쓰지 않는다: 사람이 본 버전과 다른 안이 같은 번호로 생긴다
        restored = _restore_task(cause, action_type, states, reset=bool(values), executed=executed)
        return restored or FlowTask(cause, action_type, DRAFT, "start", reset=bool(values))
    if not thread.interrupts:
        if thread.next:  # 멈추지도 끝나지도 않음 = 실행 도중 실패
            return FlowTask(cause, action_type, values["stage"], "continue")
        return None  # 흐름 완료
    pause = _pause(thread)
    if pause.kind == "retry":
        return FlowTask(cause, action_type, pause.stage, "resume", ReviewAnswer(decision="재시도"))
    if pause.kind == "execution":  # 확정 전이면 그대로 기다린다
        if not executed:
            return None
        return FlowTask(cause, action_type, EVAL, "resume", ReviewAnswer(decision="조치 완료"))
    state = states.get((cause.cause_no, action_type, pause.stage), StageState())
    if state.revision < (pause.revision or 0):
        return FlowTask(cause, action_type, pause.stage, "record")
    if state.revision > (pause.revision or 0) or not _same_content(pause, state.content):
        # 흐름이 이력보다 뒤처졌거나 같은 버전의 내용이 다르다 → 이력으로 다시 세운다
        return _restore_task(cause, action_type, states, reset=True, executed=executed)
    if executed and pause.stage == PLAN and state.status == APPROVED:
        # 평가 계획 승인을 흐름에 넘기기 전에 CAPA 보고서가 승인됐다. 승인으로 이으면 조치 대기에서
        # 다시 멈추므로, 이력으로 다시 세워 바로 유효성 평가를 쓴다
        return _restore_task(cause, action_type, states, reset=True, executed=True)
    if state.revision == pause.revision and state.status in (APPROVED, REJECTED):
        answer = ReviewAnswer(
            decision=state.status, revision=pause.revision, reason=state.last.reason
        )
        return FlowTask(cause, action_type, pause.stage, "resume", answer)
    return None  # 사람의 검토를 기다리는 중


def _restore_task(
    cause: CapaCause,
    action_type: ActionType,
    states: dict[StageKey, StageState],
    *,
    reset: bool,
    executed: bool,
) -> FlowTask | None:
    """검토 이력으로 흐름을 다시 세우는 일. 이 안의 이력이 없으면 None."""
    revisions: dict[str, int] = {}
    approved: dict[str, CapaItemResult] = {}
    pending: CapaItemResult | None = None
    rejected_reason: str | None = None
    stage: Stage = DRAFT
    for stage in STAGES:
        state = states.get((cause.cause_no, action_type, stage))
        if state is None or state.content is None:
            break  # 아직 쓰지 않은 단계
        revisions[stage] = state.revision
        item = _history_item(cause.cause_no, action_type, stage, state.content)
        if state.status == APPROVED:
            approved[stage] = item
            continue
        pending = item
        if state.status == REJECTED:
            rejected_reason = state.last.reason or ""
        break
    if not revisions:
        return None
    values, as_node = restore_state(
        cause, action_type, revisions=revisions, approved=approved,
        pending=pending, rejected_reason=rejected_reason, executed=executed,
    )  # fmt: skip
    return FlowTask(cause, action_type, stage, "restore", reset=reset, restore=(values, as_node))


def _history_item(
    cause_no: int, action_type: ActionType, stage: Stage, row: CapaActionRevision
) -> CapaItemResult:
    """검토 대기 행 → 흐름 state의 안."""
    field, model = HISTORY_CONTENT[stage]
    content = model.model_validate(_revision_fields(row).model_dump())
    return CapaItemResult(
        cause_no=cause_no, action_type=action_type, stage=stage, **{field: content}
    )


HISTORY_CONTENT: dict[str, tuple[str, type[ActionContent | PlanContent | EvalContent]]] = {
    DRAFT: ("action", ActionContent),
    PLAN: ("plan", PlanContent),
    EVAL: ("evaluation", EvalContent),
}
"""단계 → (`CapaItemResult` 칸, 내용 모델)."""


def _same_content(pause: FlowPause, row: CapaActionRevision | None) -> bool:
    """흐름이 멈춘 안과 이력의 검토 대기 행이 같은 내용인지 (사람이 본 것 = 흐름이 이어 갈 것)."""
    if row is None:
        return False
    fields, _ = _item_fields(pause)
    return all(getattr(row, k) == v for k, v in fields.items())


def _pause(thread: ThreadState) -> FlowPause | None:
    """흐름이 사람을 기다리며 멈춘 곳. 멈춰 있지 않으면 None."""
    return FlowPause.model_validate(thread.interrupts[0]) if thread.interrupts else None


def _cause(row: RcaRootCause) -> CapaCause:
    return CapaCause(
        cause_no=row.cause_no,
        category_6m=row.category_6m,
        cause_desc=row.cause_desc,
        adoption_evidence=row.adoption_evidence,
    )


class CapaAgentService:
    def __init__(
        self,
        database: Database,
        agent_service: AgentService,
        settings: Settings,
        *,
        repository_factory: RepositoryFactory,
        rca_repository_factory: RcaRepositoryFactory,
        context_service_factory: ContextServiceFactory,
        runs: RunManager = capa_runs,
    ) -> None:
        self._database = database
        self._agent_service = agent_service
        self._settings = settings
        self._repository = repository_factory
        self._rca_repository = rca_repository_factory
        self._context_service = context_service_factory
        self._runs = runs

    # ── 공통 ─────────────────────────────────────────────────────────────────

    async def _load(
        self, session: AsyncSession, incident_id: int, *, lock: bool
    ) -> tuple[IncidentReport, RcaReport, list[RcaRootCause]]:
        """발생보고서(잠금) + RCA 보고서 + 채택 근본원인. CAPA를 열 수 있는 상태인지도 본다."""
        rca = self._rca_repository(session)
        incidents = IncidentRepository(session)
        incident = await (incidents.lock(incident_id) if lock else incidents.get(incident_id))
        if incident is None:
            raise IncidentNotFoundError(incident_id)
        report = await rca.get_report(incident_id)
        if report is None:
            raise CapaNotFoundError(incident_id, "RCA report")
        return incident, report, await rca.list_root_causes(report.rca_id)

    @staticmethod
    def _require(incident: IncidentReport, profile: UserProfile, statuses: tuple[str, ...]) -> None:
        """이 배치의 품질 담당자(403)가 허용된 상태(409)에서만 한다. 보고서 화면과 같은 규칙."""
        wf.require_assignee(
            profile, wf.ROLE_QA, engineer_id=incident.engineer_id, qa_id=incident.qa_id
        )
        if incident.status not in statuses:
            raise CapaConflictError(
                f"Incident {incident.incident_id} is '{incident.status}'; "
                f"this CAPA step works only in {list(statuses)}"
            )

    # ── 시작 ─────────────────────────────────────────────────────────────────

    async def start(
        self, incident_id: int, request: CapaStartRequest, profile: UserProfile
    ) -> CapaRunAccepted:
        """할 일이 남은 안의 흐름을 백그라운드로 진행한다: 새 안은 초안부터, 작성에 실패해 멈춘
        안은 다시 쓰고, CAPA 보고서 승인 뒤(`CAPA 진행 중`, 조치 완료 가정) 조치 대기인 안은
        유효성 평가를 쓰고, 어긋난 흐름·이력은 맞춘다 (`plan_flow`). 할 일이 없으면 409.
        RCA 보고서 승인·CAPA 보고서 승인 뒤 자동으로 불린다."""
        person_id = profile.person_id
        self._agent_service.check_runnable(AGENT_ID, request.model)
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                self._require(incident, profile, START_STATUSES)
                executed = incident.status in EVAL_STATUSES
                if not causes:
                    raise CapaInputError(
                        f"RCA for incident {incident_id} has no adopted root cause"
                    )
                await repo.expire_stale_runs(report.rca_id, self._settings.CAPA_RUN_TIMEOUT_SECONDS)
                if await repo.get_running_run(report.rca_id) is not None:
                    raise CapaConflictError(f"CAPA for incident {incident_id} is already running")
                states = group_states(await repo.list_revisions(report.rca_id))
                keys = [(_cause(row), t) for row in causes for t in ACTION_TYPES]
                threads = await asyncio.gather(
                    *(self._flow(report.rca_id, c.cause_no, t) for c, t in keys)
                )
                planned = (
                    plan_flow(c, t, thread, states, executed=executed)
                    for (c, t), thread in zip(keys, threads, strict=True)
                )
                tasks = [task for task in planned if task is not None]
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

    async def start_after_approval(
        self, incident_id: int, profile: UserProfile
    ) -> tuple[CapaRunAccepted | None, str | None]:
        """보고서 승인이 커밋된 뒤 자동 시작 (RCA 보고서 승인 → 초안, CAPA 보고서 승인 → 유효성
        평가). 승인은 이미 커밋됐으므로 실패해도 예외를 올리지 않고 사유를 돌려준다
        (`POST /capa/{incident_id}/agent`로 다시 시작)."""
        try:
            return await self.start(incident_id, CapaStartRequest(), profile), None
        except AppError as exc:
            logger.warning(
                "capa auto start failed",
                extra={"incident_id": incident_id, "error_type": type(exc).__name__},
            )
            return None, str(exc)

    def _spawn(
        self,
        incident_id: int,
        rca_id: int,
        run: CapaRun,
        tasks: list[FlowTask],
        model: AllModelEnum | None,
        person_id: int,
    ) -> None:
        self._runs.spawn(
            rca_id,
            self._execute(
                incident_id,
                rca_id,
                run_id=run.run_id,
                tasks=tasks,
                model=model,
                end_user=EndUser(id=str(person_id), source="auth"),
            ),  # fmt: skip
        )

    async def _execute(
        self,
        incident_id: int,
        rca_id: int,
        *,
        run_id: UUID,
        tasks: list[FlowTask],
        model: AllModelEnum | None,
        end_user: EndUser,
    ) -> None:
        """안마다 흐름을 다음 멈춤(검토 대기·재시도 대기·조치 대기)이나 끝까지 진행하고, 멈춘 곳을
        검토 이력에 남긴다. 안끼리는 `CAPA_MAX_CONCURRENCY`개씩 동시에."""
        bind_log_context(incident_id=incident_id, rca_id=rca_id)
        try:
            update: dict[str, Any] = {}
            if any(t.writes for t in tasks):
                async with self._database.transaction() as session:
                    report = await self._rca_repository(session).get_report(incident_id)
                    if report is None:  # start가 확인한 뒤 지워졌다
                        raise CapaNotFoundError(incident_id, "RCA report")
                    contexts = self._context_service(session)
                    # 유효성 평가: 일탈 배치 다음 배치를 조치 후 배치로 보고 표에도 넣는다
                    after: list[dict[str, Any]] = []
                    if any(t.writes and t.stage == EVAL for t in tasks):
                        after = [
                            _eval_batch_row(r)
                            for r in await contexts.list_next_batches(
                                incident_id, limit=MAX_EVAL_BATCHES
                            )
                        ]
                    context = await contexts.build_context(
                        incident_id, include_order_ids=[r["order_id"] for r in after]
                    )
                notes = [t for t in (report.observed_problem, report.limitations) if t]
                update = {CONTEXT_KEY: context, "notes": notes, "eval_batches": after}

            on_custom = step_saver(self._database, self._repository, run_id)
            limit = asyncio.Semaphore(self._settings.CAPA_MAX_CONCURRENCY)

            async def advance(task: FlowTask) -> FlowOutcome:
                """흐름 하나를 진행하고 멈춘 곳을 읽는다. 실행이 깨지면 사유(정해진 문구)를 단다."""
                error: str | None = None
                if task.step != "record":
                    async with limit:
                        try:
                            await self._advance(rca_id, task, update, model, end_user, on_custom)
                        except Exception as exc:
                            logger.warning(
                                "capa flow failed",
                                extra={
                                    "cause_no": task.cause.cause_no,
                                    "action_type": task.action_type,
                                    "error_type": type(exc).__name__,
                                },
                            )
                            error = ERROR_REASON
                thread = await self._flow(rca_id, task.cause.cause_no, task.action_type)
                return FlowOutcome(task, error, thread)

            # 안 여러 개의 멈춘 곳은 잠금 전에 읽는다 (잠금 동안 checkpointer를 N번 기다리지 않게).
            # 저장할 때 이력과 다시 맞춰 보므로(_save) 그 사이에 바뀌어도 안전하다.
            outcomes = await asyncio.gather(*(advance(t) for t in tasks))
            async with self._database.transaction() as session:
                # 잠금 순서: 발생보고서 → 실행 (start·_decide와 같다)
                incident = await IncidentRepository(session).lock(incident_id)
                repo = self._repository(session)
                if not await repo.lock_running_run(run_id):
                    logger.warning("capa result discarded", extra={"reason": "run already ended"})
                    return
                status, steps = await self._save(repo, incident, rca_id, run_id, outcomes)
                await repo.finish_run(run_id, status, steps)
        except asyncio.CancelledError:
            await self._finish_safely(run_id, "cancelled", "작성이 취소됨")
            raise
        except Exception as exc:
            logger.exception("capa run failed", extra={"error_type": type(exc).__name__})
            await self._finish_safely(run_id, "failed", "작성 중 오류로 멈춤")

    async def _advance(
        self,
        rca_id: int,
        task: FlowTask,
        update: dict[str, Any],
        model: AllModelEnum | None,
        end_user: EndUser,
        on_custom: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None:
        """흐름 하나를 다음 멈춤이나 끝까지. `update`는 쓰는 동안만 필요한 컨텍스트·notes."""
        thread_id = thread_id_for(rca_id, task.cause.cause_no, task.action_type)
        if task.reset:
            await self._agent_service.delete_thread(AGENT_ID, thread_id)
        flow_input: dict[str, Any] | Command | None
        if task.restore is not None:
            values, as_node = task.restore
            await self._agent_service.put_thread(AGENT_ID, thread_id, values, as_node=as_node)
            # 쓰지 않으면 컨텍스트를 넣지 않는다 (write가 비우지 않아 checkpoint에 남는다)
            flow_input = Command(update=update) if task.writes else None
        elif task.step == "start":
            flow_input = {**initial_state(task.cause, task.action_type), **update}
        elif task.step == "resume":
            # 쓰지 않는 결정(평가 계획·평가 승인)에는 컨텍스트를 넣지 않는다 (write가 비우지 않는다)
            answer = task.answer.model_dump() if task.answer else None
            flow_input = Command(resume=answer, update=(update if task.writes else None) or None)
        else:
            flow_input = Command(update=update)
        await self._agent_service.run_state(
            AGENT_ID,
            flow_input,
            end_user=end_user,
            model=model,
            thread_id=thread_id,
            on_custom=on_custom,
            agent_config={MAX_TOOL_CALLS_KEY: self._settings.CAPA_MAX_TOOL_CALLS_PER_ACTION},
            # 멈출 때(검토·재시도 대기)나 끝날 때만 저장한다. 실패한 실행은 실패 지점 state가
            # 남아 다음 start가 이어 간다 (continue).
            durability="exit",
        )

    async def _save(
        self,
        repo: CapaAgentRepository,
        incident: IncidentReport | None,
        rca_id: int,
        run_id: UUID,
        outcomes: Sequence[FlowOutcome],
    ) -> tuple[str, list[dict[str, Any]]]:
        """흐름이 멈춘 곳을 검토 이력에 남긴다 (발생보고서는 잠긴 상태).

        검토 대기로 멈춘 안 → 검토 대기 버전 저장. 조치 대기로 멈춘 안 → 저장할 것 없음.
        재시도 대기로 멈췄거나 실행이 깨진 안 → 실패 단계.
        """
        if incident is None or incident.status not in START_STATUSES:
            # 쓰는 동안 발생보고서가 CAPA를 열 수 없는 상태가 됐다. 흐름은 검토 대기로
            # 멈춰 있으므로 다음 start가 이력만 맞춘다 (record).
            logger.warning("capa result discarded", extra={"reason": "incident closed"})
            return "cancelled", [
                {
                    "stage": 0,
                    "text": "CAPA 상태가 바뀌어 결과를 저장하지 않음",
                    "data": {"event": "cancelled"},
                }
            ]
        states = group_states(await repo.list_revisions(rca_id))
        # 확정 뒤에는 유효성 평가만 받는다 (확정된 초안·평가 계획은 바꾸지 않는다)
        finalized = await repo.get_plan(incident.incident_id) is not None
        saved = finished = failed = 0
        steps: list[dict[str, Any]] = []
        for task, error, thread in outcomes:
            cause_no, action_type = task.cause.cause_no, task.action_type
            pause = _pause(thread)
            if error is None and pause is not None and pause.kind == "execution":
                finished += 1  # 평가 계획까지 승인, 확정(조치 완료 가정)을 기다린다
            elif error is None and pause is not None and pause.kind == "review":
                state = states.get((cause_no, action_type, pause.stage), StageState())
                if state.revision == pause.revision and _same_content(pause, state.content):
                    finished += 1  # 이력에 이미 있는 검토 대기 (이력으로 다시 세운 흐름)
                    continue
                if state.revision >= (pause.revision or 0) or (finalized and pause.stage != EVAL):
                    steps.append(_result_step(cause_no, action_type, pause.stage, SKIPPED_REASON))
                    continue
                fields, evidence = _item_fields(pause)
                await repo.insert_revision(
                    rca_id=rca_id,
                    cause_no=cause_no,
                    action_type=action_type,
                    stage=pause.stage,
                    status=WAITING,
                    revision=pause.revision,
                    fields=fields,
                    evidence=evidence,
                    run_id=run_id,
                )
                saved += 1
                steps.append(_result_step(cause_no, action_type, pause.stage))
            elif error is None and pause is None and not thread.next:
                finished += 1  # 흐름이 끝났다 (유효성 평가 승인)
            else:
                failed += 1
                stage = pause.stage if pause is not None else task.stage
                reason = error or (pause.reason if pause is not None else None) or ERROR_REASON
                steps.append(_result_step(cause_no, action_type, stage, reason))
        if saved or finished:
            status = "done"
        else:
            status = "failed" if failed else "cancelled"
        logger.info(
            "capa result saved",
            extra={"saved": saved, "failed": failed, "finished": finished, "status": status},
        )
        return status, steps

    async def _flow(self, rca_id: int, cause_no: int, action_type: ActionType) -> ThreadState:
        return await self._agent_service.get_thread(
            AGENT_ID, thread_id_for(rca_id, cause_no, action_type)
        )

    async def _finish_safely(self, run_id: UUID, status: str, text: str) -> None:
        await finish_safely(self._database, self._repository, run_id, status, text)

    # ── 승인·반려 ────────────────────────────────────────────────────────────

    async def approve(
        self,
        incident_id: int,
        action_type: ActionType,
        cause_no: int,
        stage: Stage,
        request: ApproveRequest,
        profile: UserProfile,
    ) -> ActionReview:
        """검토 대기 버전을 승인한다. 초안이면 같은 흐름이 이어서 평가 계획을 쓰고, 평가 계획이면
        조치 대기(확정을 기다림), 유효성 평가면 평가 결과를 확정 조치에 쓰고 흐름이 끝난다."""
        return await self._decide(
            incident_id, action_type, cause_no, stage, request, profile,
            status=APPROVED, reason=None,
        )  # fmt: skip

    async def reject(
        self,
        incident_id: int,
        action_type: ActionType,
        cause_no: int,
        stage: Stage,
        request: RejectRequest,
        profile: UserProfile,
    ) -> ActionReview:
        """검토 대기 버전을 반려한다. 같은 흐름이 반려 사유를 넣어 다시 쓴다 (새 버전)."""
        return await self._decide(
            incident_id, action_type, cause_no, stage, request, profile,
            status=REJECTED, reason=request.reason,
        )  # fmt: skip

    async def _decide(
        self,
        incident_id: int,
        action_type: ActionType,
        cause_no: int,
        stage: Stage,
        request: ApproveRequest,
        profile: UserProfile,
        *,
        status: str,
        reason: str | None,
    ) -> ActionReview:
        """결정을 검토 이력에 남기고, 그 안의 흐름(검토 대기로 멈춘 thread)을 결정으로 이어 간다.

        다시 써야 하면(초안 승인 → 평가 계획, 반려 → 재작성) 백그라운드 실행으로, 평가 계획 승인
        (→ 조치 대기)·유효성 평가 승인(→ 끝)은 LLM 없이 커밋 뒤 바로 이어 간다. 유효성 평가 승인은
        같은 트랜잭션에서 `capa_action` 평가 결과와 `capa_eval_batch`를 쓴다. 흐름이 멈춘 안이
        이력의 검토 대기 내용과 다르면 409 (사람이 보지 않은 안을 승인하지 않게).
        """
        self._agent_service.check_runnable(AGENT_ID, request.model)
        person_id = profile.person_id
        expected_revision = request.expected_revision
        end_user = EndUser(id=str(person_id), source="auth")
        follow_up: tuple[int, CapaRun, FlowTask] | None = None
        finish: tuple[int, FlowTask] | None = None
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                allowed = EVAL_STATUSES if stage == EVAL else WRITING_STATUSES
                self._require(incident, profile, allowed)
                finalized = await repo.get_plan(incident_id) is not None
                row = next((c for c in causes if c.cause_no == cause_no), None)
                if row is None:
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
                # 잠금 안에서 읽는다: 멈춘 곳과 이력을 같은 시점에 봐야 결정이 흐름과
                # 어긋나지 않는다. checkpoint 1번이라 잠금은 짧다 (_execute는 N개라 밖에서).
                pause = _pause(await self._flow(report.rca_id, cause_no, action_type))
                if pause is None or (pause.kind, pause.stage, pause.revision) != (
                    "review", stage, expected_revision,
                ):  # fmt: skip
                    raise CapaConflictError(
                        f"{action_type} R{cause_no} {stage} v{expected_revision} "
                        "is not waiting in the CAPA flow"
                    )
                if not _same_content(pause, state.content):
                    # 흐름이 이어 갈 안이 사람이 본 버전과 다르다. start가 이력으로 다시 세운다
                    raise CapaConflictError(
                        f"{action_type} R{cause_no} {stage} v{expected_revision} "
                        "differs from the CAPA flow; start again to restore it"
                    )
                decision = await repo.insert_revision(
                    rca_id=report.rca_id,
                    cause_no=cause_no,
                    action_type=action_type,
                    stage=stage,
                    status=status,
                    revision=state.revision,
                    reason=reason,
                    reviewer_id=person_id,
                )
                if stage == EVAL and status == APPROVED:
                    evaluation = state.content
                    await repo.save_evaluation(
                        rca_id=report.rca_id,
                        cause_no=cause_no,
                        action_type=action_type,
                        eval_result=evaluation.eval_result,
                        effectiveness=evaluation.effectiveness,
                        judgment_basis=evaluation.judgment_basis,
                        batches=[(b["step_no"], b["order_id"]) for b in evaluation.eval_batches],
                    )
                task = FlowTask(
                    _cause(row), action_type, stage, "resume",
                    ReviewAnswer(decision=status, revision=expected_revision, reason=reason),
                )  # fmt: skip
                if task.writes:
                    run = await repo.insert_run(report.rca_id, uuid4())
                    follow_up = (report.rca_id, _run(run), task)
                else:
                    finish = (report.rca_id, task)
                # 방금 저장한 결정을 붙인다 (다시 조회하지 않는다). 확정은 모든 안을 한 번에 한다.
                states[(cause_no, action_type, stage)] = StageState((*state.rows, decision))
                review = _action_review(row, action_type, states, confirmed=finalized)
                if stage == EVAL and status == APPROVED:
                    await _draft_effectiveness_review(repo, incident_id, causes, states)
        except IntegrityError as exc:  # 같은 순번을 다른 요청이 먼저 저장
            _raise_unless_unique(exc)
            raise CapaConflictError(
                f"{action_type} R{cause_no} {stage} was already decided"
            ) from exc
        if follow_up is not None:
            rca_id, run, task = follow_up
            self._spawn(incident_id, rca_id, run, [task], request.model, person_id)
        if finish is not None:
            # 평가 계획·유효성 평가 승인: 결정을 커밋한 뒤 LLM 없이 흐름을 조치 대기·끝으로 옮긴다.
            # 실패해도 결정은 이력에 남고 다음 start가 (검토 대기 + 이력에 승인) → resume으로
            # 잇는다.
            rca_id, task = finish
            try:
                await self._advance(rca_id, task, {}, request.model, end_user)
            except Exception as exc:
                logger.warning("capa flow not finished", extra={"error_type": type(exc).__name__})
        logger.info(
            "capa decision",
            extra={"incident_id": incident_id, "decision": status, "stage": stage},
        )
        return review

    # ── 확정 ─────────────────────────────────────────────────────────────────

    async def finalize(
        self, incident_id: int, request: FinalizeRequest, profile: UserProfile
    ) -> CapaPlanResponse:
        """모든 CA·PA가 초안·평가 계획 승인을 마쳤을 때 담당자·부서·기한·합격기준을 받아
        capa_plan + capa_action(= CAPA 보고서 초안)을 만든다.

        보고서 화면(`GET/PATCH /capa/{incident_id}`)에서 고친 뒤 CAPA 보고서를 승인하면
        `CAPA 진행 중`이 되고, 조치 완료로 가정해 유효성 평가가 시작된다 (흐름의 조치 대기 → 평가).
        조치 진행 상태(capa_action.status)는 쓰지 않는다 (실제 수행 기록은 DB에 따로 남는다).
        """
        person_id = profile.person_id
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                self._require(incident, profile, WRITING_STATUSES)
                rca_id = report.rca_id
                if await repo.get_plan(incident_id) is not None:
                    raise CapaConflictError(f"CAPA for incident {incident_id} is already finalized")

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
                known = await IncidentRepository(session).existing_people(
                    [a.assignee_id for a in request.actions] + [person_id]
                )
                unknown = sorted({a.assignee_id for a in request.actions} - known)
                if unknown:
                    raise CapaInputError(f"assignee not found: {unknown}")

                plan = await repo.insert_plan(
                    rca_id=rca_id,
                    capa_no=capa_number(report.rca_no),
                    plan_version=request.plan_version,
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
        except IntegrityError as exc:  # 다른 요청이 먼저 확정 (rca_id UNIQUE) 또는 번호 충돌
            _raise_unless_unique(exc)
            if _constraint(exc) == "capa_plan_capa_no_key":
                raise CapaConflictError(
                    f"CAPA number {capa_number(report.rca_no)} is already used by another plan"
                ) from exc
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
        return watch_snapshots(
            key,
            first,
            lambda k: self._poll_progress(incident_id, rca_id, k),
            interval=self._settings.CAPA_PROGRESS_POLL_SECONDS,
            active=lambda p: p.writing,
        )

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
        self, repo: CapaAgentRepository, incident_id: int, rca_id: int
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

    async def _poll_progress(
        self, incident_id: int, rca_id: int, key: ProgressKey
    ) -> tuple[ProgressKey, CapaProgressResponse] | None:
        """표식이 바뀌었을 때만 실행을 읽어 접는다. 오래 멈춘 실행은 먼저 failed로 정리한다."""
        async with self._database.transaction() as session:
            repo = self._repository(session)
            marker = await repo.progress_marker(rca_id)
            if marker is None:
                return None
            timeout = self._settings.CAPA_RUN_TIMEOUT_SECONDS
            if marker["idle_sec"] > timeout:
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
            plan = await repo.get_plan(incident_id)
            confirmed = {
                (r["action"].cause_no, r["action"].action_type)
                for r in await repo.list_actions(report.rca_id)
            }
        states = group_states(revisions)
        return CapaReviewResponse(
            incident_id=incident_id,
            rca_id=report.rca_id,
            run=_run(run) if run is not None else None,
            actions=[
                _action_review(c, t, states, confirmed=(c.cause_no, t) in confirmed)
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


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def overall_judgment(effectiveness: Sequence[str]) -> str:
    """안별 판정 → 유효성 평가 보고서 종합 판정 (capa_effectiveness_review.overall_judgment)."""
    if all(e == "유효" for e in effectiveness):
        return "효과적"
    return "미흡" if "미흡" in effectiveness else "추가 관찰"


async def _draft_effectiveness_review(
    reports: CapaAgentRepository,
    incident_id: int,
    causes: Sequence[RcaRootCause],
    states: dict[StageKey, StageState],
) -> None:
    """모든 안의 유효성 평가가 승인되면 보고서 단위 평가(`capa_effectiveness_review`) 초안을
    채운다. 품질 담당자가 이미 쓴 칸과 완료된 평가는 건드리지 않고, 평가 의견은 사람이 쓴다."""
    keys = [(c.cause_no, t) for c in causes for t in ACTION_TYPES]
    approved = [states.get((n, t, EVAL), StageState()) for n, t in keys]
    if any(s.status != APPROVED for s in approved):
        return
    plan = await reports.get_plan(incident_id)
    if plan is None:  # 평가는 확정 뒤에만 승인된다
        return
    current = await reports.get_review(plan.capa_id)
    review = current["review"] if current else None
    if review is not None and review.approved_at is not None:
        return
    contents = [s.content for s in approved]
    draft = {
        "evidence_summary": "\n".join(
            f"{wf.action_code(t, n)} {c.effectiveness}: {c.judgment_basis}"
            for (n, t), c in zip(keys, contents, strict=True)
        ),
        "overall_judgment": overall_judgment([c.effectiveness for c in contents]),
    }
    values = {k: v for k, v in draft.items() if getattr(review, k, None) is None}
    if values:
        await reports.upsert_review(plan.capa_id, values)


def _eval_batch_row(row: dict[str, Any]) -> dict[str, Any]:
    """조치 후 배치 조회 행 → 흐름 state 값 (checkpoint에 남으므로 JSON 값만)."""
    limit = row["yield_lower_limit"]
    return {
        "order_id": row["order_id"],
        "step_no": row["step_no"],
        "batch_no": row["batch_no"],
        "yield_pct": float(row["yield_pct"]),
        "yield_lower_limit": float(limit) if limit is not None else None,
    }


def capa_number(rca_no: str) -> str:
    """RCA 번호에서 만든다 (RCA 1건당 CAPA 1건). 예: RCA-2021-0102-850 → CAPA-2021-0102-850."""
    return f"CAPA-{rca_no.removeprefix('RCA-')}"[:50]


def _result_step(
    cause_no: int, action_type: str, stage: str, reason: str | None = None
) -> dict[str, Any]:
    """결과를 저장할 때 남기는 진행 단계 — 실시간 단계가 유실돼도 안의 상태가 맞게 한다."""
    label = task_label(cause_no, action_type, stage)
    data: dict[str, Any] = {
        "event": "failed" if reason else "done",
        "cause_no": cause_no,
        "action_type": action_type,
        "task_stage": stage,
    }
    if not reason:
        data["ok"] = True
        data["saved"] = True  # 검토 대기로 저장됨 (실시간 done은 작성만 끝난 것)
    return {"stage": 1, "text": f"{label}: {reason}" if reason else label, "data": data}


def _item_fields(pause: FlowPause) -> tuple[dict[str, str | None], list[dict[str, Any]]]:
    content = pause.content.content() if pause.content is not None else None
    if content is None:  # 그래프가 stage에 맞는 칸을 채우지 않음
        raise ValueError(f"review pause for {pause.stage} has no content")
    return content.model_dump(exclude={"evidence"}), [e.model_dump() for e in content.evidence]


def _revision_fields(row: CapaActionRevision) -> RevisionFields:
    return RevisionFields(
        **{k: getattr(row, k) for k in CONTENT_FIELDS},
        evidence=[EvidenceRef.model_validate(e) for e in row.evidence or []],
    )


def _action_review(
    cause: RcaRootCause,
    action_type: ActionType,
    states: dict[StageKey, StageState],
    *,
    confirmed: bool,
) -> ActionReview:
    return ActionReview(
        action_type=action_type,
        code=ACTION_CODES[action_type],
        cause_no=cause.cause_no,
        cause_label=f"R{cause.cause_no}",
        category_6m=cause.category_6m,
        cause_desc=cause.cause_desc,
        draft=_stage_review(DRAFT, states.get((cause.cause_no, action_type, DRAFT))),
        plan=_stage_review(PLAN, states.get((cause.cause_no, action_type, PLAN))),
        evaluation=_stage_review(EVAL, states.get((cause.cause_no, action_type, EVAL))),
        confirmed=confirmed,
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
    return CapaRun(**run_fields(run, elapsed_sec))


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
            elif data.get("saved"):
                states[key] = "done"
            else:  # 그래프가 쓰기를 끝냈지만 아직 저장 전
                states[key] = "written"
        if run.status != "running":
            # 끝난 실행에서 저장되지 않고 남은 안은 취소·실패·만료로 멈췄거나 버려진 것이다.
            for key in started:
                if states.get(key) in ("writing", "written"):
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
            states.items(), key=lambda kv: task_order(*kv[0])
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
