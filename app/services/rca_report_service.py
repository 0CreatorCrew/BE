"""RCA 보고서 상세·편집·품질 담당자에게 보내기·승인 (화면: RCA 보고서 편집 / 품질 담당자 검토).

- 편집: 이 배치의 공정 엔지니어, 'RCA 보고서 작성 중'에서만. 바뀐 칸만 저장하고
  `rca_report_field_edit`에 고친 사람·일시를 남긴다 (다시 분석해도 그 칸은 덮어쓰지 않는다).
- 보내기: 필수 칸 확인 → 'RCA 보고서 검토 중' + 이 배치의 품질 담당자에게 알림 1건 (같은 트랜잭션).
- 승인: 이 배치의 품질 담당자 → 'CAPA 보고서 작성 중'.

version은 사건(`incident_report.updated_at`)의 것을 쓴다 (보고서 관리 공통 규칙).
"""

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ReportIncompleteError, ReportInputError, ReportNotFoundError
from app.db import Database
from app.models import IncidentReport, RcaReport
from app.repositories.incident_repository import IncidentRepository
from app.repositories.notification_repository import NotificationRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.auth import UserProfile
from app.schemas.incident import PersonRef, ReportApproveRequest
from app.schemas.notification import RCA_REPORT
from app.schemas.rca_agent import CATEGORY_ORDER
from app.schemas.rca_report import (
    FishboneCategory,
    FiveWhyChain,
    HypothesisItem,
    RcaBasicSection,
    RcaFishboneSection,
    RcaFiveWhySection,
    RcaObservedSection,
    RcaReportResponse,
    RcaReportSections,
    RcaReportUpdate,
    RcaRootCauseSection,
    RcaUndeterminedSection,
    ReportField,
    RootCauseItem,
    WhyItem,
)
from app.services import report_workflow as wf
from app.services.notification_service import build_report_text
from app.services.report_access import lock_for

logger = logging.getLogger(__name__)

REPORT_FIELDS = (
    "department",
    "investigation_scope",
    "observed_problem",
    "five_why",
    "other_hypotheses",
    "limitations",
    "evidence_ref",
)
"""rca_report에서 공정 엔지니어가 고칠 수 있는 칸."""

REQUIRED_FIELDS = ("department", "investigation_scope", "observed_problem")
"""품질 담당자에게 보내기 전에 채워야 하는 칸 (schema.sql 코멘트)."""

MAX_LENGTH = {"department": 50}
_CAUSE_KEY = re.compile(r"^root_cause:(\d+):(cause_desc|adoption_evidence)$")
_LOCKED_HINT = "adoption_evidence, hypotheses and 5 Why rows come from the analysis"

_EDIT = wf.EDIT_STEPS["rca"]
_SUBMIT = wf.APPROVE_STEPS["rca.submit"]
_APPROVE = wf.APPROVE_STEPS["rca.approve"]

type Factory[T] = Callable[[AsyncSession], T]


class RcaReportService:
    def __init__(
        self,
        database: Database,
        *,
        incident_repository: Factory[IncidentRepository] = IncidentRepository,
        rca_repository: Factory[RcaRepository] = RcaRepository,
        notification_repository: Factory[NotificationRepository] = NotificationRepository,
        on_approved: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        """`on_approved(incident_id)`: 승인이 커밋된 뒤 부른다 (CAPA Agent 자동 시작)."""
        self._database = database
        self._on_approved = on_approved
        self._incidents = incident_repository
        self._rca = rca_repository
        self._notifications = notification_repository

    async def get(self, incident_id: int, profile: UserProfile) -> RcaReportResponse:
        async with self._database.transaction() as session:
            incident = await self._incidents(session).get(incident_id)
            if incident is None:
                raise ReportNotFoundError(incident_id, "Incident")
            report = await self._report(session, incident_id)
            return await self._response(session, incident, report, profile)

    async def update(
        self, incident_id: int, request: RcaReportUpdate, profile: UserProfile
    ) -> RcaReportResponse:
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            rca = self._rca(session)
            incident = await lock_for(
                incidents,
                incident_id,
                profile,
                _EDIT,
                "edit the RCA report",
                version=request.version,
            )
            report = await self._report(session, incident_id)
            causes = {c.cause_no: c for c in await rca.list_root_causes(report.rca_id)}

            report_changes: dict[str, Any] = {}
            cause_changes: dict[int, str] = {}
            for key, value in request.fields.items():
                if key in REPORT_FIELDS:
                    _check_length(key, value)
                    if value != getattr(report, key):
                        report_changes[key] = value
                    continue
                match = _CAUSE_KEY.match(key)
                if match is None:
                    raise ReportInputError(f"Unknown or locked field: {key} ({_LOCKED_HINT})")
                cause_no, column = int(match[1]), match[2]
                if column != "cause_desc":
                    raise ReportInputError(f"Locked field: {key} ({_LOCKED_HINT})")
                if cause_no not in causes:
                    raise ReportInputError(f"Unknown root cause: {key}")
                if value is None or not value.strip():
                    raise ReportInputError(f"Root cause description cannot be empty: {key}")
                if value != causes[cause_no].cause_desc:
                    cause_changes[cause_no] = value

            if report_changes or cause_changes:
                await rca.update_report_fields(report.rca_id, report_changes)
                for cause_no, desc in cause_changes.items():
                    await rca.update_cause_desc(report.rca_id, cause_no, desc)
                await rca.record_field_edits(
                    report.rca_id,
                    [*report_changes, *(f"root_cause:{n}:cause_desc" for n in cause_changes)],
                    profile.person_id,
                )
                await incidents.update_incident(incident_id, {})
                await session.refresh(incident)
                await session.refresh(report)
                logger.info(
                    "rca report saved",
                    extra={
                        "incident_id": incident_id,
                        "fields": len(report_changes) + len(cause_changes),
                    },
                )
            return await self._response(session, incident, report, profile)

    async def submit(
        self, incident_id: int, request: ReportApproveRequest, profile: UserProfile
    ) -> RcaReportResponse:
        """품질 담당자에게 보내기: 'RCA 보고서 검토 중' + 그 배치의 품질 담당자에게 알림."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            incident = await lock_for(
                incidents,
                incident_id,
                profile,
                _SUBMIT,
                "submit the RCA report",
                version=request.version,
            )
            report = await self._report(session, incident_id)
            missing = wf.missing({f: getattr(report, f) for f in REQUIRED_FIELDS})
            if incident.qa_id is None:
                missing.append("qa_id")
            if missing:
                raise ReportIncompleteError(missing)
            if report.ended_at is None:
                await self._rca(session).update_report_fields(
                    report.rca_id, {"ended_at": func.localtimestamp()}
                )
            assert _SUBMIT.next_status is not None
            await incidents.update_incident(incident_id, {"status": _SUBMIT.next_status})
            row = await incidents.get_row(incident_id)
            assert row is not None
            title, summary = build_report_text(
                batch_no=row["batch_no"],
                process_name=row["process_name"],
                document_no=report.rca_no,
            )
            created = await self._notifications(session).insert_ignore_duplicates(
                [
                    {
                        "notification_type": RCA_REPORT,
                        "title": title,
                        "summary": summary,
                        "order_id": incident.order_id,
                        "step_no": incident.step_no,
                        "recipient_id": incident.qa_id,
                    }
                ]
            )
            await session.refresh(incident)
            await session.refresh(report)
            logger.info(
                "rca report submitted",
                extra={"incident_id": incident_id, "created_count": len(created)},
            )
            return await self._response(session, incident, report, profile)

    async def approve(
        self, incident_id: int, request: ReportApproveRequest, profile: UserProfile
    ) -> RcaReportResponse:
        """품질 담당자 승인 → 'CAPA 보고서 작성 중'. 커밋 뒤 `on_approved`(CAPA Agent 시작)."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            incident = await lock_for(
                incidents,
                incident_id,
                profile,
                _APPROVE,
                "approve the RCA report",
                version=request.version,
            )
            report = await self._report(session, incident_id)
            assert _APPROVE.next_status is not None
            await incidents.update_incident(incident_id, {"status": _APPROVE.next_status})
            await session.refresh(incident)
            logger.info(
                "rca report approved",
                extra={"incident_id": incident_id, "status": _APPROVE.next_status},
            )
            response = await self._response(session, incident, report, profile)
        if self._on_approved is not None:
            await self._on_approved(incident_id)
        return response

    async def _report(self, session: AsyncSession, incident_id: int) -> RcaReport:
        report = await self._rca(session).get_report(incident_id)
        if report is None:
            raise ReportNotFoundError(incident_id, "RCA report")
        return report

    async def _response(
        self,
        session: AsyncSession,
        incident: IncidentReport,
        report: RcaReport,
        profile: UserProfile,
    ) -> RcaReportResponse:
        rca = self._rca(session)
        row = await self._incidents(session).get_row(incident.incident_id)
        assert row is not None
        edits = {e["field_key"]: e for e in await rca.list_field_edits(report.rca_id)}
        hypotheses = await rca.list_hypotheses(report.rca_id)
        whys = await rca.list_five_whys(report.rca_id)
        causes = await rca.list_root_causes(report.rca_id)
        codes = {h.hypothesis_id: h.hypothesis_code for h in hypotheses}

        def field(key: str, value: str | None, *, locked: bool = False) -> ReportField:
            edit = edits.get(key)
            if locked:
                return ReportField(key=key, value=value, state="locked")
            if edit is None:
                return ReportField(key=key, value=value, state="editable")
            return ReportField(
                key=key,
                value=value,
                state="edited",
                edited_by=PersonRef(person_id=edit["editor_id"], person_name=edit["person_name"]),
                edited_at=edit["edited_at"],
            )

        by_category: dict[str, list[HypothesisItem]] = {c: [] for c in CATEGORY_ORDER}
        for h in hypotheses:
            by_category.setdefault(h.category_6m or "기타", []).append(
                HypothesisItem(
                    code=h.hypothesis_code,
                    title=h.title,
                    statement=h.hypothesis_text,
                    review_status=h.review_status,
                    key_value=h.key_value,
                    priority=h.priority,
                    score=h.score,
                    rationale=h.rationale,
                )
            )
        why_rows: dict[int, list[WhyItem]] = {}
        for w in whys:
            why_rows.setdefault(w.hypothesis_id, []).append(
                WhyItem(
                    seq=w.why_seq,
                    question=w.question,
                    answer=w.answer,
                    confirmation=w.confirmation,
                    evidence=w.evidence,
                )
            )

        assignees = {"engineer_id": incident.engineer_id, "qa_id": incident.qa_id}
        documents = wf.report_documents(row)
        investigator = await self._incidents(session).person_name(report.investigator_id)
        return RcaReportResponse(
            incident_id=incident.incident_id,
            incident_no=incident.incident_no,
            rca_id=report.rca_id,
            rca_no=report.rca_no,
            product_code=row["product_code"],
            batch_no=row["batch_no"],
            process_name=row["process_name"],
            status=incident.status,
            status_label=documents[1].status_label,
            version=incident.updated_at,
            can_edit=wf.can_do(profile, _EDIT, incident.status, **assignees),
            can_submit=wf.can_do(profile, _SUBMIT, incident.status, **assignees),
            can_approve=wf.can_do(profile, _APPROVE, incident.status, **assignees),
            missing_fields=wf.missing({f: getattr(report, f) for f in REQUIRED_FIELDS}),
            unconfirmed_count=sum(h.review_status == "미확인" for h in hypotheses),
            documents=documents,
            sections=RcaReportSections(
                basic=RcaBasicSection(
                    filled=not wf.missing(
                        {"department": report.department, "scope": report.investigation_scope}
                    ),
                    rca_no=report.rca_no,
                    department=field("department", report.department),
                    investigator=PersonRef(
                        person_id=report.investigator_id, person_name=investigator
                    ),
                    started_at=report.started_at,
                    ended_at=report.ended_at,
                    investigation_scope=field("investigation_scope", report.investigation_scope),
                ),
                observed_problem=RcaObservedSection(
                    filled=not wf.missing({"observed_problem": report.observed_problem}),
                    observed_problem=field("observed_problem", report.observed_problem),
                ),
                fishbone=RcaFishboneSection(
                    fishbone_image_url=report.fishbone_image_url,
                    categories=[
                        FishboneCategory(category_6m=c, hypotheses=items)
                        for c, items in by_category.items()
                    ],
                ),
                root_causes=RcaRootCauseSection(
                    filled=bool(causes),
                    items=[
                        RootCauseItem(
                            cause_no=c.cause_no,
                            label=f"R{c.cause_no}",
                            category_6m=c.category_6m,
                            hypothesis_code=codes.get(c.hypothesis_id)
                            if c.hypothesis_id is not None
                            else None,
                            cause_desc=field(f"root_cause:{c.cause_no}:cause_desc", c.cause_desc),
                            adoption_evidence=field(
                                f"root_cause:{c.cause_no}:adoption_evidence",
                                c.adoption_evidence,
                                locked=True,
                            ),
                        )
                        for c in causes
                    ],
                ),
                five_why=RcaFiveWhySection(
                    summary=field("five_why", report.five_why),
                    chains=[
                        FiveWhyChain(
                            hypothesis_code=h.hypothesis_code,
                            title=h.title,
                            category_6m=h.category_6m,
                            review_status=h.review_status,
                            whys=why_rows[h.hypothesis_id],
                        )
                        for h in hypotheses
                        if h.hypothesis_id in why_rows
                    ],
                ),
                undetermined=RcaUndeterminedSection(
                    limitations=field("limitations", report.limitations),
                    other_hypotheses=field("other_hypotheses", report.other_hypotheses),
                    evidence_ref=field("evidence_ref", report.evidence_ref),
                ),
            ),
        )


def _check_length(key: str, value: str | None) -> None:
    limit = MAX_LENGTH.get(key)
    if limit is not None and value is not None and len(value) > limit:
        raise ReportInputError(f"{key} must be at most {limit} characters")
