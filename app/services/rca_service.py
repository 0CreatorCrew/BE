"""RCA 분석 시작·진행·결과 (화면 4 진행, 5·10 결과, 13 근거 자료).

실행은 백그라운드다. POST는 실행 기록만 남기고 202를 돌려주며, 그래프는 `rca_runs`가 돌린다.

진행 구독(SSE)은 실행과 분리돼 있다. 구독은 DB에 저장된 진행 기록(`rca_agent_run.steps`)만
읽어 스냅샷으로 보내므로, 페이지를 벗어났다 다시 들어와도 실제 진행과 같은 화면이 된다.

트랜잭션: 요청 단위 세션(`DbSessionDep`)을 쓰지 않고 단계마다 `Database.transaction()`으로
짧게 연다. LLM이 도는 수 분 동안 트랜잭션을 열어 두지 않고, 진행 단계가 바로 보이도록
단계마다 커밋한다.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.rca import screening
from app.agents.rca.five_why import MAX_TOOL_CALLS_KEY
from app.agents.rca.state import CONTEXT_KEY
from app.agents.tools import lookup
from app.core.config import Settings
from app.core.exceptions import (
    IncidentNotFoundError,
    ModelNotAvailableError,
    RcaConflictError,
    RcaInputError,
    RcaNotFoundError,
)
from app.core.llm_models import AllModelEnum
from app.core.logging_config import bind_log_context
from app.db import Database
from app.models import RcaAgentRun, RcaDataSource, RcaFiveWhy, RcaHypothesis, RcaRootCause
from app.repositories.rca_repository import RcaRepository
from app.schemas.agent import EndUser
from app.schemas.investigation import AgentStep, Category6M, InvestigationContext
from app.schemas.rca import (
    STAGE_LABELS,
    CauseCandidate,
    EvidenceItem,
    EvidenceSeries,
    Factor,
    FiveWhyCard,
    FocusSummary,
    HypothesisSummary,
    RcaEvidenceResponse,
    RcaProgressResponse,
    RcaResultResponse,
    RcaRun,
    RcaRunAccepted,
    RcaStartRequest,
    SeriesPoint,
    SimilarCaseComparison,
    SimilarCaseRow,
    SixMCell,
)
from app.schemas.rca_agent import CATEGORY_ORDER, RcaResult, WhyStep
from app.services import report_workflow as wf
from app.services.agent_service import ANONYMOUS_USER_ID, AgentService
from app.services.investigation_context_service import InvestigationContextService

logger = logging.getLogger(__name__)

AGENT_ID = "rca"
ALREADY_RUNNING = "이미 RCA 분석이 진행 중입니다."
START_STATUSES = ("RCA 진행 중", "RCA 보고서 작성 중")
"""RCA를 시작(다시 분석)할 수 있는 발생보고서 상태."""
RUNNING_STATUS = "RCA 진행 중"
DONE_STATUS = "RCA 보고서 작성 중"
MAX_CAUSE_CANDIDATES = 3
HEARTBEAT_SECONDS = 15.0
"""진행 SSE에서 변화가 없을 때 연결 유지 신호를 보내는 간격 (프록시·ALB idle 끊김 방지)."""
MAX_STREAM_SECONDS = 600.0
"""진행 SSE 한 연결의 최대 길이. 지나면 닫고 EventSource 자동 재연결 → 스냅샷부터 다시."""

type ProgressKey = tuple[UUID, str, int]
"""(run_id, status, steps 수). 진행 스냅샷이 바뀌었는지 판단한다."""

type RepositoryFactory = Callable[[AsyncSession], RcaRepository]
type ContextServiceFactory = Callable[[AsyncSession], InvestigationContextService]


class RcaRunManager:
    """워커 프로세스 안에서 도는 RCA 실행 태스크. incident당 1개."""

    def __init__(self) -> None:
        self._tasks: dict[int, asyncio.Task[None]] = {}

    def spawn(self, incident_id: int, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro, name=f"rca:{incident_id}")
        self._tasks[incident_id] = task
        task.add_done_callback(lambda t: self._forget(incident_id, t))

    def _forget(self, incident_id: int, task: asyncio.Task[None]) -> None:
        if self._tasks.get(incident_id) is task:
            del self._tasks[incident_id]

    async def wait(self, incident_id: int) -> None:
        """테스트용. 실행이 끝날 때까지 기다린다 (예외는 실행 기록에 남으므로 삼킨다)."""
        task = self._tasks.get(incident_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def cancel_all(self) -> None:
        """종료 시 남은 실행을 취소한다. 각 실행은 cancelled로 기록하고 끝난다."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


rca_runs = RcaRunManager()


class RcaService:
    def __init__(
        self,
        database: Database,
        agent_service: AgentService,
        settings: Settings,
        *,
        repository_factory: RepositoryFactory,
        context_service_factory: ContextServiceFactory,
        runs: RcaRunManager = rca_runs,
    ) -> None:
        self._database = database
        self._agent_service = agent_service
        self._settings = settings
        self._repository = repository_factory
        self._context_service = context_service_factory
        self._runs = runs

    @staticmethod
    def resolve_end_user(authenticated_user_id: str | None) -> EndUser:
        """LangSmith·로그용 사용자. 조사자(people)와는 별개의 서비스 사용자 ID."""
        if authenticated_user_id:
            return EndUser(id=authenticated_user_id, source="auth")
        return EndUser(id=ANONYMOUS_USER_ID, source="anonymous")

    # ── 시작 ─────────────────────────────────────────────────────────────────

    def validate_model(self, model: AllModelEnum | None) -> None:
        """허용되지 않은 모델이면 ModelNotAvailableError(400). 발생보고서 승인 전에도 쓴다."""
        if model is not None and model not in self._settings.available_models:
            raise ModelNotAvailableError(model)

    async def start(
        self,
        incident_id: int,
        request: RcaStartRequest,
        end_user: EndUser,
        *,
        statuses: Sequence[str] = START_STATUSES,
    ) -> RcaRunAccepted:
        """RCA를 백그라운드로 시작한다. `statuses`는 시작할 수 있는 발생보고서 상태."""
        self.validate_model(request.model)
        try:
            async with self._database.transaction() as session:
                repo = self._repository(session)
                incident = await repo.lock_incident(incident_id)
                if incident is None:
                    raise IncidentNotFoundError(incident_id)
                if incident.status not in statuses:
                    raise RcaConflictError(
                        f"'{incident.status}' 상태에서는 RCA를 시작할 수 없습니다 "
                        f"(가능한 상태: {', '.join(statuses)})",
                        code="rca_invalid_status",
                    )
                await repo.expire_stale_runs(incident_id, self._settings.RCA_RUN_TIMEOUT_SECONDS)
                if await repo.get_running_run(incident_id) is not None:
                    raise RcaConflictError(ALREADY_RUNNING, code="rca_running")
                report = await repo.get_report(incident_id)
                if report is not None and await repo.has_capa_plan(report.rca_id):
                    raise RcaConflictError(
                        "CAPA 계획이 있어 RCA를 다시 분석할 수 없습니다.", code="rca_locked"
                    )
                investigator_id = (
                    request.investigator_id
                    or (report.investigator_id if report is not None else None)
                    or incident.approver_id
                    or incident.reporter_id
                )
                if investigator_id is None:
                    raise RcaInputError(
                        "조사자를 지정해 주세요 (발생보고서에 승인자와 보고자가 없습니다)."
                    )
                run = await repo.insert_run(incident_id, uuid4())
                if incident.status != RUNNING_STATUS:
                    await repo.set_incident_status(incident_id, RUNNING_STATUS)
                accepted = RcaRunAccepted(incident_id=incident_id, run=_run(run, 0.0))
                discovered_at = incident.discovered_at
        except IntegrityError as exc:  # 다른 워커와 동시에 시작 (run_no UNIQUE)
            raise RcaConflictError(ALREADY_RUNNING, code="rca_running") from exc

        self._runs.spawn(
            incident_id,
            self._execute(
                incident_id,
                run_id=accepted.run.run_id,
                run_no=accepted.run.run_no,
                started_at=accepted.run.started_at,
                investigator_id=investigator_id,
                discovered_at=discovered_at,
                model=request.model,
                end_user=end_user,
            ),
        )
        return accepted

    async def _execute(
        self,
        incident_id: int,
        *,
        run_id: UUID,
        run_no: int,
        started_at: datetime,
        investigator_id: int,
        discovered_at: datetime,
        model: AllModelEnum | None,
        end_user: EndUser,
    ) -> None:
        bind_log_context(incident_id=incident_id)
        try:
            async with self._database.transaction() as session:
                ctx = await self._context_service(session).build_context(incident_id)

            async def on_custom(event: Any) -> None:
                step = _step_from_event(event)
                if step is not None:
                    async with self._database.transaction() as session:
                        await self._repository(session).append_step(run_id, step)

            state = await self._agent_service.run_state(
                AGENT_ID,
                {CONTEXT_KEY: ctx},
                end_user=end_user,
                model=model,
                thread_id=f"rca:{incident_id}:{run_no}",
                run_id=run_id,
                on_custom=on_custom,
                max_concurrency=self._settings.RCA_MAX_CONCURRENCY,
                agent_config={MAX_TOOL_CALLS_KEY: self._settings.RCA_MAX_TOOL_CALLS_PER_HYPOTHESIS},
            )
            result: RcaResult = state["result"]
            async with self._database.transaction() as session:
                await self._save(
                    self._repository(session),
                    incident_id=incident_id,
                    rca_no=rca_number(discovered_at, ctx.focus.batch_no),
                    investigator_id=investigator_id,
                    started_at=started_at,
                    result=result,
                )
                await self._repository(session).finish_run(run_id, "done")
        except asyncio.CancelledError:
            await self._finish_safely(run_id, "cancelled", "분석이 취소됨")
            raise
        except Exception as exc:
            logger.exception("rca run failed", extra={"error_type": type(exc).__name__})
            await self._finish_safely(run_id, "failed", "분석 중 오류로 멈춤")

    @staticmethod
    async def _save(
        repo: RcaRepository,
        *,
        incident_id: int,
        rca_no: str,
        investigator_id: int,
        started_at: datetime,
        result: RcaResult,
    ) -> None:
        report = await repo.save_report(
            incident_id=incident_id,
            rca_no=rca_no,
            investigator_id=investigator_id,
            started_at=started_at,
            fields={
                "department": result.department,
                "observed_problem": result.report.observed_problem,
                "investigation_scope": result.report.investigation_scope,
                "five_why": result.report.five_why,
                "other_hypotheses": result.report.other_hypotheses,
                "limitations": result.report.limitations,
                "evidence_ref": result.evidence_ref,
            },
        )
        await repo.replace_analysis(
            report.rca_id, result.hypotheses, result.root_causes, result.evidence_rows
        )
        await repo.set_incident_status(incident_id, DONE_STATUS)

    async def _finish_safely(self, run_id: UUID, status: str, text: str) -> None:
        step = AgentStep(stage=0, text=text, at=datetime.now(UTC), data={"event": status})
        try:
            async with self._database.transaction() as session:
                await self._repository(session).finish_run(
                    run_id, status, step.model_dump(mode="json")
                )
        except Exception:
            logger.exception("rca run status not saved", extra={"status": status})

    # ── 진행 ─────────────────────────────────────────────────────────────────

    async def get_progress(self, incident_id: int) -> RcaProgressResponse:
        _, progress = await self._read_progress(incident_id)
        return progress

    async def watch_progress(self, incident_id: int) -> AsyncIterator[RcaProgressResponse | None]:
        """진행 구독. 첫 스냅샷을 먼저 읽어 404를 스트림 시작 전에 낸다.

        돌려준 이터레이터는 첫 스냅샷, 그다음 DB 진행 기록이 바뀔 때마다 전체 스냅샷을 낸다.
        실행이 끝나면 마지막 스냅샷 뒤에 끝난다. `None`은 연결 유지 신호.
        구독이 끊겨도 분석(`rca_runs`)에는 영향이 없다.
        """
        key, first = await self._read_progress(incident_id)
        return self._watch(incident_id, key, first)

    async def _read_progress(self, incident_id: int) -> tuple[ProgressKey, RcaProgressResponse]:
        async with self._database.transaction() as session:
            repo = self._repository(session)
            if await repo.get_incident(incident_id) is None:
                raise IncidentNotFoundError(incident_id)
            await repo.expire_stale_runs(incident_id, self._settings.RCA_RUN_TIMEOUT_SECONDS)
            marker = await repo.progress_marker(incident_id)
            if marker is None:
                raise RcaNotFoundError(incident_id, "RCA 실행 기록")
            run = await repo.get_run(marker["run_id"])
            return _progress_key(run), fold_progress(incident_id, run, marker["elapsed_sec"])

    async def _watch(
        self, incident_id: int, key: ProgressKey, first: RcaProgressResponse
    ) -> AsyncIterator[RcaProgressResponse | None]:
        yield first
        if first.run.status != "running":
            return
        loop = asyncio.get_running_loop()
        opened = last_sent = loop.time()
        while loop.time() - opened < MAX_STREAM_SECONDS:
            await asyncio.sleep(self._settings.RCA_PROGRESS_POLL_SECONDS)
            changed = await self._poll_progress(incident_id, key)
            if changed is None:
                if loop.time() - last_sent >= HEARTBEAT_SECONDS:
                    last_sent = loop.time()
                    yield None
                continue
            key, progress = changed
            last_sent = loop.time()
            yield progress
            if progress.run.status != "running":
                return

    async def _poll_progress(
        self, incident_id: int, key: ProgressKey
    ) -> tuple[ProgressKey, RcaProgressResponse] | None:
        """표식(run_id, status, steps 수)이 바뀌었을 때만 전체 run을 읽어 접는다."""
        async with self._database.transaction() as session:
            repo = self._repository(session)
            marker = await repo.progress_marker(incident_id)
            if marker is None:
                return None
            timeout = self._settings.RCA_RUN_TIMEOUT_SECONDS
            if marker["status"] == "running" and marker["elapsed_sec"] > timeout:
                await repo.expire_stale_runs(incident_id, timeout)
                marker = await repo.progress_marker(incident_id)
            if (marker["run_id"], marker["status"], marker["n_steps"]) == key:
                return None
            run = await repo.get_run(marker["run_id"])
            return _progress_key(run), fold_progress(incident_id, run, marker["elapsed_sec"])

    # ── 결과 ─────────────────────────────────────────────────────────────────

    async def get_result(self, incident_id: int) -> RcaResultResponse:
        async with self._database.transaction() as session:
            repo = self._repository(session)
            report = await repo.get_report(incident_id)
            if report is None:
                raise RcaNotFoundError(incident_id)
            hypotheses = await repo.list_hypotheses(report.rca_id)
            whys = await repo.list_five_whys(report.rca_id)
            root_causes = await repo.list_root_causes(report.rca_id)
            data_sources = await repo.list_data_sources(report.rca_id)
            run = await repo.get_latest_run(incident_id)
            marker = await repo.progress_marker(incident_id)
            done_run = await repo.get_latest_done_run(incident_id)
            ctx = await self._context_service(session).build_context(incident_id)

        labels = cause_labels(hypotheses, root_causes, done_run)
        factor_list = factors(data_sources, ctx)
        stop_reasons = _stop_reasons(done_run)
        whys_by_hypothesis: dict[int, list[WhyStep]] = {}
        for why in whys:
            whys_by_hypothesis.setdefault(why.hypothesis_id, []).append(_why_step(why))

        return RcaResultResponse(
            incident_id=incident_id,
            rca_id=report.rca_id,
            rca_no=report.rca_no,
            run=_run(run, marker["elapsed_sec"] if marker else None) if run is not None else None,
            focus=FocusSummary(
                batch_no=ctx.focus.batch_no,
                process_name=ctx.focus.process_name,
                yield_pct=ctx.focus.yield_pct,
                yield_lower_limit=ctx.focus.yield_lower_limit,
                shortfall_pct=ctx.focus.shortfall_pct,
            ),
            cause_candidates=cause_candidates(hypotheses, root_causes, labels, ctx),
            factors=factor_list,
            six_m=result_cells(hypotheses, labels),
            five_whys=[
                FiveWhyCard(
                    cause_label=labels.get(h.hypothesis_code),
                    hypothesis_code=h.hypothesis_code,
                    title=h.title or h.hypothesis_code,
                    review_status=h.review_status,
                    stop_reason=stop_reasons.get(h.hypothesis_code),
                    steps=whys_by_hypothesis.get(h.hypothesis_id, []),
                )
                for h in _by_cause_then_priority(hypotheses, labels)
            ],
            hypotheses=[
                HypothesisSummary(
                    code=h.hypothesis_code,
                    category_6m=h.category_6m,
                    title=h.title,
                    statement=h.hypothesis_text,
                    key_value=h.key_value,
                    review_status=h.review_status,
                    priority=h.priority,
                    score=float(h.score) if h.score is not None else None,
                    rationale=h.rationale,
                    cause_label=labels.get(h.hypothesis_code),
                )
                for h in hypotheses
            ],
            similar_cases=await compare_similar_cases(ctx, factor_list),
            limitations=report.limitations,
        )

    async def get_evidence(self, incident_id: int, category: Category6M) -> RcaEvidenceResponse:
        async with self._database.transaction() as session:
            repo = self._repository(session)
            report = await repo.get_report(incident_id)
            if report is None:
                raise RcaNotFoundError(incident_id)
            hypotheses = [
                h for h in await repo.list_hypotheses(report.rca_id) if h.category_6m == category
            ]
            rows = await repo.list_data_sources(report.rca_id, categories=[category])
            ctx = await self._context_service(session).build_context(incident_id)

        variables = list(dict.fromkeys(r.variable_name for r in rows if r.variable_name))
        return RcaEvidenceResponse(
            incident_id=incident_id,
            category_6m=category,
            summary=hypotheses[0].hypothesis_text if hypotheses else None,
            current_label=current_label(category, ctx),
            usual_label="평소",
            series=[
                EvidenceSeries(
                    variable=v,
                    label=ctx.variables[v].label,
                    unit=ctx.variables[v].unit,
                    points=[SeriesPoint(**p) for p in screening.series(ctx, v)],
                )
                for v in variables
                if v in ctx.variables
            ],
            rows=[
                EvidenceItem(
                    data_item=r.data_item,
                    current_value=r.current_value,
                    usual_value=r.usual_value,
                    source_system=r.source_system,
                    data_detail=r.data_detail,
                    related_causes=wf.related_causes(r.related_causes),
                    variable=r.variable_name,
                )
                for r in rows
            ],
        )


# ── 조립 (순수 함수) ──────────────────────────────────────────────────────────


def rca_number(discovered_at: datetime, batch_no: str) -> str:
    return f"RCA-{discovered_at:%Y}-{discovered_at:%m%d}-{batch_no}"[:50]


def _progress_key(run: RcaAgentRun) -> ProgressKey:
    return (run.run_id, run.status, len(run.steps or []))


def _run(run: RcaAgentRun, elapsed_sec: float | None = None) -> RcaRun:
    duration = None
    if run.finished_at is not None:
        duration = round((run.finished_at - run.started_at).total_seconds(), 1)
    return RcaRun(
        run_id=run.run_id,
        run_no=run.run_no,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_sec=duration,
        elapsed_sec=round(elapsed_sec, 1) if elapsed_sec is not None else None,
    )


def _step_from_event(event: Any) -> dict[str, Any] | None:
    """custom 스트림 이벤트(ChatMessage, content=[{type: agent_step, …}]) → steps 원소."""
    content = getattr(event, "content", None)
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return None
    step = {k: v for k, v in content[0].items() if k != "type"}
    return AgentStep.model_validate(step).model_dump(mode="json")


def fold_progress(
    incident_id: int, run: RcaAgentRun, elapsed_sec: float | None = None
) -> RcaProgressResponse:
    """steps를 앞에서부터 접어 지금 단계·6M 칸 상태를 만든다."""
    steps = [AgentStep.model_validate(s) for s in run.steps or []]
    hypotheses: dict[str, dict[str, Any]] = {}  # code → 칸 값 (가설 세우기 순서)
    stage = 0
    total = done = 0
    for step in steps:
        data = step.data
        if step.stage > stage:
            stage = step.stage
        if step.stage == 2:
            total = int(data.get("five_why_total", 0))
            hypotheses = {c["hypothesis_code"]: dict(c) for c in data.get("cells", [])}
        elif step.stage == 3 and data.get("hypothesis_code") in hypotheses:
            cell = hypotheses[data["hypothesis_code"]]
            if data.get("event") == "done":
                cell["status"] = "5 Why 끝"
                done += 1
            else:
                cell["status"] = "5 Why 중"
        elif step.stage in (4, 5):
            status = "수율과 견주는 중" if step.stage == 4 else "겹치는지 확인 중"
            for cell in hypotheses.values():
                cell["status"] = status
        elif step.stage == 6:
            ranked = {c["hypothesis_code"]: c for c in data.get("cells", [])}
            for code, cell in hypotheses.items():
                cell.update(ranked.get(code, {}), status="결과")
            # 6단계 cells는 우선순위 순서 → 칸마다 가장 앞선 가설이 대표
            order = list(ranked)
            hypotheses = dict(
                sorted(
                    hypotheses.items(),
                    key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order),
                )
            )

    return RcaProgressResponse(
        incident_id=incident_id,
        run=_run(run, elapsed_sec),
        stage=stage,
        stage_label=STAGE_LABELS[stage],
        five_why_done=done,
        five_why_total=total,
        six_m=[_progress_cell(c, hypotheses.values()) for c in CATEGORY_ORDER],
        steps=[s for s in steps if s.data.get("event") != "start"],
    )


def _progress_cell(category: Category6M, cells: Any) -> SixMCell:
    mine = [c for c in cells if c.get("category_6m") == category]
    if not mine:
        return SixMCell(category_6m=category)
    statuses = {c.get("status") for c in mine}
    if statuses <= {"대기", "5 Why 중", "5 Why 끝"} and len(statuses) > 1:
        status = "5 Why 중"  # 같은 칸의 가설 하나는 끝나고 하나는 도는 중
    else:
        status = mine[0].get("status", "대기")
    lead = next((c for c in mine if c.get("status") == "5 Why 중"), mine[0])
    return SixMCell(
        category_6m=category,
        status=status,
        title=lead.get("title"),
        detail=lead.get("detail"),
        cause_label=lead.get("cause_label"),
        review_status=lead.get("review_status"),
    )


def _stage_cells(run: RcaAgentRun | None, stage: int) -> list[dict[str, Any]]:
    if run is None:
        return []
    return [s.get("data", {}) for s in run.steps or [] if s.get("stage") == stage]


def cause_labels(
    hypotheses: Sequence[RcaHypothesis],
    root_causes: Sequence[RcaRootCause],
    done_run: RcaAgentRun | None,
) -> dict[str, str]:
    """가설 코드 → R 번호. 같은 원인 그룹의 가설은 같은 번호 (6단계 기록).

    기록이 없으면 rca_root_cause의 대표 가설만 번호를 받는다.
    """
    labels: dict[str, str] = {}
    for data in _stage_cells(done_run, 6):
        for cell in data.get("cells", []):
            if cell.get("cause_label"):
                labels[cell["hypothesis_code"]] = cell["cause_label"]
    codes = {h.hypothesis_code for h in hypotheses}
    labels = {k: v for k, v in labels.items() if k in codes}
    if labels:
        return labels
    by_id = {h.hypothesis_id: h.hypothesis_code for h in hypotheses}
    return {
        by_id[r.hypothesis_id]: f"R{r.cause_no}" for r in root_causes if r.hypothesis_id in by_id
    }


def _stop_reasons(done_run: RcaAgentRun | None) -> dict[str, str]:
    return {
        d["hypothesis_code"]: d["stop_reason"]
        for d in _stage_cells(done_run, 3)
        if d.get("event") == "done" and d.get("stop_reason") and d.get("hypothesis_code")
    }


def _label_no(label: str | None) -> int:
    return int(label[1:]) if label and label[1:].isdigit() else 10**6


def _by_cause_then_priority(
    hypotheses: Sequence[RcaHypothesis], labels: dict[str, str]
) -> list[RcaHypothesis]:
    return sorted(
        hypotheses,
        key=lambda h: (_label_no(labels.get(h.hypothesis_code)), h.priority or 10**6),
    )


def _process_tag(category: str | None, ctx: InvestigationContext) -> str:
    return "원료" if category == "자재" else ctx.focus.process_name


def cause_candidates(
    hypotheses: Sequence[RcaHypothesis],
    root_causes: Sequence[RcaRootCause],
    labels: dict[str, str],
    ctx: InvestigationContext,
) -> list[CauseCandidate]:
    """채택 원인(R1, R2 …) 먼저, 남는 자리는 상위 보류·미확인 가설(?)."""
    by_id = {h.hypothesis_id: h for h in hypotheses}
    units = {v.unit for v in ctx.variables.values() if v.unit}
    cards: list[CauseCandidate] = []
    for root in root_causes:
        h = by_id.get(root.hypothesis_id) if root.hypothesis_id is not None else None
        label = f"R{root.cause_no}"
        if h is None:
            continue
        number, unit = screening.split_value(h.key_value, units)
        cards.append(
            CauseCandidate(
                label=label,
                process_tag=_process_tag(root.category_6m, ctx),
                title=h.title or h.hypothesis_code,
                subtitle=root.cause_desc,
                value=h.key_value,
                value_number=number,
                value_unit=unit,
                review_status=h.review_status,
                priority=h.priority or len(hypotheses),
                score=float(h.score or 0),
                hypothesis_codes=[c for c, lab in labels.items() if lab == label]
                or [h.hypothesis_code],
            )
        )
    for h in hypotheses:  # 우선순위 순서
        if len(cards) >= MAX_CAUSE_CANDIDATES:
            break
        if h.hypothesis_code in labels or h.review_status == "기각":
            continue
        number, unit = screening.split_value(h.key_value, units)
        cards.append(
            CauseCandidate(
                label="?",
                process_tag=_process_tag(h.category_6m, ctx),
                title=h.title or h.hypothesis_code,
                subtitle=h.hypothesis_text,
                value=h.key_value,
                value_number=number,
                value_unit=unit,
                review_status=h.review_status,
                priority=h.priority or len(hypotheses),
                score=float(h.score or 0),
                hypothesis_codes=[h.hypothesis_code],
            )
        )
    return cards[:MAX_CAUSE_CANDIDATES]


def factors(rows: Sequence[RcaDataSource], ctx: InvestigationContext) -> list[Factor]:
    result: list[Factor] = []
    for row in rows:
        if row.factor_order is None:
            continue
        info = ctx.variables.get(row.variable_name or "")
        category = row.category_6m or (info.category_6m if info else None)
        if category is None:
            continue
        points = (
            [SeriesPoint(**p) for p in screening.series(ctx, row.variable_name)]
            if info is not None and row.variable_name
            else []
        )
        unit = info.unit if info else None
        result.append(
            Factor(
                order=row.factor_order,
                variable=row.variable_name,
                label=row.data_item,
                unit=unit,
                category_6m=category,
                current_value=row.current_value,
                usual_value=row.usual_value,
                current_number=_number(row.current_value, unit),
                usual_number=_number(row.usual_value, unit),
                is_outlier=any(p.is_focus and p.is_outlier for p in points),
                related_causes=wf.related_causes(row.related_causes),
                series=points,
            )
        )
    return sorted(result, key=lambda f: f.order)


def _number(text: str | None, unit: str | None) -> float | None:
    """저장된 표시값의 숫자. 화면 문자열과 어긋나지 않게 지금 DB로 다시 계산하지 않는다.

    문자열의 단위가 응답의 `unit`과 다르면 잘못된 단위로 보이므로 null.
    """
    number, found = screening.split_value(text, [unit] if unit else [])
    return number if found == unit else None


async def compare_similar_cases(
    ctx: InvestigationContext, factor_list: Sequence[Factor]
) -> list[SimilarCaseComparison]:
    """유사 사례마다 이번 배치와 나란히: 공정 수율 → 영향을 준 인자 → 주성분 로트."""
    cases = screening.similar_cases(ctx, [])
    if not cases:
        return []
    focus = ctx.focus.batch_no
    variables = [f.variable for f in factor_list if f.variable in ctx.table.features]
    table = await lookup.get_batch_values(
        ctx,
        batch_nos=[focus, *(c.batch_no for c in cases)],
        variables=[ctx.outcome, *variables],
    )

    result: list[SimilarCaseComparison] = []
    for case in cases:
        facts = ctx.records.get(case.batch_no)
        rows: list[SimilarCaseRow] = []
        for row in table["rows"]:
            mine, theirs = row["values"][focus], row["values"][case.batch_no]
            is_outcome = row["variable"] == ctx.outcome
            rows.append(
                SimilarCaseRow(
                    variable=row["variable"],
                    label=f"{ctx.focus.process_name} 수율" if is_outcome else row["label"],
                    unit=row["unit"],
                    focus_value=mine,
                    case_value=theirs,
                    usual_value=row["usual"],
                    # 결측을 0으로 계산하지 않는다
                    diff=round(mine - theirs, 3)
                    if mine is not None and theirs is not None
                    else None,
                )
            )
        rows.append(
            SimilarCaseRow(
                variable=None,
                label="주성분 로트",
                focus_text=", ".join(ctx.focus.material_lots) or None,
                case_text=(", ".join(facts.material_lots) or None) if facts else None,
            )
        )
        result.append(
            SimilarCaseComparison(
                batch_no=case.batch_no,
                reason=case.reason,
                work_start=facts.work_start if facts else None,
                rows=rows,
            )
        )
    return result


def current_label(category: Category6M, ctx: InvestigationContext) -> str:
    """근거 자료 표의 이번 값 열 제목. 자재 탭은 이번 배치가 쓴 주성분 로트."""
    if category == "자재" and ctx.focus.material_lots:
        return f"로트 {', '.join(ctx.focus.material_lots)}"
    return "이번"


def result_cells(hypotheses: Sequence[RcaHypothesis], labels: dict[str, str]) -> list[SixMCell]:
    """6M 칸마다 우선순위가 가장 높은 가설 (hypotheses는 우선순위 순서)."""
    cells: list[SixMCell] = []
    for category in CATEGORY_ORDER:
        lead = next((h for h in hypotheses if h.category_6m == category), None)
        if lead is None:
            cells.append(SixMCell(category_6m=category))
            continue
        cells.append(
            SixMCell(
                category_6m=category,
                status="결과",
                title=lead.title,
                detail=lead.key_value,
                cause_label=labels.get(lead.hypothesis_code),
                review_status=lead.review_status,
            )
        )
    return cells


def _why_step(why: RcaFiveWhy) -> WhyStep:
    return WhyStep(
        seq=why.why_seq,
        question=why.question,
        answer=why.answer,
        confirmation=why.confirmation,
        evidence=why.evidence or [],
    )
