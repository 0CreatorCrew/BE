"""보고서 워크플로 규칙 (상태 전이·권한·화면 문구). DB 불필요."""

import pytest

from app.core.exceptions import PermissionDeniedError, ReportConflictError
from app.main import app
from app.models.incident import INCIDENT_STATUSES
from app.schemas.auth import UserProfile
from app.schemas.incident import DisplayStatus
from app.services import report_workflow as wf


def _profile(person_id: int, role: str | None) -> UserProfile:
    return UserProfile(person_id=person_id, login_id=f"u{person_id}", person_name=None, role=role)


ENGINEER = _profile(1, wf.ROLE_ENGINEER)
QA = _profile(2, wf.ROLE_QA)
ASSIGNED = {"engineer_id": 1, "qa_id": 2}


def test_lifecycle_covers_every_db_status() -> None:
    assert set(wf.LIFECYCLE) == set(INCIDENT_STATUSES)
    assert len(wf.LIFECYCLE) == len(INCIDENT_STATUSES)


def test_display_status_covers_every_db_status_in_order() -> None:
    """화면 상태 7개는 저장된 상태 9개를 빠짐·겹침 없이 진행 순서대로 묶는다."""
    assert tuple(wf.DISPLAY_STATUSES) == DisplayStatus.__value__.__args__
    assert tuple(s for group in wf.DISPLAY_STATUSES.values() for s in group) == wf.LIFECYCLE
    assert [wf.display_status(s) for s in wf.LIFECYCLE] == [
        "발생 보고서 검토 중",
        "발생 보고서 검토 중",
        "RCA 진행 중",
        "RCA 보고서 검토 중",
        "RCA 보고서 검토 중",
        "CAPA 보고서 검토 중",
        "CAPA 진행 중",
        "완료 보고서 검토 중",
        "완료",
    ]
    with pytest.raises(ValueError):
        wf.display_status("없는 상태")


def test_approve_steps_follow_lifecycle_in_order() -> None:
    order = [
        "incident.approve",
        "rca.submit",
        "rca.approve",
        "capa.approve",
        "effectiveness.approve",
        "capa.report_approve",
        "completion.approve",
    ]
    assert list(wf.APPROVE_STEPS) == order
    for action in order:
        step = wf.APPROVE_STEPS[action]
        if action == "capa.report_approve":  # 상태를 바꾸지 않는 승인
            assert (step.statuses, step.next_status) == ((wf.COMPLETION_WRITING,), None)
            continue
        assert step.next_status is not None
        assert all(wf.stage_of(step.next_status) > wf.stage_of(s) for s in step.statuses)
    assert wf.APPROVE_STEPS["completion.approve"].next_status == wf.CLOSED


def test_assignee_needs_role_and_batch_assignment() -> None:
    assert wf.is_assignee(ENGINEER, wf.ROLE_ENGINEER, **ASSIGNED)
    assert wf.is_assignee(QA, wf.ROLE_QA, **ASSIGNED)
    # 역할은 맞지만 이 배치 담당이 아님
    assert not wf.is_assignee(_profile(9, wf.ROLE_ENGINEER), wf.ROLE_ENGINEER, **ASSIGNED)
    # 담당자 ID는 맞지만 역할 문자열이 다름
    assert not wf.is_assignee(_profile(1, wf.ROLE_QA), wf.ROLE_ENGINEER, **ASSIGNED)
    # 담당자가 지정되지 않음
    assert not wf.is_assignee(ENGINEER, wf.ROLE_ENGINEER, engineer_id=None, qa_id=None)
    with pytest.raises(PermissionDeniedError):
        wf.require_assignee(QA, wf.ROLE_ENGINEER, **ASSIGNED)


def test_status_checks() -> None:
    step = wf.APPROVE_STEPS["incident.approve"]
    wf.require_status(wf.INCIDENT_REVIEW, step, "approve")
    with pytest.raises(ReportConflictError):
        wf.require_status(wf.RCA_RUNNING, step, "approve")  # 이미 승인됨


def test_can_do_matches_checks() -> None:
    edit = wf.EDIT_STEPS["incident"]
    assert wf.can_do(ENGINEER, edit, wf.INCIDENT_DRAFT, **ASSIGNED)
    assert not wf.can_do(ENGINEER, edit, wf.RCA_RUNNING, **ASSIGNED)
    assert not wf.can_do(QA, edit, wf.INCIDENT_DRAFT, **ASSIGNED)
    assert not wf.can_do(None, edit, wf.INCIDENT_DRAFT, **ASSIGNED)


def test_missing_treats_blank_as_missing() -> None:
    assert wf.missing({"a": None, "b": "  ", "c": "x", "d": 0, "e": False}) == ["a", "b"]


def test_pending_statuses_by_role() -> None:
    assert wf.pending_statuses(wf.ROLE_ENGINEER) == (
        wf.INCIDENT_DRAFT,
        wf.INCIDENT_REVIEW,
        wf.RCA_WRITING,
    )
    assert wf.pending_statuses(wf.ROLE_QA) == (
        wf.RCA_REVIEW,
        wf.CAPA_WRITING,
        wf.COMPLETION_WRITING,
    )
    assert wf.pending_statuses(None) == ()
    assert wf.pending_statuses("관리자") == ()


def test_stage_owner_role() -> None:
    assert wf.stage_owner_role(wf.INCIDENT_DRAFT) == wf.ROLE_ENGINEER
    assert wf.stage_owner_role(wf.RCA_WRITING) == wf.ROLE_ENGINEER
    assert wf.stage_owner_role(wf.RCA_REVIEW) == wf.ROLE_QA
    assert wf.stage_owner_role(wf.CLOSED) == wf.ROLE_QA


def _labels(status: str, **numbers: object) -> dict[str, tuple[str, bool]]:
    docs = wf.document_states(
        status,
        incident_no="INC-1",
        rca_no=numbers.get("rca_no"),  # type: ignore[arg-type]
        capa_no=numbers.get("capa_no"),  # type: ignore[arg-type]
        completion_no=numbers.get("completion_no"),  # type: ignore[arg-type]
        rca_run_status=numbers.get("rca_run_status"),  # type: ignore[arg-type]
    )
    return {d.kind: (d.status_label, d.available) for d in docs}


def test_document_states_before_rca() -> None:
    labels = _labels(wf.INCIDENT_REVIEW)
    assert labels["incident"] == ("공정 엔지니어 확인 중", True)
    assert labels["rca"] == ("작성 전", False)
    assert labels["capa"] == ("작성 전", False)
    assert labels["effectiveness"] == ("작성 전", False)
    assert labels["completion"] == ("작성 전", False)


def test_document_states_show_stopped_rca() -> None:
    for run_status in ("failed", "cancelled"):
        stopped = _labels(wf.RCA_RUNNING, rca_run_status=run_status)
        assert stopped["rca"] == ("RCA 분석 실패", False)
    assert _labels(wf.RCA_RUNNING, rca_run_status="running")["rca"] == ("RCA 분석 중", False)
    # 실패한 뒤 단계가 넘어갔으면 단계 문구
    assert _labels(wf.RCA_WRITING, rca_run_status="failed")["rca"][0] == "공정 엔지니어 작성 중"


def test_document_states_through_closure() -> None:
    assert _labels(wf.RCA_RUNNING)["rca"] == ("RCA 분석 중", False)
    assert _labels(wf.RCA_REVIEW, rca_no="RCA-1")["rca"] == ("품질 담당자 검토 중", True)
    assert _labels(wf.CAPA_WRITING, rca_no="RCA-1")["capa"] == ("초안 생성 대기", False)
    running = _labels(wf.CAPA_RUNNING, rca_no="RCA-1", capa_no="CAPA-1")
    assert running["capa"] == ("승인 완료", True)
    assert running["effectiveness"] == ("조치 수행 후 평가", True)
    closed = _labels(wf.CLOSED, rca_no="RCA-1", capa_no="CAPA-1", completion_no="CR-1")
    assert closed == {
        "incident": ("공정 엔지니어 확인 완료", True),
        "rca": ("승인 완료", True),
        "capa": ("승인 완료", True),
        "effectiveness": ("평가 완료", True),
        "completion": ("종결", True),
    }


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (wf.INCIDENT_DRAFT, ["current", "waiting", "waiting", "waiting"]),
        (wf.RCA_WRITING, ["done", "current", "waiting", "waiting"]),
        (wf.CAPA_RUNNING, ["done", "done", "current", "waiting"]),
        (wf.COMPLETION_WRITING, ["done", "done", "current", "waiting"]),
        (wf.CLOSED, ["done", "done", "done", "done"]),
    ],
)
def test_lifecycle_stages(status: str, expected: list[str]) -> None:
    stages = wf.lifecycle_stages(status)
    assert [name for name, _ in stages] == ["일탈 발생", "RCA", "CAPA", "일탈 완료"]
    assert [state for _, state in stages] == expected


def test_action_codes() -> None:
    assert wf.action_code("시정조치", 1) == "CA-R1-01"
    assert wf.action_code("예방조치", 12) == "PA-R12-01"


def test_evidence_lines() -> None:
    assert wf.evidence_lines("설비 정비기록 EQ-1\n\n 시험 타정 기록 \n") == [
        "설비 정비기록 EQ-1",
        "시험 타정 기록",
    ]
    assert wf.evidence_lines(None) == []


# ── 요청 본문 ────────────────────────────────────────────────────────────────

APPROVALS = (
    "/api/v1/incidents/{incident_id}/approve",
    "/api/v1/rca/{incident_id}/report/submit",
    "/api/v1/rca/{incident_id}/report/approve",
    "/api/v1/capa/{incident_id}/approve",
    "/api/v1/capa/{incident_id}/effectiveness/approve",
    "/api/v1/completion/{incident_id}/approve",
)


def test_requests_do_not_take_version() -> None:
    """승인·발송은 본문이 없고, 어떤 요청 본문에도 version 칸이 없다."""
    spec = app.openapi()
    for path in APPROVALS:
        assert "requestBody" not in spec["paths"][path]["post"], path

    bodies = {
        schema.get("$ref", "").rpartition("/")[2]
        for operations in spec["paths"].values()
        for operation in operations.values()
        for content in operation.get("requestBody", {}).get("content", {}).values()
        for schema in (content["schema"], *content["schema"].get("anyOf", []))
    } - {""}
    assert "IncidentReportUpdate" in bodies
    schemas = spec["components"]["schemas"]
    assert [b for b in bodies if "version" in schemas[b].get("properties", {})] == []
