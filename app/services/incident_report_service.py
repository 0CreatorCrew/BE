"""발생보고서 상세·편집·승인 (화면: 발생 보고서).

트랜잭션: 승인은 커밋된 뒤에 RCA를 시작해야 한다(`RcaService.start`가 같은 사건을 FOR UPDATE로
잠근다). 그래서 요청 단위 세션 대신 호출마다 `Database.transaction()`으로 짧게 연다.
"""

import logging
from collections.abc import Callable
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AppError,
    ReportIncompleteError,
    ReportInputError,
    ReportNotFoundError,
)
from app.db import Database
from app.models import IncidentReport
from app.repositories.incident_repository import IncidentRepository
from app.schemas.auth import UserProfile
from app.schemas.incident import (
    IncidentActionSection,
    IncidentApproveRequest,
    IncidentApproveResponse,
    IncidentBasicSection,
    IncidentLossItem,
    IncidentOccurrenceSection,
    IncidentQualitySection,
    IncidentReportResponse,
    IncidentReportSections,
    IncidentReportUpdate,
    IncidentYieldBasisSection,
    PersonRef,
    YieldJudgment,
)
from app.schemas.notification import TYPE_LABELS
from app.schemas.rca import RcaRunAccepted, RcaStartRequest
from app.services import report_workflow as wf
from app.services.rca_service import RcaService
from app.services.report_access import lock_for

logger = logging.getLogger(__name__)

type RepositoryFactory = Callable[[AsyncSession], IncidentRepository]

REQUIRED_FIELDS = (
    "reported_at",
    "department",
    "reporter_id",
    "initial_action",
    "initial_action_from",
    "initial_action_person_id",
    "disposition",
)
"""승인 전에 채워야 하는 칸 (schema.sql: '승인 전에 앱에서 필수 확인')."""

NOT_NULL_FIELDS = frozenset(
    {
        "occurred_from",
        "discovered_at",
        "occurrence_detail",
        "process_boundary",
        "yield_calc_basis",
        "initial_action_done",
    }
)
"""DB에서 NOT NULL인 칸. null로 바꿀 수 없다."""

_EDIT = wf.EDIT_STEPS["incident"]
_APPROVE = wf.APPROVE_STEPS["incident.approve"]


class IncidentReportService:
    def __init__(
        self,
        database: Database,
        rca_service: RcaService,
        *,
        repository_factory: RepositoryFactory = IncidentRepository,
    ) -> None:
        self._database = database
        self._rca = rca_service
        self._repository = repository_factory

    async def get(self, incident_id: int, profile: UserProfile) -> IncidentReportResponse:
        async with self._database.transaction() as session:
            repo = self._repository(session)
            incident = await repo.get(incident_id)
            if incident is None:
                raise ReportNotFoundError(incident_id, "발생보고서")
            return await _response(repo, incident, profile)

    async def update(
        self, incident_id: int, request: IncidentReportUpdate, profile: UserProfile
    ) -> IncidentReportResponse:
        """보낸 칸 중 실제로 바뀐 칸만 저장한다. 바뀐 칸이 있으면 version이 올라간다."""
        fields = request.model_fields_set - {"version", "losses"}
        nulls = sorted(f for f in fields if f in NOT_NULL_FIELDS and getattr(request, f) is None)
        if nulls:
            raise ReportInputError(f"비울 수 없는 칸입니다: {', '.join(nulls)}")
        async with self._database.transaction() as session:
            repo = self._repository(session)
            incident = await lock_for(
                repo,
                incident_id,
                profile,
                _EDIT,
                "발생보고서 저장",
                version=request.version,
            )

            changes = {
                f: getattr(request, f)
                for f in sorted(fields)
                if getattr(request, f) != getattr(incident, f)
            }
            await _check_people(
                repo,
                [changes[f] for f in ("reporter_id", "initial_action_person_id") if changes.get(f)],
            )
            losses_changed = False
            if "losses" in request.model_fields_set:
                new = [(x.loss_type, x.loss_mass_kg) for x in request.losses or []]
                old = [(x.loss_type, x.loss_mass_kg) for x in await repo.list_losses(incident_id)]
                losses_changed = new != old
                if losses_changed:
                    await repo.replace_losses(incident_id, new)

            if changes or losses_changed:
                await repo.update_incident(incident_id, changes)
                await session.refresh(incident)
                logger.info(
                    "incident report saved",
                    extra={
                        "incident_id": incident_id,
                        "fields": len(changes) + int(losses_changed),
                    },
                )
            return await _response(repo, incident, profile)

    async def approve(
        self, incident_id: int, request: IncidentApproveRequest, profile: UserProfile
    ) -> IncidentApproveResponse:
        """승인 → 'RCA 진행 중' 커밋 → RCA Agent 자동 시작.

        이미 승인했지만 RCA가 끝나지 못했으면(실패·취소) 승인은 그대로 두고 RCA만 다시 시작한다.
        """
        self._rca.validate_model(request.model)
        rca_request = RcaStartRequest(model=request.model)
        end_user = RcaService.resolve_end_user(str(profile.person_id))

        approved = await self._approved_in_rca(incident_id, profile)
        if approved is not None:
            # 그 사이 끝난 분석을 덮어쓰지 않게 'RCA 진행 중'만 허용한다. 실행 중이면 409.
            restarted = await self._rca.start(
                incident_id, rca_request, end_user, statuses=(wf.RCA_RUNNING,)
            )
            logger.info("rca restarted by approval", extra={"incident_id": incident_id})
            return approved.model_copy(update={"rca": restarted})

        async with self._database.transaction() as session:
            repo = self._repository(session)
            incident = await lock_for(
                repo,
                incident_id,
                profile,
                _APPROVE,
                "발생보고서 승인",
                version=request.version,
            )
            missing = wf.missing({f: getattr(incident, f) for f in REQUIRED_FIELDS})
            if missing:
                raise ReportIncompleteError(missing)
            assert _APPROVE.next_status is not None
            version = await repo.update_incident(
                incident_id,
                {
                    "status": _APPROVE.next_status,
                    "approver_id": profile.person_id,
                    "approved_at": func.clock_timestamp(),
                },
            )
            await session.refresh(incident)
            approved_at = incident.approved_at
        assert approved_at is not None
        logger.info(
            "incident report approved",
            extra={"incident_id": incident_id, "status": _APPROVE.next_status},
        )

        rca: RcaRunAccepted | None = None
        rca_error: str | None = None
        try:
            rca = await self._rca.start(incident_id, rca_request, end_user)
        except AppError as exc:  # 승인은 커밋됨. 승인을 다시 호출하면 RCA만 시작한다
            rca_error = str(exc)
            logger.warning(
                "rca auto start failed",
                extra={"incident_id": incident_id, "error_type": type(exc).__name__},
            )
        return IncidentApproveResponse(
            incident_id=incident_id,
            status=_APPROVE.next_status,
            version=version,
            approved_at=approved_at,
            approver=PersonRef(person_id=profile.person_id, person_name=profile.person_name),
            rca=rca,
            rca_error=rca_error,
        )

    async def _approved_in_rca(
        self, incident_id: int, profile: UserProfile
    ) -> IncidentApproveResponse | None:
        """승인이 끝나 'RCA 진행 중'인 사건이면 그 승인 내용 (담당자가 아니면 403). 아니면 None.

        발생보고서를 고칠 수 없는 상태라 version은 비교하지 않는다. 처음 보낸 승인 요청을
        그대로 다시 보낼 수 있다.
        """
        async with self._database.transaction() as session:
            repo = self._repository(session)
            incident = await repo.get(incident_id)
            if incident is None or not _is_approved_in_rca(incident):
                return None
            assert incident.approver_id is not None and incident.approved_at is not None
            wf.require_assignee(
                profile, _APPROVE.role, engineer_id=incident.engineer_id, qa_id=incident.qa_id
            )
            return IncidentApproveResponse(
                incident_id=incident_id,
                status=incident.status,
                version=incident.updated_at,
                approved_at=incident.approved_at,
                approver=PersonRef(
                    person_id=incident.approver_id,
                    person_name=await repo.person_name(incident.approver_id),
                ),
                rca=None,
                rca_error=None,
            )


def _is_approved_in_rca(incident: IncidentReport) -> bool:
    """승인이 끝났고 RCA 분석 단계인 사건. 실행이 멈췄으면 승인을 다시 호출해 재시작한다."""
    return (
        incident.status == wf.RCA_RUNNING
        and incident.approver_id is not None
        and incident.approved_at is not None
    )


async def _check_people(repo: IncidentRepository, person_ids: list[int]) -> None:
    if not person_ids:
        return
    unknown = sorted(set(person_ids) - await repo.existing_people(person_ids))
    if unknown:
        raise ReportInputError(f"없는 사람입니다: {', '.join(map(str, unknown))}")


def _person(person_id: int | None, name: str | None) -> PersonRef | None:
    return PersonRef(person_id=person_id, person_name=name) if person_id is not None else None


def _filled(*values: object) -> bool:
    return not wf.missing({str(i): v for i, v in enumerate(values)})


def actual_yield(incident: IncidentReport, recorded: Decimal | None) -> Decimal | None:
    """대상 수율. MASS는 회수 ÷ 투입 × 100 (둘 중 하나라도 없으면 판정 대기), COUNT는 공정 기록."""
    if incident.yield_calc_basis == "COUNT":
        return recorded
    if incident.input_mass_kg and incident.recovered_mass_kg is not None:
        return round(incident.recovered_mass_kg / incident.input_mass_kg * 100, 3)
    return None


def judge(value: Decimal | None, lower: Decimal, upper: Decimal | None) -> YieldJudgment:
    if value is None:
        return "판정 대기"
    if value < lower:
        return "하한 미달"
    if upper is not None and value > upper:
        return "상한 초과"
    return "범위 내"


async def _response(
    repo: IncidentRepository, incident: IncidentReport, profile: UserProfile
) -> IncidentReportResponse:
    extras = await repo.get_report_extras(incident.incident_id)
    if extras is None:  # 배치·공정 기록이 없는 사건 (FK로 막히지만 방어)
        raise ReportNotFoundError(incident.incident_id, "배치 기록")
    losses = await repo.list_losses(incident.incident_id)
    assignees = {"engineer_id": incident.engineer_id, "qa_id": incident.qa_id}
    row = await repo.get_row(incident.incident_id)
    assert row is not None
    documents = wf.report_documents(row)
    recorded = extras["recorded_yield_pct"]
    actual = actual_yield(incident, recorded)
    can_edit = wf.can_do(profile, _EDIT, incident.status, **assignees)
    can_approve = wf.can_do(profile, _APPROVE, incident.status, **assignees)
    if _is_approved_in_rca(incident) and row["rca_run_status"] != "running":
        # 승인을 다시 호출해 RCA를 다시 시작할 수 있다
        can_approve = wf.is_assignee(profile, _APPROVE.role, **assignees)
    return IncidentReportResponse(
        incident_id=incident.incident_id,
        incident_no=incident.incident_no,
        status=incident.status,
        status_label=documents[0].status_label,
        version=incident.updated_at,
        can_edit=can_edit,
        can_approve=can_approve,
        missing_fields=wf.missing({f: getattr(incident, f) for f in REQUIRED_FIELDS}),
        approver=_person(incident.approver_id, extras["approver_name"]),
        approved_at=incident.approved_at,
        documents=documents,
        sections=IncidentReportSections(
            basic=IncidentBasicSection(
                filled=_filled(incident.reported_at, incident.department, incident.reporter_id),
                occurred_from=incident.occurred_from,
                occurred_to=incident.occurred_to,
                discovered_at=incident.discovered_at,
                reported_at=incident.reported_at,
                reporter=_person(incident.reporter_id, extras["reporter_name"]),
                product_code=extras["product_code"],
                product_name=extras["product_name"],
                batch_no=extras["batch_no"],
                process_name=extras["process_name"],
                equipment_name=extras["equipment_name"],
                incident_type=incident.incident_type,
                incident_type_label=TYPE_LABELS.get(incident.incident_type, incident.incident_type),
                department=incident.department,
            ),
            occurrence=IncidentOccurrenceSection(
                filled=_filled(incident.occurrence_detail, incident.field_check_result),
                occurrence_detail=incident.occurrence_detail,
                field_check_result=incident.field_check_result,
                input_mass_kg=incident.input_mass_kg,
                recovered_mass_kg=incident.recovered_mass_kg,
                losses=[
                    IncidentLossItem(loss_type=x.loss_type, loss_mass_kg=x.loss_mass_kg)
                    for x in losses
                ],
                compare_batch_count=incident.compare_batch_count,
                compare_avg_yield=incident.compare_avg_yield,
                actual_yield_pct=actual,
                yield_diff_pct=(
                    actual - incident.compare_avg_yield
                    if actual is not None and incident.compare_avg_yield is not None
                    else None
                ),
            ),
            yield_basis=IncidentYieldBasisSection(
                filled=_filled(incident.process_boundary),
                process_boundary=incident.process_boundary,
                yield_calc_basis=incident.yield_calc_basis,
                yield_lower_limit=incident.yield_lower_limit,
                yield_upper_limit=incident.yield_upper_limit,
                actual_yield_pct=actual,
                recorded_yield_pct=recorded,
                judgment=judge(actual, incident.yield_lower_limit, incident.yield_upper_limit),
            ),
            quality_impact=IncidentQualitySection(
                filled=_filled(incident.initial_assessment),
                initial_assessment=incident.initial_assessment,
            ),
            initial_action=IncidentActionSection(
                filled=_filled(
                    incident.initial_action,
                    incident.initial_action_from,
                    incident.initial_action_person_id,
                    incident.disposition,
                ),
                initial_action=incident.initial_action,
                initial_action_from=incident.initial_action_from,
                initial_action_to=incident.initial_action_to,
                initial_action_done=incident.initial_action_done,
                initial_action_person=_person(
                    incident.initial_action_person_id, extras["initial_action_person_name"]
                ),
                disposition=incident.disposition,
                disposition_note=incident.disposition_note,
            ),
        ),
    )
