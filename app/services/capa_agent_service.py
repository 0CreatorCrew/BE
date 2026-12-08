"""CAPA Agent: CAPA 보고서 작성 → (조치 수행 감지) → 유효성 평가 초안.

사람은 단계 중간에 검토하지 않는다. 사람의 판단은 보고서 단위로 한다: CAPA 보고서 승인
(`CapaService`), 유효성 평가 승인(`EffectivenessService`), 완료보고서 승인(`CompletionService`).
HTTP로 여는 것은 `POST /capa/{id}`(자동 시작이 실패했을 때 다시 시작)뿐이다.

```
[RCA 보고서 승인] → CAPA 보고서 작성 중 → start_after_approval → start_auto
안 하나(원인 × CA/PA) = 흐름 그래프 thread 하나 (app/agents/capa/graph.py)
  초안 → 검토 대기 ─ 자동 승인 → 평가 계획 → 검토 대기 ─ 자동 승인 → 조치 대기
  → capa_plan + capa_action (= CAPA 보고서, 담당자·부서·기한은 기본값, PATCH로 고친다)
  → `CAPA 완료` 알림 (공정 엔지니어·품질 담당자)
[CAPA 보고서 승인] → CAPA 진행 중 (조치 수행 대기), `CAPA 승인` 알림 (공정 엔지니어)
  현장에서 조치 수행 기록(capa_action.actual_done_date 등)을 DB에 넣는다
watch_capa_actions (ACTION_POLL_SECONDS마다)
  · draft_missed_approvals: RCA 승인 뒤 자동 시작을 놓친 사건 → start_auto
  · evaluate_done_actions: 모든 조치에 수행 기록이 있는 사건 → 조치 상태 '완료' +
    `CAPA 수행 완료` 알림(품질 담당자) → start_auto
  조치 대기 → 유효성 평가(조치 후 배치) → 자동 승인 (안마다 capa_action 평가 결과·판정 + 평가 배치)
  모든 안 승인 → capa_effectiveness_review 초안(종합 판정·근거 요약, 사람이 먼저 쓴 칸은 유지)
  + `유효성 평가` 알림 (공정 엔지니어·품질 담당자). 사건은 CAPA 진행 중 그대로
[유효성 평가 승인] → 완료보고서 작성 중 (EffectivenessService)
[완료보고서 승인] → 완료 (CompletionService)
```
- 흐름이 어디까지 왔는지는 thread(checkpointer)가, 결정은 검토 이력이 정본이다. 둘이 어긋나면
  (워커가 중간에 죽음) 다음 시작이 `plan_flow`로 맞춘다. 자동 승인은 `reviewer_id` NULL로 남는다.
- 유효성 평가는 모든 조치가 '완료'일 때만 시작한다 (`_begin`, 아니면 409 `capa_actions_pending`).
- 작성에 실패한 안은 `AUTO_ROUNDS` 안에서 한 번 더 쓰고, 그래도 안 되면 멈춘다 → `POST /capa/{id}`.
- 트랜잭션: 요청 단위 세션을 쓰지 않고 단계마다 `Database.transaction()`으로 짧게 연다.
  LLM이 도는 동안 트랜잭션을 열어 두지 않는다. 같은 발생보고서의 변경은 행 잠금으로 순서를 맞춘다.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal, NamedTuple
from uuid import UUID, uuid4

from langgraph.types import Command
from sqlalchemy import func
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
from app.core.logging_config import bind_log_context
from app.db import Database
from app.models import (
    CapaAction,
    CapaActionRevision,
    CapaAgentRun,
    CapaPlan,
    IncidentReport,
    RcaReport,
    RcaRootCause,
)
from app.models.incident import CAPA_ACTION_DONE
from app.repositories.capa_agent_repository import CapaAgentRepository
from app.repositories.incident_repository import IncidentRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.agent import EndUser
from app.schemas.auth import UserProfile
from app.schemas.capa_agent import (
    ACTION_CODES,
    ACTION_FIELDS,
    ACTION_TYPES,
    DRAFT,
    EVAL,
    PLAN,
    PLAN_FIELDS,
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
)
from app.schemas.capa_review import (
    CapaRun,
    CapaRunAccepted,
    FinalizeActionRequest,
    FinalizeRequest,
    RevisionFields,
)
from app.schemas.investigation import EvidenceRef
from app.schemas.notification import CAPA_DONE, CAPA_EXECUTED, EFFECTIVENESS_REPORT
from app.services import report_workflow as wf
from app.services.agent_service import AgentService, ThreadState
from app.services.background import (
    RunManager,
    finish_safely,
    run_fields,
    step_saver,
)
from app.services.investigation_context_service import InvestigationContextService
from app.services.notification_service import notify_report

logger = logging.getLogger(__name__)

AGENT_ID = "capa"
# 쓰는 동안 같은 안이 다른 실행에서 이미 검토 대기·승인됐다.
ALREADY_RUNNING = "이미 CAPA Agent가 작성 중입니다."
NOTHING_TO_WRITE = "CAPA Agent가 할 일이 없습니다 (이미 CAPA 보고서가 있거나 모두 처리됨)."
ACTIONS_PENDING = "모든 CAPA 조치가 끝난 뒤 유효성 평가를 시작할 수 있습니다."
FINALIZED = "이미 CAPA 보고서가 만들어졌습니다."
SKIPPED_REASON = "이미 검토 대기·승인된 안이 있어 저장하지 않음"
WRITING_STATUSES = (wf.CAPA_WRITING,)
"""초안·평가 계획 작성·결정, 확정을 받는 사건 상태 (RCA 보고서 승인 뒤, CAPA 보고서 승인 전)."""
EVAL_STATUSES = (wf.CAPA_RUNNING,)
"""유효성 평가 작성·결정을 받는 사건 상태 (CAPA 보고서 승인 뒤). 시작은 모든 조치가 완료됐을 때만
(`_begin`)."""
START_STATUSES = WRITING_STATUSES + EVAL_STATUSES
WAITING, APPROVED, REJECTED = "검토 대기", "승인", "반려"
AUTO_ROUNDS = 4
"""자동 흐름 한 번의 최대 실행 수: 초안 → 평가 계획 → 조치 대기(또는 평가 → 끝)
+ 실패한 안 재작성 1번."""
AUTO_DUE_DAYS = 30
"""자동 확정 조치의 완료 기한 = 오늘 + 30일."""
AUTO_USER = "capa-auto"
"""사람 요청이 아닌 자동 실행의 트레이싱 사용자."""
ACTION_POLL_SECONDS = 30.0
"""조치 완료 감지 간격."""

CONTENT_FIELDS = tuple(k for k in RevisionFields.model_fields if k != "evidence")
"""검토 이력의 내용 칸 (`capa_action_revision`의 같은 이름 열)."""

type RepositoryFactory = Callable[[AsyncSession], CapaAgentRepository]
type RcaRepositoryFactory = Callable[[AsyncSession], RcaRepository]
type ContextServiceFactory = Callable[[AsyncSession], InvestigationContextService]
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
    `executed`: CAPA 보고서가 승인되고 조치가 모두 완료됐는가 (조치 대기 → 유효성 평가).
    그때는 유효성 평가만 한다: 초안·평가 계획은 확정돼 더 쓰거나 결정할 수 없다.
    이미 평가한 안은 다시 하지 않는다 (그다음은 품질 담당자의 유효성 평가 승인).
    """
    evaluated = states.get((cause.cause_no, action_type, EVAL), StageState())
    if executed and evaluated.status == APPROVED:
        return None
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
            raise CapaNotFoundError(incident_id, "RCA 보고서")
        return incident, report, await rca.list_root_causes(report.rca_id)

    @staticmethod
    def _require(
        incident: IncidentReport, profile: UserProfile | None, statuses: tuple[str, ...]
    ) -> None:
        """이 배치의 품질 담당자(403)가 허용된 상태(409)에서만 한다. 보고서 화면과 같은 규칙.
        `profile`이 없으면(자동 흐름) 상태만 본다."""
        if profile is not None:
            wf.require_assignee(
                profile, wf.ROLE_QA, engineer_id=incident.engineer_id, qa_id=incident.qa_id
            )
        if incident.status not in statuses:
            raise CapaConflictError(
                f"'{incident.status}' 상태에서는 이 CAPA 작업을 할 수 없습니다 "
                f"(가능한 상태: {', '.join(statuses)})",
                code="capa_invalid_status",
            )

    # ── 시작 ─────────────────────────────────────────────────────────────────

    async def _begin(
        self, incident_id: int, profile: UserProfile | None
    ) -> tuple[int, CapaRunAccepted | None, list[FlowTask]]:
        """발생보고서를 잠그고 안마다 할 일을 정해(`plan_flow`) 실행 기록을 만든다. 새 안은
        초안부터, 작성에 실패해 멈춘 안은 다시 쓰고, `CAPA 진행 중`이면
        유효성 평가를 쓴다 (모든 조치가 완료됐을 때만, 아니면 409). 할 일이 없으면
        실행 없이 `(rca_id, None, [])`."""
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                self._require(incident, profile, START_STATUSES)
                executed = incident.status in EVAL_STATUSES
                if not causes:
                    raise CapaInputError("RCA에 채택된 근본원인이 없습니다.")
                await repo.expire_stale_runs(report.rca_id, self._settings.CAPA_RUN_TIMEOUT_SECONDS)
                if await repo.get_running_run(report.rca_id) is not None:
                    raise CapaConflictError(ALREADY_RUNNING, code="capa_running")
                if executed and not await _all_done(repo, report.rca_id):
                    raise CapaConflictError(ACTIONS_PENDING, code="capa_actions_pending")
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
                    return report.rca_id, None, []
                run = await repo.insert_run(report.rca_id, uuid4())
                accepted = CapaRunAccepted(
                    incident_id=incident_id, rca_id=report.rca_id, run=_run(run)
                )
        except IntegrityError as exc:  # 다른 워커와 동시에 시작 (run_no UNIQUE)
            _raise_unless_unique(exc)
            raise CapaConflictError(ALREADY_RUNNING, code="capa_running") from exc
        return accepted.rca_id, accepted, tasks

    async def _execute(
        self,
        incident_id: int,
        rca_id: int,
        *,
        run_id: UUID,
        tasks: list[FlowTask],
        end_user: EndUser,
    ) -> None:
        """안마다 흐름을 다음 멈춤(검토 대기·재시도 대기·조치 대기)이나 끝까지 진행하고, 멈춘 곳을
        검토 이력에 남긴다. 안끼리는 `CAPA_MAX_CONCURRENCY`개씩 동시에."""
        bind_log_context(incident_id=incident_id, rca_id=rca_id)
        try:
            update: dict[str, Any] = {}
            confirmed: dict[tuple[int, str], dict[str, Any]] = {}
            if any(t.writes for t in tasks):
                async with self._database.transaction() as session:
                    report = await self._rca_repository(session).get_report(incident_id)
                    if report is None:  # start가 확인한 뒤 지워졌다
                        raise CapaNotFoundError(incident_id, "RCA 보고서")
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
                        # 평가는 사람이 확정한 조치(CAPA 보고서)를 기준으로 쓴다
                        actions = await self._repository(session).list_actions(report.rca_id)
                        for a in (r["action"] for r in actions):
                            confirmed[(a.cause_no, a.action_type)] = {
                                k: getattr(a, k) for k in (*ACTION_FIELDS, *PLAN_FIELDS)
                            }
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
                task_update = update
                if task.writes and task.stage == EVAL:
                    key = (task.cause.cause_no, task.action_type)
                    task_update = {**update, "confirmed": confirmed.get(key)}
                if task.step != "record":
                    async with limit:
                        try:
                            await self._advance(rca_id, task, task_update, end_user, on_custom)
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
                finished += 1  # 평가 계획까지 승인, CAPA 보고서 승인·조치 완료를 기다린다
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

    # ── 자동 흐름 (사람의 단계별 검토 없음) ─────────────────────────────────

    async def start_auto(
        self,
        incident_id: int,
        profile: UserProfile | None = None,
    ) -> CapaRunAccepted:
        """쓰기 → 검토 대기를 바로 승인 → 다음 단계 …를 백그라운드로 끝까지 (`AUTO_ROUNDS`번까지).
        `CAPA 보고서 작성 중`이면 평가 계획까지 쓴 뒤 CAPA 보고서(capa_plan + capa_action)를 만들고,
        `CAPA 진행 중`이면(조치가 모두 완료) 유효성 평가를 쓴다. 검사(404·403·409)는 바로 한다.
        쓸 안이 없고 확정만 남았으면 바로 확정하고 `run`은 null."""
        self._agent_service.check_runnable(AGENT_ID)
        rca_id, accepted, tasks = await self._begin(incident_id, profile)
        if accepted is None:
            if not await self._finalize_auto(incident_id):
                raise CapaConflictError(NOTHING_TO_WRITE, code="capa_nothing_to_write")
            return CapaRunAccepted(incident_id=incident_id, rca_id=rca_id, run=None)
        end_user = (
            EndUser(id=str(profile.person_id), source="auth")
            if profile is not None
            else EndUser(id=AUTO_USER, source="anonymous")
        )
        self._runs.spawn(rca_id, self._auto(incident_id, rca_id, (accepted, tasks), end_user))
        return accepted

    async def start_after_approval(self, incident_id: int) -> None:
        """RCA 보고서 승인(→ CAPA 보고서 작성)이 커밋된 뒤 부른다. 실패해도 승인은 그대로다
        (감시 작업이 다시 보거나 `POST /capa/{id}`)."""
        await self._start_safely(incident_id)

    async def start_evaluation(self, incident_id: int) -> bool:
        """조치 수행 기록이 커밋된 뒤 부른다 (감시 주기를 기다리지 않음): `CAPA 수행 완료` 알림 →
        유효성 평가 시작. 시작했으면 True. 실패하면 감시 작업이 다시 본다."""
        await self._mark_executed(incident_id)
        return await self._start_safely(incident_id)

    async def _start_safely(self, incident_id: int) -> bool:
        """앞 단계는 이미 커밋됐으므로 시작 실패가 그 응답을 깨지 않게 한다."""
        try:
            await self.start_auto(incident_id)
        except Exception as exc:
            logger.warning(
                "capa auto start failed",
                extra={"incident_id": incident_id, "error_type": type(exc).__name__},
            )
            return False
        return True

    async def evaluate_done_actions(self) -> list[int]:
        """모든 조치에 수행 기록이 들어온 `CAPA 진행 중` 사건: 조치를 '완료'로 바꾸고
        품질 담당자에게 `CAPA 수행 완료`를 알린 뒤 유효성 평가를 시작한다. 시작한 사건 ID.

        평가 이력이 없고 마지막 실행이 실패하지 않은 사건만 본다
        (실패하면 `POST /capa/{id}`로 다시).
        """
        async with self._database.transaction() as session:
            ready = await self._repository(session).list_ready_for_evaluation(wf.CAPA_RUNNING)
        for incident_id in ready:
            await self._mark_executed(incident_id)
        return await self._start_missed(ready)

    async def _mark_executed(self, incident_id: int) -> None:
        """수행 기록이 모두 들어온 조치를 '완료'로 바꾸고 품질 담당자에게 알린다 (사건당 1건)."""
        async with self._database.transaction() as session:
            repo = self._repository(session)
            incident = await IncidentRepository(session).lock(incident_id)
            plan = await repo.get_plan(incident_id)
            if incident is None or plan is None or incident.status not in EVAL_STATUSES:
                return
            actions = [r["action"] for r in await repo.list_actions(plan.rca_id)]
            if not actions or not all(
                a.status == CAPA_ACTION_DONE or a.actual_done_date is not None for a in actions
            ):
                return
            for action in actions:
                if action.status == CAPA_ACTION_DONE:
                    continue
                await repo.update_action(
                    plan.rca_id,
                    action.action_type,
                    action.cause_no,
                    {
                        "status": CAPA_ACTION_DONE,
                        "status_updated_date": func.current_date(),
                        "actual_done_date": func.coalesce(
                            CapaAction.actual_done_date, func.current_date()
                        ),
                    },
                )
            await notify_report(session, incident, CAPA_EXECUTED, plan.capa_no, [incident.qa_id])
        logger.info("capa actions executed", extra={"incident_id": incident_id})

    async def draft_missed_approvals(self) -> list[int]:
        """RCA 승인 뒤 자동 시작을 놓친 `CAPA 보고서 작성 중` 사건의 CAPA 초안을 시작한다
        (CAPA 보고서·실행 기록이 모두 없는 사건). 시작한 사건 ID."""
        async with self._database.transaction() as session:
            ready = await self._repository(session).list_ready_for_drafting(wf.CAPA_WRITING)
        return await self._start_missed(ready)

    async def _start_missed(self, ready: list[int]) -> list[int]:
        started = []
        for incident_id in ready:
            try:
                await self.start_auto(incident_id)
                started.append(incident_id)
            except AppError as exc:  # 그 사이 다른 워커가 시작 등
                logger.info(
                    "capa evaluation not started",
                    extra={"incident_id": incident_id, "error_type": type(exc).__name__},
                )
        return started

    async def _auto(
        self,
        incident_id: int,
        rca_id: int,
        first: tuple[CapaRunAccepted, list[FlowTask]] | None,
        end_user: EndUser,
    ) -> None:
        bind_log_context(incident_id=incident_id, rca_id=rca_id)
        try:
            for _ in range(AUTO_ROUNDS):
                if first is None:
                    _, accepted, tasks = await self._begin(incident_id, None)
                    if accepted is None:
                        break
                else:
                    (accepted, tasks), first = first, None
                assert accepted.run is not None
                await self._execute(
                    incident_id, rca_id, run_id=accepted.run.run_id, tasks=tasks,
                    end_user=end_user,
                )  # fmt: skip
                if not await self._approve_waiting(incident_id):
                    break
            await self._finalize_auto(incident_id)
        except AppError as exc:  # 그 사이 상태가 바뀜·다른 실행이 돎
            logger.info("capa auto stopped", extra={"error_type": type(exc).__name__})
        except Exception as exc:
            logger.exception("capa auto failed", extra={"error_type": type(exc).__name__})

    async def _approve_waiting(self, incident_id: int) -> bool:
        """지금 상태에서 받을 수 있는 검토 대기 안을 모두 승인한다 (검토자 없음 = 자동).
        유효성 평가 승인은 평가 결과를 확정 조치에 쓰고, 다 승인되면 평가 보고서 초안을 만든다
        (`_draft_evaluation`). 다음 실행이 필요 없으면(승인한 것이 없거나 초안을 만듦) False."""
        async with self._database.transaction() as session:
            repo = self._repository(session)
            incident, report, causes = await self._load(session, incident_id, lock=True)
            if incident.status not in START_STATUSES:
                return False
            executed = incident.status in EVAL_STATUSES
            finalized = await repo.get_plan(incident_id) is not None
            states = group_states(await repo.list_revisions(report.rca_id))
            approved = 0
            for key, state in list(states.items()):
                cause_no, action_type, stage = key
                if state.status != WAITING or (stage == EVAL) != executed:
                    continue
                if finalized and stage != EVAL:
                    continue
                decision = await repo.insert_revision(
                    rca_id=report.rca_id, cause_no=cause_no, action_type=action_type,
                    stage=stage, status=APPROVED, revision=state.revision,
                )  # fmt: skip
                if stage == EVAL:
                    await _save_evaluation(repo, report.rca_id, state.content)
                states[key] = StageState((*state.rows, decision))
                approved += 1
            drafted = (
                executed
                and approved > 0
                and await _draft_evaluation(session, repo, incident, causes, states)
            )
        logger.info("capa auto approved", extra={"incident_id": incident_id, "count": approved})
        return approved > 0 and not drafted

    async def _finalize_auto(self, incident_id: int) -> bool:
        """초안·평가 계획이 모두 승인됐고 확정 전이면 기본값으로 CAPA 보고서를 만든다.
        담당자 = 공정 엔지니어(없으면 품질 담당자), 부서 = 발생보고서 부서(없으면 RCA 보고서 부서),
        기한 = 오늘 + `AUTO_DUE_DAYS`일, 합격기준 = Agent 제안. 모두 `PATCH /capa/{id}`로 고친다."""
        async with self._database.transaction() as session:
            repo = self._repository(session)
            incident, report, causes = await self._load(session, incident_id, lock=False)
            if incident.status not in WRITING_STATUSES or not causes:
                return False
            if await repo.get_plan(incident_id) is not None:
                return False
            states = group_states(await repo.list_revisions(report.rca_id))
        keys = [(c.cause_no, t) for c in causes for t in ACTION_TYPES]
        if _not_approved(keys, states):
            return False
        assignee = incident.engineer_id or incident.qa_id
        department = incident.department or report.department
        if assignee is None or not department:
            logger.warning(
                "capa not finalized",
                extra={"incident_id": incident_id, "reason": "no assignee or department"},
            )
            return False
        due = date.today() + timedelta(days=AUTO_DUE_DAYS)
        request = FinalizeRequest(
            actions=[
                FinalizeActionRequest(
                    action_type=t, cause_no=n, department=department, due_date=due,
                    assignee_id=assignee,
                    acceptance_criteria=states[(n, t, PLAN)].content.acceptance_criteria,
                )
                for n, t in keys
            ]
        )  # fmt: skip
        await self._finalize(incident_id, request, owner_id=incident.qa_id or assignee)
        return True

    # ── 확정 ─────────────────────────────────────────────────────────────────

    async def _finalize(self, incident_id: int, request: FinalizeRequest, *, owner_id: int) -> None:
        """모든 CA·PA가 초안·평가 계획 승인을 마쳤을 때 담당자·부서·기한·합격기준을 받아
        capa_plan + capa_action(= CAPA 보고서 초안)을 만들고 공정 엔지니어·품질 담당자에게 알린다.

        보고서 화면(`GET/PATCH /capa/{incident_id}`)에서 고친 뒤 CAPA 보고서를 승인하면
        `CAPA 진행 중`(조치 수행 대기)이 된다.
        """
        person_id = owner_id
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident, report, causes = await self._load(session, incident_id, lock=True)
                self._require(incident, None, WRITING_STATUSES)
                rca_id = report.rca_id
                if await repo.get_plan(incident_id) is not None:
                    raise CapaConflictError(FINALIZED, code="capa_finalized")

                wanted = {(c.cause_no, t) for c in causes for t in ACTION_TYPES}
                given = {(a.cause_no, a.action_type) for a in request.actions}
                if given != wanted:
                    raise CapaInputError(
                        "채택된 원인마다 시정·예방조치를 하나씩 넣어야 합니다 "
                        f"(빠짐: {_keys(wanted - given)}, 남음: {_keys(given - wanted)})"
                    )
                states = group_states(await repo.list_revisions(rca_id))
                not_ready = _not_approved(wanted, states)
                if not_ready:
                    raise CapaConflictError(
                        f"아직 승인되지 않은 안이 있습니다: {', '.join(not_ready)}",
                        code="capa_not_approved",
                    )
                known = await IncidentRepository(session).existing_people(
                    [a.assignee_id for a in request.actions] + [person_id]
                )
                unknown = sorted({a.assignee_id for a in request.actions} - known)
                if unknown:
                    raise CapaInputError(f"없는 담당자입니다: {', '.join(map(str, unknown))}")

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
                            **{k: getattr(draft, k) for k in ACTION_FIELDS},
                            **{k: getattr(evaluation, k) for k in PLAN_FIELDS},
                            # 합격기준은 확정 요청 값 (Agent 제안을 사람이 바꿀 수 있다)
                            "acceptance_criteria": a.acceptance_criteria,
                            "department": a.department,
                            "due_date": a.due_date,
                            "assignee_id": a.assignee_id,
                        }
                    )
                await repo.insert_actions(rows)
                await IncidentRepository(session).update_incident(incident_id, {})
                await notify_report(
                    session,
                    incident,
                    CAPA_DONE,
                    plan.capa_no,
                    [incident.engineer_id, incident.qa_id],
                )
        except IntegrityError as exc:  # 다른 요청이 먼저 확정 (rca_id UNIQUE) 또는 번호 충돌
            _raise_unless_unique(exc)
            if _constraint(exc) == "capa_plan_capa_no_key":
                raise CapaConflictError(
                    f"CAPA 번호 {capa_number(report.rca_no)}를 다른 계획이 이미 씁니다.",
                    code="capa_finalized",
                ) from exc
            raise CapaConflictError(FINALIZED, code="capa_finalized") from exc
        logger.info("capa finalized", extra={"incident_id": incident_id, "actions": len(rows)})


# ── 변환 ─────────────────────────────────────────────────────────────────────


UNIQUE_VIOLATION = "23505"


def _raise_unless_unique(exc: IntegrityError) -> None:
    """동시 요청 충돌(UNIQUE)만 409로 바꾼다. FK·CHECK 위반은 예상 밖 오류라 그대로 올린다."""
    if getattr(exc.orig, "sqlstate", None) != UNIQUE_VIOLATION:
        raise exc


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


async def _all_done(repo: CapaAgentRepository, rca_id: int) -> bool:
    """조치가 1건 이상이고 모두 '완료'인지."""
    actions = [r["action"] for r in await repo.list_actions(rca_id)]
    return bool(actions) and all(a.status == CAPA_ACTION_DONE for a in actions)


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
) -> CapaPlan | None:
    """모든 안의 유효성 평가가 승인되면 보고서 단위 평가(`capa_effectiveness_review`)의
    종합 판정·근거 요약을 채운다. 이미 있는 칸과 완료된 평가는 건드리지 않는다.
    채울 수 있었으면 그 CAPA 계획, 아니면 None."""
    keys = [(c.cause_no, t) for c in causes for t in ACTION_TYPES]
    approved = [states.get((n, t, EVAL), StageState()) for n, t in keys]
    if any(s.status != APPROVED for s in approved):
        return None
    plan = await reports.get_plan(incident_id)
    if plan is None:  # 평가는 확정 뒤에만 승인된다
        return None
    current = await reports.get_review(plan.capa_id)
    review = current["review"] if current else None
    if review is not None and review.approved_at is not None:
        return None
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
    return plan


async def _save_evaluation(repo: CapaAgentRepository, rca_id: int, row: CapaActionRevision) -> None:
    """승인된 유효성 평가(검토 대기 행) → 확정 조치의 평가 결과·판정 + 평가 배치."""
    await repo.save_evaluation(
        rca_id=rca_id,
        cause_no=row.cause_no,
        action_type=row.action_type,
        eval_result=row.eval_result,
        effectiveness=row.effectiveness,
        judgment_basis=row.judgment_basis,
        batches=[(b["step_no"], b["order_id"]) for b in row.eval_batches],
    )


async def _draft_evaluation(
    session: AsyncSession,
    repo: CapaAgentRepository,
    incident: IncidentReport,
    causes: Sequence[RcaRootCause],
    states: dict[StageKey, StageState],
) -> bool:
    """모든 안의 평가가 승인됐으면 평가 보고서 초안(종합 판정·근거 요약)을 만들고 공정 엔지니어와
    품질 담당자에게 `유효성 평가`를 알린다. 사건 상태는 그대로다 — 승인은 품질 담당자가 한다
    (`EffectivenessService.approve`). 초안을 만들었으면 True."""
    plan = await _draft_effectiveness_review(repo, incident.incident_id, causes, states)
    if plan is None:
        return False
    await IncidentRepository(session).update_incident(incident.incident_id, {})
    await notify_report(
        session,
        incident,
        EFFECTIVENESS_REPORT,
        plan.capa_no,
        [incident.engineer_id, incident.qa_id],
    )
    logger.info("capa evaluation drafted", extra={"incident_id": incident.incident_id})
    return True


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


def _not_approved(keys: Iterable[tuple[int, str]], states: dict[StageKey, StageState]) -> list[str]:
    """확정 전에 승인돼야 하는 초안·평가 계획 중 아직 승인되지 않은 것. 예: "시정조치 R1 초안"."""
    return [
        f"{t} R{n} {stage}"
        for n, t in sorted(keys)
        for stage in (DRAFT, PLAN)
        if states.get((n, t, stage), StageState()).status != APPROVED
    ]


def _keys(keys: Iterable[tuple[int, str]]) -> str:
    """(원인 번호, 조치 유형) → "R1 시정조치, …". 없으면 "없음"."""
    return ", ".join(f"R{n} {t}" for n, t in sorted(keys)) or "없음"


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


def _run(run: CapaAgentRun) -> CapaRun:
    return CapaRun(**run_fields(run))


async def watch_capa_actions(
    service: CapaAgentService, interval: float = ACTION_POLL_SECONDS
) -> None:
    """lifespan 태스크: `interval`초마다 RCA 승인 뒤 자동 시작을 놓친 CAPA 초안
    (`draft_missed_approvals`)과 조치 수행 기록이 모두 들어온 사건의 유효성 평가
    (`evaluate_done_actions`)를 시작한다.

    ponytail: DB 폴링 (최대 `interval`초 늦음). 수행 기록을 앱이 저장하게 되면 그 자리에서
    바로 부른다.
    """
    while True:
        await asyncio.sleep(interval)
        try:
            await service.draft_missed_approvals()
            await service.evaluate_done_actions()
        except Exception as exc:  # DB 일시 장애 등. 다음 주기에 다시 본다
            logger.warning("capa action check failed", extra={"error_type": type(exc).__name__})
