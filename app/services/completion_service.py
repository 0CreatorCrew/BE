"""완료보고서 상세·편집·작성 완료(사건 종결) (화면: 완료 보고서, 품질 담당자).

- 초안은 유효성 평가 완료 때 만들어진다 (`EffectivenessService.approve`). 없으면 404.
- 편집: 5절 QA 검토(최종 처분·QA 검토 의견)만. 이 배치의 품질 담당자, '완료보고서 작성 중'에서만.
- 작성 완료: CAPA 보고서 승인(아니면 409)·필수 칸 확인 → QA 승인자·승인 일시 → 사건 '완료'(종결)
  + 공정 엔지니어에게 `완료보고서 승인` 알림. 이후 모든 보고서는 읽기 전용.
"""

import logging
from collections.abc import Callable

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    CapaConflictError,
    ReportIncompleteError,
    ReportInputError,
    ReportNotFoundError,
)
from app.db import Database
from app.models import CapaPlan, CompletionReport, IncidentReport
from app.repositories.capa_repository import CapaRepository
from app.repositories.completion_repository import CompletionRepository
from app.repositories.incident_repository import IncidentRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.auth import UserProfile
from app.schemas.completion import (
    CompletionAction,
    CompletionActionSection,
    CompletionBasicSection,
    CompletionCause,
    CompletionCauseSection,
    CompletionQaSection,
    CompletionResponse,
    CompletionSections,
    CompletionUpdate,
    CompletionYieldSection,
    LinkedDocument,
)
from app.schemas.incident import IncidentLossItem, PersonRef
from app.schemas.notification import COMPLETION_APPROVED, TYPE_LABELS
from app.services import report_workflow as wf
from app.services.incident_report_service import actual_yield, judge
from app.services.notification_service import notify_report
from app.services.report_access import lock_for

logger = logging.getLogger(__name__)

QA_FIELDS = ("final_disposition", "qa_review_comment")
"""편집할 수 있고, 작성 완료 전에 채워야 하는 칸."""

_EDIT = wf.EDIT_STEPS["completion"]
_APPROVE = wf.APPROVE_STEPS["completion.approve"]

type Factory[T] = Callable[[AsyncSession], T]


class CompletionService:
    def __init__(
        self,
        database: Database,
        *,
        incident_repository: Factory[IncidentRepository] = IncidentRepository,
        completion_repository: Factory[CompletionRepository] = CompletionRepository,
        rca_repository: Factory[RcaRepository] = RcaRepository,
        capa_repository: Factory[CapaRepository] = CapaRepository,
    ) -> None:
        self._database = database
        self._incidents = incident_repository
        self._completion = completion_repository
        self._rca = rca_repository
        self._capa = capa_repository

    async def get(self, incident_id: int, profile: UserProfile) -> CompletionResponse:
        async with self._database.transaction() as session:
            incident = await self._incidents(session).get(incident_id)
            if incident is None:
                raise ReportNotFoundError(incident_id, "사건")
            report = await self._report(session, incident_id)
            return await self._response(session, incident, report, profile)

    async def update(
        self, incident_id: int, request: CompletionUpdate, profile: UserProfile
    ) -> CompletionResponse:
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            incident = await lock_for(incidents, incident_id, profile, _EDIT, "완료보고서 저장")
            report = await self._report(session, incident_id)
            fields = request.model_fields_set & set(QA_FIELDS)
            if any(getattr(request, f) is None for f in fields):
                raise ReportInputError(f"비울 수 없는 칸입니다: {', '.join(sorted(fields))}")
            changes = {
                f: getattr(request, f)
                for f in sorted(fields)
                if getattr(request, f) != getattr(report, f)
            }
            if changes:
                await self._completion(session).update(incident_id, changes)
                await incidents.update_incident(incident_id, {})
                await session.refresh(incident)
                await session.refresh(report)
                logger.info(
                    "completion report saved",
                    extra={"incident_id": incident_id, "fields": len(changes)},
                )
            return await self._response(session, incident, report, profile)

    async def approve(self, incident_id: int, profile: UserProfile) -> CompletionResponse:
        """작성 완료 → QA 종결 승인 → 사건 '완료'."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            incident = await lock_for(
                incidents, incident_id, profile, _APPROVE, "완료보고서 작성 완료"
            )
            report = await self._report(session, incident_id)
            if not _capa_report_approved(await self._capa(session).get_plan(incident_id)):
                raise CapaConflictError(
                    "CAPA 보고서를 승인한 뒤 완료보고서를 승인할 수 있습니다.",
                    code="capa_report_pending",
                )
            missing = wf.missing({f: getattr(report, f) for f in QA_FIELDS})
            if missing:
                raise ReportIncompleteError(missing)
            await self._completion(session).update(
                incident_id,
                {"qa_approver_id": profile.person_id, "qa_approved_at": func.localtimestamp()},
            )
            assert _APPROVE.next_status is not None
            await incidents.update_incident(incident_id, {"status": _APPROVE.next_status})
            await session.refresh(incident)
            await session.refresh(report)
            await notify_report(
                session, incident, COMPLETION_APPROVED, report.completion_no, [incident.engineer_id]
            )
            logger.info(
                "incident closed",
                extra={"incident_id": incident_id, "status": _APPROVE.next_status},
            )
            return await self._response(session, incident, report, profile)

    async def _report(self, session: AsyncSession, incident_id: int) -> CompletionReport:
        report = await self._completion(session).get(incident_id)
        if report is None:
            raise ReportNotFoundError(incident_id, "완료보고서")
        return report

    async def _response(
        self,
        session: AsyncSession,
        incident: IncidentReport,
        report: CompletionReport,
        profile: UserProfile,
    ) -> CompletionResponse:
        incidents = self._incidents(session)
        rca_repo = self._rca(session)
        capa = self._capa(session)
        row = await incidents.get_row(incident.incident_id)
        extras = await incidents.get_report_extras(incident.incident_id)
        assert row is not None and extras is not None
        losses = await incidents.list_losses(incident.incident_id)
        rca = await rca_repo.get_report(incident.incident_id)
        causes = await rca_repo.list_root_causes(rca.rca_id) if rca else []
        plan = await capa.get_plan(incident.incident_id)
        actions = [r["action"] for r in await capa.list_actions(plan.rca_id)] if plan else []
        review_row = await capa.get_review(plan.capa_id) if plan else None
        review = review_row["review"] if review_row else None
        documents = wf.report_documents(row)
        assignees = {"engineer_id": incident.engineer_id, "qa_id": incident.qa_id}
        writer_name = await incidents.person_name(report.writer_id)
        approver_name = (
            await incidents.person_name(report.qa_approver_id)
            if report.qa_approver_id is not None
            else None
        )
        actual = actual_yield(incident, extras["recorded_yield_pct"])
        missing = wf.missing({f: getattr(report, f) for f in QA_FIELDS})
        return CompletionResponse(
            incident_id=incident.incident_id,
            completion_no=report.completion_no,
            status=incident.status,
            status_label=documents[4].status_label,
            updated_at=incident.updated_at,
            can_edit=wf.can_do(profile, _EDIT, incident.status, **assignees),
            can_approve=_capa_report_approved(plan)
            and wf.can_do(profile, _APPROVE, incident.status, **assignees),
            missing_fields=missing,
            documents=documents,
            sections=CompletionSections(
                basic=CompletionBasicSection(
                    completion_no=report.completion_no,
                    product_code=extras["product_code"],
                    product_name=extras["product_name"],
                    batch_no=extras["batch_no"],
                    process_name=extras["process_name"],
                    equipment_name=extras["equipment_name"],
                    incident_type=incident.incident_type,
                    incident_type_label=TYPE_LABELS.get(
                        incident.incident_type, incident.incident_type
                    ),
                    department=incident.department,
                    occurred_from=incident.occurred_from,
                    occurred_to=incident.occurred_to,
                    discovered_at=incident.discovered_at,
                    reported_at=incident.reported_at,
                    reporter=(
                        PersonRef(
                            person_id=incident.reporter_id, person_name=extras["reporter_name"]
                        )
                        if incident.reporter_id is not None
                        else None
                    ),
                    linked_documents=[
                        LinkedDocument(kind="incident", document_no=incident.incident_no),
                        LinkedDocument(kind="rca", document_no=row["rca_no"]),
                        LinkedDocument(kind="capa", document_no=row["capa_no"]),
                    ],
                ),
                yield_detail=CompletionYieldSection(
                    occurrence_detail=incident.occurrence_detail,
                    actual_yield_pct=actual,
                    recorded_yield_pct=extras["recorded_yield_pct"],
                    yield_lower_limit=incident.yield_lower_limit,
                    yield_upper_limit=incident.yield_upper_limit,
                    judgment=judge(actual, incident.yield_lower_limit, incident.yield_upper_limit),
                    compare_avg_yield=incident.compare_avg_yield,
                    losses=[
                        IncidentLossItem(loss_type=x.loss_type, loss_mass_kg=x.loss_mass_kg)
                        for x in losses
                    ],
                ),
                causes=CompletionCauseSection(
                    rca_no=rca.rca_no if rca else None,
                    observed_problem=rca.observed_problem if rca else None,
                    root_causes=[
                        CompletionCause(
                            label=f"R{c.cause_no}",
                            category_6m=c.category_6m,
                            cause_desc=c.cause_desc,
                        )
                        for c in causes
                    ],
                    limitations=rca.limitations if rca else None,
                ),
                actions=CompletionActionSection(
                    capa_no=plan.capa_no if plan else None,
                    actions=[
                        CompletionAction(
                            action_id=wf.action_code(a.action_type, a.cause_no),
                            action_type=a.action_type,
                            action_desc=a.action_desc,
                            status=a.status,
                            actual_done_date=a.actual_done_date,
                        )
                        for a in actions
                    ],
                    overall_judgment=review.overall_judgment if review else None,
                    review_opinion=review.review_opinion if review else None,
                ),
                qa_review=CompletionQaSection(
                    filled=not missing,
                    final_disposition=report.final_disposition or None,
                    qa_review_comment=report.qa_review_comment or None,
                    writer=PersonRef(person_id=report.writer_id, person_name=writer_name),
                    written_at=report.written_at,
                    qa_approver=(
                        PersonRef(person_id=report.qa_approver_id, person_name=approver_name)
                        if report.qa_approver_id is not None
                        else None
                    ),
                    qa_approved_at=report.qa_approved_at,
                ),
            ),
        )


def _capa_report_approved(plan: CapaPlan | None) -> bool:
    """유효성 평가 뒤의 CAPA 보고서 승인을 마쳤는지 (`CapaService.approve_report`)."""
    return plan is not None and plan.report_approved_at is not None
