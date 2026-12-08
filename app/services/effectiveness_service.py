"""유효성 평가 보고서 조회·임시 저장·승인 (화면: 유효성 평가, 품질 담당자).

- 조치 수행이 끝나면 CAPA Agent가 근거 요약·종합 판정 초안을 쓴다 (`capa_agent_service`).
  평가 의견은 품질 담당자가 쓰고, 'CAPA 진행 중'에서 임시 저장한다.
- 승인: 모든 조치가 끝나고 Agent가 작성 중이 아니며 평가 의견·종합 판정이 있어야 한다.
  승인하면 '완료보고서 작성 중'이 되고 완료보고서 초안과 `완료 보고서` 알림을 만든다.
- 차트·지표 카드·근거 자료는 기록에서 계산한다 (저장하지 않음). 지표의 합격 여부는 자동 판정하지
  않는다.
"""

import logging
import statistics
from collections.abc import Callable
from typing import Any

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.capa import evaluation
from app.core.exceptions import (
    BatchDataNotFoundError,
    CapaConflictError,
    IncidentNotFoundError,
    ReportIncompleteError,
    ReportNotFoundError,
)
from app.db import Database
from app.models import CapaAction, CapaPlan, IncidentReport, RcaRootCause
from app.models.incident import CAPA_ACTION_DONE
from app.repositories.capa_agent_repository import CapaAgentRepository
from app.repositories.capa_repository import CapaRepository
from app.repositories.completion_repository import CompletionRepository
from app.repositories.incident_repository import IncidentRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.auth import UserProfile
from app.schemas.effectiveness import (
    AppliedAction,
    BatchValue,
    EffectivenessResponse,
    EffectivenessReview,
    EffectivenessUpdate,
    EvidenceItem,
    MetricCard,
    Recurrence,
    YieldPoint,
)
from app.schemas.incident import PersonRef
from app.schemas.investigation import InvestigationContext
from app.schemas.notification import COMPLETION_REPORT
from app.services import report_workflow as wf
from app.services.investigation_context_service import InvestigationContextService
from app.services.notification_service import notify_report
from app.services.report_access import lock_for

logger = logging.getLogger(__name__)

REQUIRED_FIELDS = ("review_opinion", "overall_judgment")
"""승인 전에 채워야 하는 칸."""
REVIEW_FIELDS = ("evidence_summary", "review_opinion", "overall_judgment")
CHART_BEFORE = 3
"""차트에 넣는 일탈 전 배치 수 (같은 제품·공정, 가까운 순)."""
CORRECTIVE = "시정조치"

_EDIT = wf.EDIT_STEPS["effectiveness"]
_APPROVE = wf.APPROVE_STEPS["effectiveness.approve"]

type Factory[T] = Callable[[AsyncSession], T]


class EffectivenessService:
    def __init__(
        self,
        database: Database,
        *,
        context_service_factory: Factory[InvestigationContextService],
        incident_repository: Factory[IncidentRepository] = IncidentRepository,
        capa_repository: Factory[CapaRepository] = CapaRepository,
        rca_repository: Factory[RcaRepository] = RcaRepository,
        completion_repository: Factory[CompletionRepository] = CompletionRepository,
        capa_agent_repository: Factory[CapaAgentRepository] = CapaAgentRepository,
        capa_run_timeout_seconds: int = 600,
    ) -> None:
        self._database = database
        self._context = context_service_factory
        self._incidents = incident_repository
        self._capa = capa_repository
        self._rca = rca_repository
        self._completion = completion_repository
        self._capa_agent = capa_agent_repository
        self._capa_run_timeout = capa_run_timeout_seconds

    async def get(self, incident_id: int, profile: UserProfile) -> EffectivenessResponse:
        async with self._database.transaction() as session:
            incident = await self._incidents(session).get(incident_id)
            if incident is None:
                raise ReportNotFoundError(incident_id, "사건")
            plan = await self._plan(session, incident_id)
            return await self._response(session, incident, plan, profile)

    async def update(
        self, incident_id: int, request: EffectivenessUpdate, profile: UserProfile
    ) -> EffectivenessResponse:
        """임시 저장. 조치가 끝나기 전에도 저장할 수 있다."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            capa = self._capa(session)
            incident = await lock_for(incidents, incident_id, profile, _EDIT, "유효성 평가 저장")
            plan = await self._plan(session, incident_id)
            current = await capa.get_review(plan.capa_id)
            review = current["review"] if current else None
            changes = {
                f: getattr(request, f)
                for f in REVIEW_FIELDS
                if f in request.model_fields_set
                and getattr(request, f) != (getattr(review, f) if review else None)
            }
            if changes:
                await capa.upsert_review(plan.capa_id, changes)
                await incidents.update_incident(incident_id, {})
                await session.refresh(incident)
                logger.info(
                    "effectiveness review saved",
                    extra={"incident_id": incident_id, "fields": len(changes)},
                )
            return await self._response(session, incident, plan, profile)

    async def approve(self, incident_id: int, profile: UserProfile) -> EffectivenessResponse:
        """승인 → '완료보고서 작성 중' + 완료보고서 초안 + `완료 보고서` 알림."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            capa = self._capa(session)
            incident = await lock_for(incidents, incident_id, profile, _APPROVE, "유효성 평가 승인")
            plan = await self._plan(session, incident_id)
            actions = [r["action"] for r in await capa.list_actions(plan.rca_id)]
            pending = _pending(actions)
            if not actions or pending:
                raise CapaConflictError(
                    "모든 CAPA 조치가 끝난 뒤 승인할 수 있습니다 "
                    f"(남은 조치: {', '.join(pending) or '등록된 조치 없음'}).",
                    code="capa_actions_pending",
                )
            # Agent 초안이 끝나기 전에 승인하면 그 결과(조치 후 배치·평가)가 버려진다
            if await self._capa_running(session, plan.rca_id):
                raise CapaConflictError(
                    "CAPA Agent가 유효성 평가를 작성 중입니다. 끝난 뒤 승인해 주세요.",
                    code="capa_running",
                )
            current = await capa.get_review(plan.capa_id)
            review = current["review"] if current else None
            missing = wf.missing({f: getattr(review, f, None) for f in REQUIRED_FIELDS})
            if missing:
                raise ReportIncompleteError(missing)

            await capa.upsert_review(
                plan.capa_id,
                {"reviewer_id": profile.person_id, "approved_at": func.localtimestamp()},
            )
            completion = self._completion(session)
            number = wf.completion_no(incident.incident_no)
            if await completion.get(incident_id) is None:
                await completion.insert_draft(
                    incident_id=incident_id, completion_no=number, writer_id=profile.person_id
                )
            assert _APPROVE.next_status is not None
            await incidents.update_incident(incident_id, {"status": _APPROVE.next_status})
            await session.refresh(incident)
            await notify_report(session, incident, COMPLETION_REPORT, number, [incident.qa_id])
            logger.info(
                "effectiveness review approved",
                extra={"incident_id": incident_id, "status": _APPROVE.next_status},
            )
            return await self._response(session, incident, plan, profile)

    # ── 내부 ─────────────────────────────────────────────────────────────────

    async def _capa_running(self, session: AsyncSession, rca_id: int) -> bool:
        """CAPA Agent 실행 중인지. 워커가 죽어 남은 running은 먼저 failed로 정리한다."""
        runs = self._capa_agent(session)
        await runs.expire_stale_runs(rca_id, self._capa_run_timeout)
        return await runs.get_running_run(rca_id) is not None

    async def _plan(self, session: AsyncSession, incident_id: int) -> CapaPlan:
        plan = await self._capa(session).get_plan(incident_id)
        if plan is None:
            raise ReportNotFoundError(incident_id, "CAPA 계획")
        return plan

    async def _response(
        self,
        session: AsyncSession,
        incident: IncidentReport,
        plan: CapaPlan,
        profile: UserProfile,
    ) -> EffectivenessResponse:
        incidents = self._incidents(session)
        capa = self._capa(session)
        rca = self._rca(session)
        row = await incidents.get_row(incident.incident_id)
        assert row is not None
        actions = [r["action"] for r in await capa.list_actions(plan.rca_id)]
        eval_rows = await capa.list_eval_batches(plan.rca_id)
        eval_orders = list(dict.fromkeys(b["order_id"] for b in eval_rows))
        before_orders = await capa.previous_order_ids(
            incident.order_id, incident.step_no, limit=CHART_BEFORE
        )
        points = await capa.batch_points(
            [*before_orders, incident.order_id, *eval_orders], incident.step_no
        )
        causes = await rca.list_root_causes(plan.rca_id)
        sources = await rca.list_data_sources(plan.rca_id)
        context = await self._build_context(session, incident.incident_id, eval_orders)
        current = await capa.get_review(plan.capa_id)
        review = current["review"] if current else None
        reviewer_name = current["reviewer_name"] if current else None

        documents = wf.report_documents(row)
        assignees = {"engineer_id": incident.engineer_id, "qa_id": incident.qa_id}
        pending = _pending(actions)
        actions_done = bool(actions) and not pending
        eval_batch_nos = [p["batch_no"] for p in points if p["order_id"] in eval_orders]
        capa_running = await self._capa_running(session, plan.rca_id)

        def phase(order_id: int) -> Any:
            if order_id == incident.order_id:
                return "일탈"
            return "조치 후" if order_id in eval_orders else "조치 전"

        return EffectivenessResponse(
            incident_id=incident.incident_id,
            capa_id=plan.capa_id,
            capa_no=plan.capa_no,
            product_code=row["product_code"],
            batch_no=row["batch_no"],
            status=incident.status,
            status_label=documents[3].status_label,
            updated_at=incident.updated_at,
            can_edit=wf.can_do(profile, _EDIT, incident.status, **assignees),
            can_approve=actions_done
            and not capa_running
            and wf.can_do(profile, _APPROVE, incident.status, **assignees),
            actions_done=actions_done,
            pending_actions=pending,
            capa_running=capa_running,
            missing_fields=wf.missing({f: getattr(review, f, None) for f in REQUIRED_FIELDS}),
            documents=documents,
            yield_chart=[
                YieldPoint(
                    batch_no=p["batch_no"],
                    order_id=p["order_id"],
                    phase=phase(p["order_id"]),
                    yield_pct=p["yield_pct"],
                    yield_lower_limit=p["yield_lower_limit"],
                    work_end=p["work_end"],
                )
                for p in points
            ],
            applied_actions=[
                AppliedAction(
                    action_id=wf.action_code(a.action_type, a.cause_no),
                    action_type=a.action_type,
                    cause_label=f"R{a.cause_no}",
                    action_desc=a.action_desc,
                    status=a.status,
                    actual_done_date=a.actual_done_date,
                    criteria_basis=a.criteria_basis,  # type: ignore[arg-type]
                    effectiveness=a.effectiveness,  # type: ignore[arg-type]
                )
                for a in actions
            ],
            recurrence=await self._recurrence(session, incident.incident_id, context, eval_orders)
            if review
            else None,
            metrics=_metrics(context, sources, causes, actions, row["batch_no"], eval_batch_nos),
            evidence=_evidence(points, incident, eval_orders, row),
            review=EffectivenessReview(
                evidence_summary=review.evidence_summary if review else None,
                review_opinion=review.review_opinion if review else None,
                overall_judgment=review.overall_judgment if review else None,  # type: ignore[arg-type]
                reviewer=(
                    PersonRef(person_id=review.reviewer_id, person_name=reviewer_name)
                    if review and review.reviewer_id is not None
                    else None
                ),
                approved_at=review.approved_at if review else None,
                updated_at=review.updated_at if review else None,
            ),
        )

    async def _recurrence(
        self,
        session: AsyncSession,
        incident_id: int,
        context: InvestigationContext | None,
        eval_orders: list[int],
    ) -> Recurrence | None:
        """평가 때와 같은 조치 후 배치 행으로 재발 확인을 다시 계산한다 (`evaluation.assess`)."""
        if context is None:
            return None
        rows = await self._context(session).list_next_batches(
            incident_id, limit=evaluation.MAX_EVAL_BATCHES
        )
        facts = evaluation.assess(context.focus, [r for r in rows if r["order_id"] in eval_orders])
        return Recurrence(effectiveness=facts.effectiveness, reason=facts.reason)

    async def _build_context(
        self, session: AsyncSession, incident_id: int, eval_orders: list[int]
    ) -> InvestigationContext | None:
        """지표 카드용 분석 표 (일탈 배치 + 조치 후 배치). 만들 수 없으면 카드 없이 보여 준다."""
        try:
            return await self._context(session).build_context(
                incident_id, include_order_ids=eval_orders
            )
        except (IncidentNotFoundError, BatchDataNotFoundError) as exc:
            logger.warning(
                "effectiveness context unavailable",
                extra={"incident_id": incident_id, "error_type": type(exc).__name__},
            )
            return None


def _pending(actions: list[CapaAction]) -> list[str]:
    """아직 완료되지 않은 조치 ID."""
    return [
        wf.action_code(a.action_type, a.cause_no) for a in actions if a.status != CAPA_ACTION_DONE
    ]


def _value(context: InvestigationContext, variable: str, batch_no: str) -> float | None:
    if batch_no not in context.table.row_ids:
        return None
    return context.table.features[variable][context.table.row_ids.index(batch_no)]


def _metrics(
    context: InvestigationContext | None,
    sources: list[Any],
    causes: list[RcaRootCause],
    actions: list[CapaAction],
    focus_batch: str,
    eval_batches: list[str],
) -> list[MetricCard]:
    """채택된 근본원인(R*)과 관련된 조사 데이터 변수마다 카드 1개 (영향을 준 인자 순서)."""
    if context is None:
        return []
    adopted = {f"R{c.cause_no}" for c in causes}
    criteria: dict[str, list[str]] = {}
    for a in actions:
        if a.action_type == CORRECTIVE:
            criteria.setdefault(f"R{a.cause_no}", []).append(a.acceptance_criteria)
    cards: list[MetricCard] = []
    seen: set[str] = set()
    for s in sources:
        related = [x for x in wf.related_causes(s.related_causes) if x in adopted]
        variable = s.variable_name
        if not related or not variable or variable in seen:
            continue
        if variable not in context.table.features:
            continue
        seen.add(variable)
        info = context.variables[variable]
        after_values = [
            BatchValue(batch_no=b, value=_value(context, variable, b)) for b in eval_batches
        ]
        present = [v.value for v in after_values if v.value is not None]
        cards.append(
            MetricCard(
                variable=variable,
                label=info.label,
                unit=info.unit,
                category_6m=info.category_6m,
                cause_labels=related,
                before=_value(context, variable, focus_batch),
                after=statistics.fmean(present) if present else None,
                after_batches=after_values,
                acceptance_criteria=[c for label in related for c in criteria.get(label, [])],
            )
        )
    return cards


def _detail(*parts: tuple[str, Any, str]) -> str | None:
    """값이 있는 항목만 잇는다 ("불량 None" 대신 생략). 전부 없으면 null."""
    shown = [f"{name} {value}{unit}" for name, value, unit in parts if value is not None]
    return ", ".join(shown) or None


def _evidence(
    points: list[dict[str, Any]],
    incident: IncidentReport,
    eval_orders: list[int],
    row: dict[str, Any],
) -> list[EvidenceItem]:
    """근거 자료: 일탈·조치 후 배치의 수율·손실 기록, RCA 보고서."""
    items: list[EvidenceItem] = []
    for p in points:
        if p["order_id"] != incident.order_id and p["order_id"] not in eval_orders:
            continue
        ref = f"br_step:{p['batch_no']}:{incident.step_no}"
        items.append(
            EvidenceItem(
                kind="batch_record",
                label=f"{p['batch_no']} {row['process_name']} 수율 기록",
                ref=ref,
                detail=_detail(
                    ("수율", p["yield_pct"], "%"), ("하한", p["yield_lower_limit"], "%")
                ),
            )
        )
        items.append(
            EvidenceItem(
                kind="loss_record",
                label=f"{p['batch_no']} {row['process_name']} 손실 기록",
                ref=f"{ref}:loss",
                detail=_detail(
                    ("시동 폐기", p["startup_waste_count"], ""), ("불량", p["reject_count"], "")
                ),
            )
        )
    if row["rca_no"]:
        items.append(
            EvidenceItem(
                kind="rca_report",
                label=f"RCA 보고서 {row['rca_no']}",
                ref=f"rca:{incident.incident_id}",
            )
        )
    return items
