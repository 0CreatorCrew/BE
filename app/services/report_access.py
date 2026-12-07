"""보고서 저장·승인 공통 진입: 사건 잠금 → 404 → 권한 403 → 상태 409 → version 409."""

from datetime import datetime

from app.core.exceptions import ReportNotFoundError
from app.models import IncidentReport
from app.repositories.incident_repository import IncidentRepository
from app.schemas.auth import UserProfile
from app.services import report_workflow as wf


async def lock_for(
    repo: IncidentRepository,
    incident_id: int,
    profile: UserProfile,
    step: wf.Step,
    what: str,
    *,
    version: datetime,
) -> IncidentReport:
    """사건을 FOR UPDATE로 잠그고 이 사람이 지금 이 단계를 할 수 있는지 확인한다.

    확인 순서: 없는 사건 404 → 배치 담당자·역할 403 → 진행 상태 409 → version 409.
    """
    incident = await repo.lock(incident_id)
    if incident is None:
        raise ReportNotFoundError(incident_id, "Incident")
    wf.require_assignee(profile, step.role, engineer_id=incident.engineer_id, qa_id=incident.qa_id)
    wf.require_status(incident.status, step, what)
    wf.require_version(version, incident.updated_at)
    return incident
