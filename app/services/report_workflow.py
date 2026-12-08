"""보고서 관리 워크플로 규칙 (순수 함수, I/O 없음).

사건(incident_report) 하나에 발생·RCA·CAPA·유효성 평가·완료 보고서가 1:1로 붙고, 진행 상태는
`incident_report.status` 하나로 관리한다. 여기에는 상태 전이·권한·화면 표시 규칙만 둔다.

진행 순서 (화면 흐름 기준. schema.sql CHECK의 나열 순서와 CAPA 두 상태의 순서가 다르다):

    발생보고서 작성 중 / 발생보고서 확인 중 (수율 감지 → 공정 엔지니어·품질 담당자 알림)
      → [공정 엔지니어 승인] RCA 진행 중 (RCA Agent 자동 실행)
      → RCA 보고서 작성 중 (분석 끝 → 공정 엔지니어·품질 담당자 알림)
      → [공정 엔지니어 작성 완료] RCA 보고서 검토 중 (품질 담당자 알림)
      → [품질 담당자 승인] CAPA 보고서 작성 중 (CAPA Agent 자동 → 품질 담당자 알림)
      → [품질 담당자 승인] CAPA 진행 중 (조치 수행 대기)
         조치 수행 기록이 모두 들어오면 수행 완료(품질 담당자 알림) → CAPA Agent 유효성 평가
      → [품질 담당자 유효성 평가 승인] 완료보고서 작성 중 (품질 담당자 알림)
      → [품질 담당자 승인] 완료 (사건 종결)
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.core.exceptions import PermissionDeniedError, ReportConflictError
from app.models.incident import CAPA_ACTION_DONE, CapaAction
from app.schemas.auth import UserProfile
from app.schemas.incident import DisplayStatus, ReportDocument, ReportKind, StageState

ROLE_ENGINEER = "공정 엔지니어"
ROLE_QA = "품질 담당자"
type Role = Literal["공정 엔지니어", "품질 담당자"]

INCIDENT_DRAFT = "발생보고서 작성 중"
INCIDENT_REVIEW = "발생보고서 확인 중"
RCA_RUNNING = "RCA 진행 중"
RCA_WRITING = "RCA 보고서 작성 중"
RCA_REVIEW = "RCA 보고서 검토 중"
CAPA_WRITING = "CAPA 보고서 작성 중"
CAPA_RUNNING = "CAPA 진행 중"
COMPLETION_WRITING = "완료보고서 작성 중"
CLOSED = "완료"

LIFECYCLE = (
    INCIDENT_DRAFT,
    INCIDENT_REVIEW,
    RCA_RUNNING,
    RCA_WRITING,
    RCA_REVIEW,
    CAPA_WRITING,
    CAPA_RUNNING,
    COMPLETION_WRITING,
    CLOSED,
)
"""진행 순서. 화면의 단계 표시·보고서별 상태 문구는 이 순서로 판단한다."""

DISPLAY_STATUSES: dict[DisplayStatus, tuple[str, ...]] = {
    "발생 보고서 검토 중": (INCIDENT_DRAFT, INCIDENT_REVIEW),
    "RCA 진행 중": (RCA_RUNNING,),
    "RCA 보고서 검토 중": (RCA_WRITING, RCA_REVIEW),
    "CAPA 보고서 검토 중": (CAPA_WRITING,),
    "CAPA 진행 중": (CAPA_RUNNING,),
    "완료 보고서 검토 중": (COMPLETION_WRITING,),
    "완료": (CLOSED,),
}
"""보고서 관리 화면의 상태 7개 → 저장된 상태 9개. 권한·승인은 저장된 상태로만 판단한다."""


@dataclass(frozen=True, slots=True)
class Step:
    """보고서 하나의 편집 또는 승인 단계."""

    role: Role
    statuses: tuple[str, ...]
    """이 단계를 할 수 있는 상태."""
    next_status: str | None = None
    """승인 후 상태. 편집 단계는 None."""


EDIT_STEPS: dict[ReportKind, Step] = {
    "incident": Step(ROLE_ENGINEER, (INCIDENT_DRAFT, INCIDENT_REVIEW)),
    "rca": Step(ROLE_ENGINEER, (RCA_WRITING,)),
    "capa": Step(ROLE_QA, (CAPA_WRITING,)),
    "effectiveness": Step(ROLE_QA, (CAPA_RUNNING,)),
    "completion": Step(ROLE_QA, (COMPLETION_WRITING,)),
}
"""보고서별로 저장할 수 있는 역할·상태."""

type ApproveAction = Literal[
    "incident.approve",
    "rca.submit",
    "rca.approve",
    "capa.approve",
    "effectiveness.approve",
    "completion.approve",
]

APPROVE_STEPS: dict[ApproveAction, Step] = {
    "incident.approve": Step(ROLE_ENGINEER, (INCIDENT_DRAFT, INCIDENT_REVIEW), RCA_RUNNING),
    "rca.submit": Step(ROLE_ENGINEER, (RCA_WRITING,), RCA_REVIEW),
    "rca.approve": Step(ROLE_QA, (RCA_REVIEW,), CAPA_WRITING),
    "capa.approve": Step(ROLE_QA, (CAPA_WRITING,), CAPA_RUNNING),
    "effectiveness.approve": Step(ROLE_QA, (CAPA_RUNNING,), COMPLETION_WRITING),
    "completion.approve": Step(ROLE_QA, (COMPLETION_WRITING,), CLOSED),
}
"""승인(발송) 단계. 상태를 next_status로 바꾼다."""


@dataclass(frozen=True, slots=True)
class SummaryCard:
    key: str
    label: str
    statuses: tuple[str, ...]


SUMMARY_CARDS: dict[Role, tuple[SummaryCard, ...]] = {
    ROLE_ENGINEER: (
        SummaryCard("incident_review", "발생보고서 확인", (INCIDENT_DRAFT, INCIDENT_REVIEW)),
        SummaryCard("rca_writing", "RCA 보고서 작성", (RCA_WRITING,)),
    ),
    ROLE_QA: (
        SummaryCard("rca_review", "RCA 보고서 검토 대기", (RCA_REVIEW,)),
        SummaryCard("capa_writing", "CAPA 보고서 작성 대기", (CAPA_WRITING,)),
        SummaryCard("completion_writing", "완료 보고서 작성 대기", (COMPLETION_WRITING,)),
    ),
}
"""보고서 관리 상단 카드 (역할별). 처리 대기 필터도 이 상태들이다."""


def pending_statuses(role: str | None) -> tuple[str, ...]:
    """이 역할이 처리해야 하는 상태 (처리 대기 필터, 카드). 역할이 없으면 빈 값."""
    cards = SUMMARY_CARDS.get(role, ())  # type: ignore[call-overload]
    return tuple(s for card in cards for s in card.statuses)


def stage_of(status: str) -> int:
    """진행 순서상 위치 (0부터). 모르는 상태는 ValueError."""
    return LIFECYCLE.index(status)


def display_status(status: str) -> DisplayStatus:
    """저장된 상태 → 화면 상태. 모르는 상태는 ValueError."""
    for display, statuses in DISPLAY_STATUSES.items():
        if status in statuses:
            return display
    raise ValueError(f"unknown incident status: {status}")


def stage_owner_role(status: str) -> Role:
    """지금 단계를 맡은 역할 (목록의 담당자 칸). RCA 보고서 작성까지는 공정 엔지니어."""
    return ROLE_ENGINEER if stage_of(status) <= stage_of(RCA_WRITING) else ROLE_QA


_ACTION_PREFIX = {"시정조치": "CA", "예방조치": "PA"}


def action_code(action_type: str, cause_no: int) -> str:
    """조치 ID (CA-R1-01). 원인 1개당 유형별 조치는 1건이다."""
    return f"{_ACTION_PREFIX.get(action_type, 'XA')}-R{cause_no}-01"


def pending_actions(actions: Iterable[CapaAction]) -> list[str]:
    """아직 '완료'가 아닌 조치 ID (CA-R1-01 …)."""
    return [action_code(a.action_type, a.cause_no) for a in actions if a.status != CAPA_ACTION_DONE]


def completion_no(incident_no: str) -> str:
    """완료보고서 문서 번호: INC-2021-0122-851 → CR-2021-0122-851."""
    return "CR-" + incident_no.removeprefix("INC-")


def related_causes(text: str | None) -> list[str]:
    """조사 데이터의 관련 원인(한 칸, 쉼표 구분) → 목록. 'R1,R2' → ['R1', 'R2']."""
    return [label.strip() for label in (text or "").split(",") if label.strip()]


def evidence_lines(text: str | None) -> list[str]:
    """실행 증빙 참조(한 칸)를 줄 단위 항목으로 (화면: 실행 증빙 목록)."""
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


# ── 권한·상태 검사 ──────────────────────────────────────────────────────────


def is_assignee(
    profile: UserProfile, role: Role, *, engineer_id: int | None, qa_id: int | None
) -> bool:
    """이 배치를 맡은 그 역할의 사람인지. 역할 문자열과 담당자 ID가 모두 맞아야 한다."""
    assignee = engineer_id if role == ROLE_ENGINEER else qa_id
    return profile.role == role and assignee is not None and assignee == profile.person_id


def require_assignee(
    profile: UserProfile, role: Role, *, engineer_id: int | None, qa_id: int | None
) -> None:
    if not is_assignee(profile, role, engineer_id=engineer_id, qa_id=qa_id):
        raise PermissionDeniedError(f"이 배치를 맡은 {role}만 할 수 있습니다.")


def require_status(status: str, step: Step, what: str) -> None:
    if status not in step.statuses:
        raise ReportConflictError(
            f"{what}: '{status}' 상태에서는 할 수 없습니다 "
            f"(가능한 상태: {', '.join(step.statuses)})"
        )


def can_do(
    profile: UserProfile | None,
    step: Step,
    status: str,
    *,
    engineer_id: int | None,
    qa_id: int | None,
) -> bool:
    """화면 버튼 활성화용. 검사와 같은 규칙을 예외 없이 판단한다."""
    return (
        profile is not None
        and status in step.statuses
        and is_assignee(profile, step.role, engineer_id=engineer_id, qa_id=qa_id)
    )


def missing(values: dict[str, object]) -> list[str]:
    """None·빈 문자열(공백만)인 칸 이름. 승인 전 필수 확인에 쓴다."""
    return [k for k, v in values.items() if v is None or (isinstance(v, str) and not v.strip())]


# ── 보고서별 상태 문구 (목록 펼침, 대시보드) ──────────────────────────────────

NOT_STARTED = "작성 전"
RCA_STOPPED = ("failed", "cancelled")
"""끝까지 가지 못한 RCA 실행 상태 (rca_agent_run.status)."""


@dataclass(frozen=True, slots=True)
class DocumentState:
    kind: ReportKind
    title: str
    document_no: str | None
    status_label: str
    available: bool
    """열어 볼 수 있는지 (보고서가 있고 그 단계에 도달함)."""


def document_states(
    status: str,
    *,
    incident_no: str,
    rca_no: str | None,
    capa_no: str | None,
    completion_no: str | None,
    rca_run_status: str | None = None,
) -> list[DocumentState]:
    """사건 진행 상태로 보고서 5종의 상태 문구를 만든다."""
    i = stage_of(status)

    def at(s: str) -> bool:
        return i == stage_of(s)

    def past(s: str) -> bool:
        return i > stage_of(s)

    if at(INCIDENT_DRAFT):
        incident = "작성 중"
    elif at(INCIDENT_REVIEW):
        incident = "공정 엔지니어 확인 중"
    else:
        incident = "공정 엔지니어 확인 완료"

    if i < stage_of(RCA_RUNNING):
        rca = NOT_STARTED
    elif at(RCA_RUNNING):
        rca = "RCA 분석 실패" if rca_run_status in RCA_STOPPED else "RCA 분석 중"
    elif at(RCA_WRITING):
        rca = "공정 엔지니어 작성 중"
    elif at(RCA_REVIEW):
        rca = "품질 담당자 검토 중"
    else:
        rca = "승인 완료"

    if i < stage_of(CAPA_WRITING):
        capa = NOT_STARTED
    elif at(CAPA_WRITING):
        capa = "품질 담당자 작성 중" if capa_no else "초안 생성 대기"
    else:
        capa = "승인 완료"

    if i < stage_of(CAPA_RUNNING):
        effectiveness = NOT_STARTED
    elif at(CAPA_RUNNING):
        effectiveness = "조치 수행 후 평가"
    else:
        effectiveness = "평가 완료"

    if i < stage_of(COMPLETION_WRITING):
        completion = NOT_STARTED
    elif at(COMPLETION_WRITING):
        completion = "품질 담당자 작성 중"
    else:
        completion = "종결"

    return [
        DocumentState("incident", "발생 보고서", incident_no, incident, True),
        DocumentState("rca", "RCA 보고서", rca_no, rca, rca_no is not None),
        DocumentState("capa", "CAPA 보고서", capa_no, capa, capa_no is not None),
        DocumentState(
            "effectiveness",
            "유효성 평가 보고서",
            capa_no if i >= stage_of(CAPA_RUNNING) else None,
            effectiveness,
            capa_no is not None and i >= stage_of(CAPA_RUNNING),
        ),
        DocumentState(
            "completion", "완료 보고서", completion_no, completion, completion_no is not None
        ),
    ]


def report_documents(row: Mapping[str, Any]) -> list[ReportDocument]:
    """사건 목록 행(`IncidentRepository.get_row`)으로 보고서 5종의 상태 문구."""
    return [
        ReportDocument(
            kind=d.kind,
            title=d.title,
            document_no=d.document_no,
            status_label=d.status_label,
            available=d.available,
        )
        for d in document_states(
            row["status"],
            incident_no=row["incident_no"],
            rca_no=row["rca_no"],
            capa_no=row["capa_no"],
            completion_no=row["completion_no"],
            rca_run_status=row["rca_run_status"],
        )
    ]


def lifecycle_stages(status: str) -> list[tuple[str, StageState]]:
    """대시보드 배치 카드의 단계 (일탈 발생 → RCA → CAPA → 일탈 완료)."""
    i = stage_of(status)
    bounds = (
        ("일탈 발생", stage_of(INCIDENT_DRAFT), stage_of(INCIDENT_REVIEW)),
        ("RCA", stage_of(RCA_RUNNING), stage_of(RCA_REVIEW)),
        ("CAPA", stage_of(CAPA_WRITING), stage_of(COMPLETION_WRITING)),
        ("일탈 완료", stage_of(CLOSED), stage_of(CLOSED)),
    )
    stages: list[tuple[str, StageState]] = []
    for name, first, last in bounds:
        if i > last or (name == "일탈 완료" and i == last):
            state: StageState = "done"
        elif first <= i <= last:
            state = "current"
        else:
            state = "waiting"
        stages.append((name, state))
    return stages
