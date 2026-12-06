"""보고서 관리: 목록·상단 카드·배치 라이프사이클 (요청 단위 세션)."""

from collections.abc import Sequence
from typing import Any

from app.core.exceptions import ReportInputError, ReportNotFoundError
from app.models.incident import CAPA_ACTION_DONE, INCIDENT_TYPES
from app.repositories.incident_repository import IncidentRepository
from app.schemas.auth import UserProfile
from app.schemas.incident import (
    Assignee,
    CapaActionSummary,
    IncidentLifecycleResponse,
    IncidentListItem,
    IncidentListResponse,
    IncidentSortKey,
    IncidentSummaryResponse,
    LifecycleStage,
    ReportDocument,
    SummaryCard,
)
from app.schemas.notification import TYPE_LABELS
from app.services import report_workflow as wf

_ENGINEER_STATUSES = tuple(s for s in wf.LIFECYCLE if wf.stage_owner_role(s) == wf.ROLE_ENGINEER)


class IncidentService:
    def __init__(self, repository: IncidentRepository) -> None:
        self._repository = repository

    async def list_incidents(
        self,
        profile: UserProfile,
        *,
        statuses: Sequence[str] = (),
        incident_types: Sequence[str] = (),
        product_codes: Sequence[str] = (),
        pending_only: bool = False,
        q: str | None = None,
        sort: IncidentSortKey = "updated_at",
        descending: bool = True,
        limit: int,
        offset: int,
    ) -> IncidentListResponse:
        """내가 담당(공정 엔지니어·품질 담당자)인 사건 목록. 처리 대기는 내 역할의 대기 상태만."""
        _check_values("status", statuses, wf.LIFECYCLE)
        _check_values("incident_type", incident_types, INCIDENT_TYPES)
        selected = tuple(dict.fromkeys(statuses))
        if pending_only:
            mine = wf.pending_statuses(profile.role)
            selected = tuple(s for s in (selected or mine) if s in mine)
            if not selected:
                return IncidentListResponse(items=[], total=0, limit=limit, offset=offset)
        rows, total = await self._repository.list_incidents(
            person_id=profile.person_id,
            statuses=selected,
            incident_types=tuple(dict.fromkeys(incident_types)),
            product_codes=tuple(dict.fromkeys(product_codes)),
            q=q.strip() if q and q.strip() else None,
            sort=sort,
            descending=descending,
            status_order=wf.LIFECYCLE,
            engineer_statuses=_ENGINEER_STATUSES,
            limit=limit,
            offset=offset,
        )
        return IncidentListResponse(
            items=[_list_item(row, profile) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def summary(self, profile: UserProfile) -> IncidentSummaryResponse:
        """역할별 상단 카드. 카드마다 (그 상태 사건 수) / (내가 그 역할로 담당한 사건 수)."""
        cards = wf.SUMMARY_CARDS.get(profile.role, ())  # type: ignore[call-overload]
        if not cards:
            return IncidentSummaryResponse(role=profile.role, cards=[], total=0)
        column = "engineer" if profile.role == wf.ROLE_ENGINEER else "qa"
        counts = await self._repository.count_by_status(profile.person_id, column=column)
        total = sum(counts.values())
        return IncidentSummaryResponse(
            role=profile.role,
            cards=[
                SummaryCard(
                    key=card.key,
                    label=card.label,
                    pending=sum(counts.get(s, 0) for s in card.statuses),
                    total=total,
                )
                for card in cards
            ],
            total=total,
        )

    async def lifecycle(self, incident_id: int) -> IncidentLifecycleResponse:
        """대시보드 배치 카드: 단계·보고서 상태·CAPA 조치 요약."""
        row = await self._repository.get_row(incident_id)
        if row is None:
            raise ReportNotFoundError(incident_id, "Incident")
        actions = (
            await self._repository.list_capa_actions(row["rca_id"])
            if row["capa_id"] is not None
            else []
        )
        return IncidentLifecycleResponse(
            incident_id=row["incident_id"],
            incident_no=row["incident_no"],
            batch_no=row["batch_no"],
            process_name=row["process_name"],
            status=row["status"],
            stages=[
                LifecycleStage(name=name, state=state)
                for name, state in wf.lifecycle_stages(row["status"])
            ],
            documents=_documents(row),
            capa_actions=[
                CapaActionSummary(
                    action_id=wf.action_code(a["action_type"], a["cause_no"]),
                    action_type=a["action_type"],
                    cause_no=a["cause_no"],
                    action_desc=a["action_desc"],
                    status=a["status"],
                    actual_done_date=a["actual_done_date"],
                )
                for a in actions
            ],
            effectiveness_ready=bool(actions)
            and all(a["status"] == CAPA_ACTION_DONE for a in actions),
        )


def _check_values(name: str, values: Sequence[str], allowed: Sequence[str]) -> None:
    unknown = [v for v in values if v not in allowed]
    if unknown:
        raise ReportInputError(f"Unknown {name}: {unknown} (allowed: {list(allowed)})")


def _actions_done(row: dict[str, Any]) -> bool:
    return row["n_actions"] > 0 and row["n_actions_done"] == row["n_actions"]


def _documents(row: dict[str, Any]) -> list[ReportDocument]:
    return [
        ReportDocument(
            kind=d.kind,
            title=d.title,
            document_no=d.document_no,
            status_label=d.status_label,
            available=d.available,
        )
        for d in wf.document_states(
            row["status"],
            incident_no=row["incident_no"],
            rca_no=row["rca_no"],
            capa_no=row["capa_no"],
            completion_no=row["completion_no"],
            actions_done=_actions_done(row),
        )
    ]


def _list_item(row: dict[str, Any], profile: UserProfile) -> IncidentListItem:
    owner = wf.stage_owner_role(row["status"])
    if owner == wf.ROLE_ENGINEER:
        assignee = Assignee(
            role=owner, person_id=row["engineer_id"], person_name=row["engineer_name"]
        )
    else:
        assignee = Assignee(role=owner, person_id=row["qa_id"], person_name=row["qa_name"])
    pending = row["status"] in wf.pending_statuses(profile.role) and wf.is_assignee(
        profile, owner, engineer_id=row["engineer_id"], qa_id=row["qa_id"]
    )
    return IncidentListItem(
        incident_id=row["incident_id"],
        incident_no=row["incident_no"],
        incident_type=row["incident_type"],
        incident_type_label=TYPE_LABELS.get(row["incident_type"], row["incident_type"]),
        product_code=row["product_code"],
        product_name=row["product_name"],
        batch_no=row["batch_no"],
        order_id=row["order_id"],
        step_no=row["step_no"],
        process_name=row["process_name"],
        status=row["status"],
        assignee=assignee,
        updated_at=row["updated_at"],
        pending=pending,
        documents=_documents(row),
    )
