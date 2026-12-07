"""CAPA DTO·예외 매핑 테스트. DB 없이 돈다."""

from datetime import date
from typing import get_args

import pytest
from pydantic import ValidationError

from app.api.errors import _status_for
from app.core.exceptions import (
    CapaConflictError,
    CapaInputError,
    CapaNotFoundError,
    ProductNotFoundError,
)
from app.models.incident import CAPA_ACTION_TYPES, CAPA_REVISION_STAGES, CAPA_REVISION_STATUSES
from app.schemas import capa_agent, capa_review


def _finalize_action(**overrides) -> dict:
    return {
        "action_type": "시정조치",
        "cause_no": 1,
        "department": "품질보증팀",
        "due_date": date(2026, 12, 31),
        "assignee_id": 3,
        "acceptance_criteria": "후속 3배치 치핑 폐기율 1% 이하",
    } | overrides


def test_literals_match_orm_constants() -> None:
    # schema.sql CHECK와 같은 값이어야 저장이 거부되지 않는다
    assert get_args(capa_agent.ActionType.__value__) == CAPA_ACTION_TYPES
    assert get_args(capa_agent.Stage.__value__) == CAPA_REVISION_STAGES
    assert get_args(capa_review.RevisionStatus.__value__) == CAPA_REVISION_STATUSES


def test_every_action_type_has_a_code() -> None:
    assert capa_agent.ACTION_CODES == {"시정조치": "CA", "예방조치": "PA"}


def test_reject_requires_reason() -> None:
    with pytest.raises(ValidationError):
        capa_review.RejectRequest(expected_revision=1, reason="   ")
    request = capa_review.RejectRequest(expected_revision=1, reason=" 범위 명시 ")
    assert request.reason == "범위 명시"


@pytest.mark.parametrize("revision", [0, -1])
def test_expected_revision_starts_at_one(revision: int) -> None:
    with pytest.raises(ValidationError):
        capa_review.ApproveRequest(expected_revision=revision)


def test_finalize_requires_acceptance_criteria_and_people() -> None:
    capa_review.FinalizeRequest(actions=[_finalize_action()])
    for bad in (
        {"acceptance_criteria": " "},
        {"department": "x" * 51},
        {"assignee_id": 0},
        {"action_type": "CA"},
    ):
        with pytest.raises(ValidationError):
            capa_review.FinalizeRequest(actions=[_finalize_action(**bad)])


def test_finalize_rejects_empty_and_duplicate_actions() -> None:
    with pytest.raises(ValidationError):
        capa_review.FinalizeRequest(actions=[])
    with pytest.raises(ValidationError):
        capa_review.FinalizeRequest(actions=[_finalize_action(), _finalize_action()])
    both = [_finalize_action(), _finalize_action(action_type="예방조치")]
    capa_review.FinalizeRequest(actions=both)


def test_llm_output_rejects_screen_codes_and_empty_text() -> None:
    base = {
        "cause_no": 1,
        "action_type": "시정조치",
        "rationale": "RCA 비교시험 결과",
        "risk_desc": "혼합분말 흡습",
        "action_desc": "밀폐 대기·이송",
        "scope": "제품 13",
    }
    draft = capa_agent.ActionDraft(**base)
    assert draft.chunk_ids == [] and draft.containment_proposal == ""
    with pytest.raises(ValidationError):
        capa_agent.ActionDraft(**base | {"action_type": "CA"})
    with pytest.raises(ValidationError):
        capa_agent.ActionDraft(**base | {"action_desc": "  "})


def test_plan_draft_needs_every_evaluation_field() -> None:
    fields = {
        "cause_no": 1,
        "action_type": "예방조치",
        "rationale": "후속 배치로 확인",
        "eval_metric": "치핑 폐기율",
        "eval_scope": "후속 3배치",
        "eval_period": "3배치",
        "acceptance_criteria": "제안: 1% 이하",
    }
    capa_agent.PlanDraft(**fields)
    for key in ("eval_metric", "eval_scope", "eval_period", "acceptance_criteria"):
        with pytest.raises(ValidationError):
            capa_agent.PlanDraft(**fields | {key: ""})


def test_capa_errors_map_to_http_status() -> None:
    assert _status_for(CapaNotFoundError(1)) == 404
    assert _status_for(CapaConflictError("busy", code="capa_running")) == 409
    assert _status_for(CapaInputError("no assignee")) == 422
    # 기존 매핑은 그대로
    assert _status_for(ProductNotFoundError(1)) == 404
