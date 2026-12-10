"""CAPA 보고서 상세·편집·작성 완료·보고서 승인과 조치 이행 기록 (화면: CAPA 보고서, 조치 이행 기록).

- CAPA 초안(capa_plan·capa_action)은 CAPA Agent(`capa_agent_service`)가 만든다. 초안이 없으면 404.
- 편집·작성 완료: 이 배치의 품질 담당자, 'CAPA 보고서 작성 중'에서만.
  작성 완료 → 계획 승인(승인자·승인일) + 'CAPA 진행 중'(조치 수행 대기) + 공정 엔지니어에게
  `CAPA 승인` 알림.
- 조치 수행 기록(capa_action.actual_done_date 등)은 현장에서 DB에 넣는다. 모두 들어오면
  `capa_agent_service.watch_capa_actions`가 수행 완료로 바꾸고 유효성 평가를 시작한다.
- 보고서 승인: 유효성 평가가 끝난 뒤('완료보고서 작성 중') 품질 담당자가 한 번. 사건 상태는 그대로
  두고 승인자·승인 일시 + 공정 엔지니어에게 `CAPA 보고서 승인` 알림. 완료보고서 승인 전에 필요하다.

응답의 updated_at은 사건(`incident_report.updated_at`)의 것이다 (보고서 관리 공통 규칙).

CAPA 분석 화면(5-3)의 값도 이 응답에 있다. 둘 다 CAPA Agent의 승인된 검토 이력에서 읽는다.
- 조치의 도출 이유(`rationale`): 승인된 '초안' 버전의 rationale
- 문서 근거(`document_evidence`): 승인된 '초안'·'평가 계획' 버전이 인용한 문서 구절 (SOP → KGMP)
- 유사 사례(`similar_cases`): 종결된 다른 사건의 CA·PA (근본원인 6M이 겹치는 사건 먼저, 최신 순).
  도출 이유는 그 사건의 승인된 '초안' 버전에서 읽는다.
"""

import logging
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.capa.verify import REFERENCE_SUFFIX
from app.core.exceptions import (
    ReportConflictError,
    ReportIncompleteError,
    ReportInputError,
    ReportNotFoundError,
)
from app.db import Database
from app.models import CapaAction, CapaActionRevision, CapaPlan, IncidentReport, RcaRootCause
from app.models.incident import CAPA_ACTION_DONE
from app.repositories.capa_repository import CapaRepository
from app.repositories.incident_repository import IncidentRepository, Row
from app.repositories.rca_repository import RcaRepository
from app.schemas.auth import UserProfile
from app.schemas.capa import (
    CapaActionListResponse,
    CapaActionPlan,
    CapaActionRecord,
    CapaActionTracking,
    CapaDocumentEvidence,
    CapaPlanSection,
    CapaReportResponse,
    CapaReportSections,
    CapaReportUpdate,
    CapaSimilarAction,
    CapaSimilarCase,
    CapaTrackingSection,
    EffectivenessSummary,
    EvalBatch,
    LinkedCause,
)
from app.schemas.capa_agent import DRAFT, PLAN, CapaEvidence, DocumentSource
from app.schemas.incident import PersonRef
from app.schemas.notification import CAPA_APPROVED, CAPA_REPORT_APPROVED
from app.services import report_workflow as wf
from app.services.notification_service import notify_report
from app.services.report_access import lock_for

logger = logging.getLogger(__name__)

ACTION_TEXT_FIELDS = (
    "risk_desc",
    "action_desc",
    "scope",
    "department",
    "eval_metric",
    "eval_scope",
    "eval_period",
    "acceptance_criteria",
)
"""조치의 NOT NULL 글 칸. 비워 둘 수 없고, 작성 완료 전에 모두 채워져 있어야 한다."""

EVIDENCE_STAGES = (DRAFT, PLAN)
"""CAPA 분석 화면이 보여 주는 단계. 유효성 평가의 근거는 유효성 평가 보고서에서 본다."""
SOURCE_ORDER: tuple[DocumentSource, ...] = ("sop", "kgmp")
"""문서 근거 순서: 사내 SOP(작업 절차) → 관련 기준(KGMP)."""
CHUNK_PREFIXES: dict[str, DocumentSource] = {"SOP-": "sop", "KGMP-": "kgmp"}
"""출처를 저장하기 전의 근거는 청크 ID 형식(`app/schemas/vector_search.py`)으로 출처를 정한다."""

SIMILAR_CASE_POOL = 20
"""유사 사례를 고르는 최근 종결 사건 수."""
MAX_SIMILAR_CASES = 5

_EDIT = wf.EDIT_STEPS["capa"]
_APPROVE = wf.APPROVE_STEPS["capa.approve"]
_APPROVE_REPORT = wf.APPROVE_STEPS["capa.report_approve"]

type Factory[T] = Callable[[AsyncSession], T]


class CapaService:
    def __init__(
        self,
        database: Database,
        *,
        incident_repository: Factory[IncidentRepository] = IncidentRepository,
        capa_repository: Factory[CapaRepository] = CapaRepository,
        rca_repository: Factory[RcaRepository] = RcaRepository,
    ) -> None:
        self._database = database
        self._incidents = incident_repository
        self._capa = capa_repository
        self._rca = rca_repository

    # ── CAPA 보고서 ──────────────────────────────────────────────────────────

    async def get(self, incident_id: int, profile: UserProfile) -> CapaReportResponse:
        async with self._database.transaction() as session:
            incident = await self._incidents(session).get(incident_id)
            if incident is None:
                raise ReportNotFoundError(incident_id, "사건")
            plan = await self._plan(session, incident_id)
            return await self._response(session, incident, plan, profile)

    async def update(
        self, incident_id: int, request: CapaReportUpdate, profile: UserProfile
    ) -> CapaReportResponse:
        """보낸 칸 중 실제로 바뀐 칸만 저장한다."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            capa = self._capa(session)
            incident = await lock_for(incidents, incident_id, profile, _EDIT, "CAPA 보고서 저장")
            plan = await self._plan(session, incident_id)
            actions = {
                wf.action_code(a.action_type, a.cause_no): a
                for a in (r["action"] for r in await capa.list_actions(plan.rca_id))
            }

            plan_changes: dict[str, Any] = {}
            if "plan_version" in request.model_fields_set:
                if not (request.plan_version or "").strip():
                    raise ReportInputError("계획 버전은 비울 수 없습니다: plan_version")
                if request.plan_version != plan.plan_version:
                    plan_changes["plan_version"] = request.plan_version

            action_changes: list[tuple[CapaAction, dict[str, Any]]] = []
            assignees: set[int] = set()
            for update in request.actions:
                action = actions.get(update.action_id)
                if action is None:
                    raise ReportInputError(f"없는 조치입니다: {update.action_id}")
                fields = update.model_fields_set - {"action_id"}
                empty = sorted(
                    f
                    for f in fields
                    if getattr(update, f) is None
                    or (isinstance(getattr(update, f), str) and not getattr(update, f).strip())
                )
                if empty:
                    raise ReportInputError(
                        f"{update.action_id}의 비울 수 없는 칸입니다: {', '.join(empty)}"
                    )
                changes = {
                    f: getattr(update, f)
                    for f in sorted(fields)
                    if getattr(update, f) != getattr(action, f)
                }
                if "assignee_id" in changes:
                    assignees.add(changes["assignee_id"])
                if changes:
                    action_changes.append((action, changes))
            if assignees:
                unknown = sorted(assignees - await incidents.existing_people(sorted(assignees)))
                if unknown:
                    raise ReportInputError(f"없는 사람입니다: {', '.join(map(str, unknown))}")

            if plan_changes or action_changes:
                for action, changes in action_changes:
                    await capa.update_action(
                        action.rca_id, action.action_type, action.cause_no, changes
                    )
                await capa.update_plan(plan.capa_id, plan_changes)
                await incidents.update_incident(incident_id, {})
                await session.refresh(incident)
                await session.refresh(plan)
                logger.info(
                    "capa report saved",
                    extra={"incident_id": incident_id, "actions": len(action_changes)},
                )
            return await self._response(session, incident, plan, profile)

    async def approve(self, incident_id: int, profile: UserProfile) -> CapaReportResponse:
        """작성 완료: 계획 승인(승인자·승인일) → 'CAPA 진행 중' (조치 수행 대기)."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            capa = self._capa(session)
            incident = await lock_for(
                incidents, incident_id, profile, _APPROVE, "CAPA 보고서 작성 완료"
            )
            plan = await self._plan(session, incident_id)
            actions = [r["action"] for r in await capa.list_actions(plan.rca_id)]
            missing = _missing(plan, actions)
            if missing:
                raise ReportIncompleteError(missing)
            await capa.update_plan(
                plan.capa_id,
                {"approver_id": profile.person_id, "approved_date": func.current_date()},
            )
            assert _APPROVE.next_status is not None
            await incidents.update_incident(incident_id, {"status": _APPROVE.next_status})
            await session.refresh(incident)
            await session.refresh(plan)
            await notify_report(
                session, incident, CAPA_APPROVED, plan.capa_no, [incident.engineer_id]
            )
            logger.info(
                "capa report approved",
                extra={"incident_id": incident_id, "status": _APPROVE.next_status},
            )
            return await self._response(session, incident, plan, profile)

    async def approve_report(self, incident_id: int, profile: UserProfile) -> CapaReportResponse:
        """유효성 평가까지 끝난 CAPA 보고서 승인 (한 번). 사건 상태는 바꾸지 않는다."""
        async with self._database.transaction() as session:
            incidents = self._incidents(session)
            incident = await lock_for(
                incidents, incident_id, profile, _APPROVE_REPORT, "CAPA 보고서 승인"
            )
            plan = await self._plan(session, incident_id)
            if plan.report_approved_at is not None:
                raise ReportConflictError("이미 승인한 CAPA 보고서입니다.")
            await self._capa(session).update_plan(
                plan.capa_id,
                {
                    "report_approver_id": profile.person_id,
                    "report_approved_at": func.localtimestamp(),
                },
            )
            await incidents.update_incident(incident_id, {})
            await session.refresh(incident)
            await session.refresh(plan)
            await notify_report(
                session, incident, CAPA_REPORT_APPROVED, plan.capa_no, [incident.engineer_id]
            )
            logger.info("capa final report approved", extra={"incident_id": incident_id})
            return await self._response(session, incident, plan, profile)

    # ── 조치 이행 기록 ───────────────────────────────────────────────────────

    async def list_actions(self, incident_id: int) -> CapaActionListResponse:
        async with self._database.transaction() as session:
            plan = await self._plan(session, incident_id)
            records = await self._records(session, plan)
            return CapaActionListResponse(
                incident_id=incident_id,
                capa_no=plan.capa_no,
                done_count=sum(r.status == CAPA_ACTION_DONE for r in records),
                total=len(records),
                items=records,
            )

    async def get_action(self, incident_id: int, action_id: str) -> CapaActionRecord:
        async with self._database.transaction() as session:
            plan = await self._plan(session, incident_id)
            for record in await self._records(session, plan):
                if record.action_id == action_id:
                    return record
        raise ReportNotFoundError(incident_id, f"CAPA 조치 {action_id}")

    # ── 내부 ─────────────────────────────────────────────────────────────────

    async def _plan(self, session: AsyncSession, incident_id: int) -> CapaPlan:
        plan = await self._capa(session).get_plan(incident_id)
        if plan is None:  # CAPA 초안이 아직 없음
            raise ReportNotFoundError(incident_id, "CAPA 계획")
        return plan

    async def _records(self, session: AsyncSession, plan: CapaPlan) -> list[CapaActionRecord]:
        capa = self._capa(session)
        batches: dict[tuple[str, int], list[EvalBatch]] = {}
        for b in await capa.list_eval_batches(plan.rca_id):
            batches.setdefault((b["action_type"], b["cause_no"]), []).append(
                EvalBatch(
                    order_id=b["order_id"],
                    batch_no=b["batch_no"],
                    step_no=b["step_no"],
                    yield_pct=b["yield_pct"],
                    yield_lower_limit=b["yield_lower_limit"],
                    work_end=b["work_end"],
                )
            )
        records = []
        for row in await capa.list_actions(plan.rca_id):
            a: CapaAction = row["action"]
            records.append(
                CapaActionRecord(
                    action_id=wf.action_code(a.action_type, a.cause_no),
                    action_type=a.action_type,
                    cause_label=f"R{a.cause_no}",
                    action_desc=a.action_desc,
                    status=a.status,
                    actual_done_date=a.actual_done_date,
                    assignee=PersonRef(person_id=a.assignee_id, person_name=row["assignee_name"]),
                    department=a.department,
                    due_date=a.due_date,
                    status_updated_date=a.status_updated_date,
                    remark=a.remark,
                    eval_batches=batches.get((a.action_type, a.cause_no), []),
                    execution_evidence=wf.evidence_lines(a.execution_evidence),
                )
            )
        return records

    async def _response(
        self,
        session: AsyncSession,
        incident: IncidentReport,
        plan: CapaPlan,
        profile: UserProfile,
    ) -> CapaReportResponse:
        incidents = self._incidents(session)
        capa = self._capa(session)
        row = await incidents.get_row(incident.incident_id)
        assert row is not None
        rows = await capa.list_actions(plan.rca_id)
        actions: list[CapaAction] = [r["action"] for r in rows]
        causes = await self._rca(session).list_root_causes(plan.rca_id)
        rca = await self._rca(session).get_report(incident.incident_id)
        assert rca is not None
        review = await capa.get_review(plan.capa_id)
        revisions = await capa.approved_revisions([plan.rca_id], EVIDENCE_STAGES)
        rationales = {
            (r.action_type, r.cause_no): r.rationale for r in revisions if r.stage == DRAFT
        }
        similar = await self._similar_cases(session, incident.incident_id, causes)
        documents = wf.report_documents(row)
        assignees = {"engineer_id": incident.engineer_id, "qa_id": incident.qa_id}
        owner_name = await incidents.person_name(plan.owner_id)
        approver_name = (
            await incidents.person_name(plan.approver_id) if plan.approver_id is not None else None
        )
        missing = _missing(plan, actions)
        return CapaReportResponse(
            incident_id=incident.incident_id,
            capa_id=plan.capa_id,
            capa_no=plan.capa_no,
            status=incident.status,
            status_label=documents[2].status_label,
            updated_at=incident.updated_at,
            can_edit=wf.can_do(profile, _EDIT, incident.status, **assignees),
            can_approve=wf.can_do(profile, _APPROVE, incident.status, **assignees),
            can_approve_report=plan.report_approved_at is None
            and wf.can_do(profile, _APPROVE_REPORT, incident.status, **assignees),
            report_approved_at=plan.report_approved_at,
            missing_fields=missing,
            documents=documents,
            sections=CapaReportSections(
                plan=CapaPlanSection(
                    filled=not missing,
                    capa_no=plan.capa_no,
                    plan_version=plan.plan_version,
                    written_date=plan.written_date,
                    owner=PersonRef(person_id=plan.owner_id, person_name=owner_name),
                    approver=(
                        PersonRef(person_id=plan.approver_id, person_name=approver_name)
                        if plan.approver_id is not None
                        else None
                    ),
                    approved_date=plan.approved_date,
                    product_code=row["product_code"],
                    product_name=row["product_name"],
                    batch_no=row["batch_no"],
                    incident_no=incident.incident_no,
                    rca_no=rca.rca_no,
                    root_causes=[
                        LinkedCause(
                            cause_no=c.cause_no,
                            label=f"R{c.cause_no}",
                            category_6m=c.category_6m,
                            cause_desc=c.cause_desc,
                        )
                        for c in causes
                    ],
                    actions=[
                        CapaActionPlan(
                            action_id=wf.action_code(a.action_type, a.cause_no),
                            action_type=a.action_type,
                            cause_label=f"R{a.cause_no}",
                            risk_desc=a.risk_desc,
                            action_desc=a.action_desc,
                            scope=a.scope,
                            rationale=rationales.get((a.action_type, a.cause_no)),
                            department=a.department,
                            due_date=a.due_date,
                            eval_metric=a.eval_metric,
                            eval_scope=a.eval_scope,
                            eval_period=a.eval_period,
                            acceptance_criteria=a.acceptance_criteria,
                            assignee=PersonRef(
                                person_id=a.assignee_id, person_name=r["assignee_name"]
                            ),
                        )
                        for a, r in zip(actions, rows, strict=True)
                    ],
                ),
                tracking=CapaTrackingSection(
                    done_count=sum(a.status == CAPA_ACTION_DONE for a in actions),
                    total=len(actions),
                    actions=[
                        CapaActionTracking(
                            action_id=wf.action_code(a.action_type, a.cause_no),
                            status=a.status,
                            status_updated_date=a.status_updated_date,
                            actual_done_date=a.actual_done_date,
                            execution_evidence=wf.evidence_lines(a.execution_evidence),
                            remark=a.remark,
                        )
                        for a in actions
                    ],
                ),
                effectiveness=EffectivenessSummary(
                    status_label=documents[3].status_label,
                    overall_judgment=review["review"].overall_judgment if review else None,
                    review_opinion=review["review"].review_opinion if review else None,
                    reviewer=(
                        PersonRef(
                            person_id=review["review"].reviewer_id,
                            person_name=review["reviewer_name"],
                        )
                        if review and review["review"].reviewer_id is not None
                        else None
                    ),
                    approved_at=review["review"].approved_at if review else None,
                ),
            ),
            similar_cases=similar,
            document_evidence=document_evidence(revisions),
        )

    async def _similar_cases(
        self, session: AsyncSession, incident_id: int, causes: Iterable[RcaRootCause]
    ) -> list[CapaSimilarCase]:
        cases = [
            c
            for c in await self._incidents(session).list_cases([wf.CLOSED], limit=SIMILAR_CASE_POOL)
            if c["incident_id"] != incident_id and c["actions"]
        ]
        ranked = rank_similar_cases({c.category_6m for c in causes}, cases)
        revisions = await self._capa(session).approved_revisions(
            [case["rca_id"] for case, _ in ranked], (DRAFT,)
        )
        rationales = {(r.rca_id, r.action_type, r.cause_no): r.rationale for r in revisions}
        return [
            CapaSimilarCase(
                incident_id=case["incident_id"],
                incident_no=case["incident_no"],
                batch_no=case["batch_no"],
                product_code=case["product_code"],
                product_name=case["product_name"],
                process_name=case["process_name"],
                capa_no=case["capa_no"],
                matched_categories=matched,
                root_causes=[
                    LinkedCause(
                        cause_no=c["cause_no"],
                        label=f"R{c['cause_no']}",
                        category_6m=c["category_6m"],
                        cause_desc=c["cause_desc"],
                    )
                    for c in case["root_causes"]
                ],
                actions=[
                    CapaSimilarAction(
                        action_id=wf.action_code(a["action_type"], a["cause_no"]),
                        action_type=a["action_type"],
                        cause_label=f"R{a['cause_no']}",
                        action_desc=a["action_desc"],
                        scope=a["scope"],
                        rationale=rationales.get((case["rca_id"], a["action_type"], a["cause_no"])),
                    )
                    for a in case["actions"]
                ],
            )
            for case, matched in ranked
        ]


def _missing(plan: CapaPlan, actions: list[CapaAction]) -> list[str]:
    """작성 완료 전에 채워야 하는 칸. 조치 칸은 `CA-R1-01.action_desc` 형식."""
    missing = wf.missing({"plan_version": plan.plan_version})
    if not actions:
        missing.append("actions")
    for a in actions:
        code = wf.action_code(a.action_type, a.cause_no)
        missing += [
            f"{code}.{f}" for f in wf.missing({f: getattr(a, f) for f in ACTION_TEXT_FIELDS})
        ]
    return missing


def rank_similar_cases(
    categories: set[str], cases: Iterable[Row], *, limit: int = MAX_SIMILAR_CASES
) -> list[tuple[Row, list[str]]]:
    """유사 사례 순위: 근본원인 6M이 많이 겹치는 사건 먼저, 같으면 받은 순서(최신 순)를 지킨다.

    돌려주는 값은 (사건, 겹친 6M — 그 사건의 원인 순서대로).
    """
    scored = []
    for case in cases:
        matched = list(
            dict.fromkeys(
                c["category_6m"] for c in case["root_causes"] if c["category_6m"] in categories
            )
        )
        scored.append((case, matched))
    return sorted(scored, key=lambda item: -len(item[1]))[:limit]


def document_evidence(revisions: Iterable[CapaActionRevision]) -> list[CapaDocumentEvidence]:
    """승인된 버전들이 인용한 문서 구절 → '문서 근거' (청크마다 1건, SOP → KGMP, 처음 인용 순).

    한 조치라도 직접 근거로 인용했으면 참고 사례가 아니다. 출처를 알 수 없는 근거는 뺀다.
    """
    found: dict[str, CapaDocumentEvidence] = {}
    for row in revisions:
        action_id = wf.action_code(row.action_type, row.cause_no)
        for raw in row.evidence or []:
            evidence = CapaEvidence.model_validate(raw)
            source = evidence.source or _chunk_source(evidence.ref)
            if evidence.kind != "document" or source is None:
                continue
            reference = evidence.label.endswith(REFERENCE_SUFFIX)
            item = found.get(evidence.ref)
            if item is None:
                found[evidence.ref] = CapaDocumentEvidence(
                    source=source,
                    document=evidence.label.removesuffix(REFERENCE_SUFFIX),
                    location=evidence.location,
                    excerpt=evidence.excerpt,
                    chunk_id=evidence.ref,
                    reference=reference,
                    action_ids=[action_id],
                )
                continue
            item.reference = item.reference and reference
            item.excerpt = item.excerpt or evidence.excerpt
            item.location = item.location or evidence.location
            if action_id not in item.action_ids:
                item.action_ids.append(action_id)
    return sorted(found.values(), key=lambda e: SOURCE_ORDER.index(e.source))


def _chunk_source(chunk_id: str) -> DocumentSource | None:
    return next((s for p, s in CHUNK_PREFIXES.items() if chunk_id.startswith(p)), None)
