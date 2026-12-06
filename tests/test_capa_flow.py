"""CAPA 검토 흐름의 순수 함수: 이력으로 상태를 읽고 다음에 쓸 안을 정한다. DB 없이 돈다."""

from datetime import datetime

from app.models import CapaActionRevision, RcaRootCause
from app.schemas.capa_agent import CapaItemResult
from app.services.capa_service import (
    StageState,
    _needs_content,
    capa_number,
    group_states,
    pending_tasks,
)

CAUSES = [
    RcaRootCause(
        cause_no=n, rca_id=1, category_6m="방법", cause_desc=f"원인 {n}", adoption_evidence=""
    )
    for n in (1, 2)
]


def row(cause_no, action_type, stage, seq, revision, status, **kw) -> CapaActionRevision:
    return CapaActionRevision(
        rca_id=1,
        cause_no=cause_no,
        action_type=action_type,
        stage=stage,
        seq=seq,
        revision=revision,
        status=status,
        evidence=[],
        recorded_at=datetime(2026, 12, 7),
        **kw,
    )


def tasks(*rows: CapaActionRevision, only=None):
    return [
        (t.cause_no, t.action_type, t.stage)
        for t in pending_tasks(CAUSES, group_states(rows), only=only)
    ]


def test_nothing_written_yet_needs_every_draft() -> None:
    assert tasks() == [
        (1, "시정조치", "초안"),
        (1, "예방조치", "초안"),
        (2, "시정조치", "초안"),
        (2, "예방조치", "초안"),
    ]


def test_waiting_for_review_is_left_alone() -> None:
    waiting = [
        row(c, t, "초안", 1, 1, "검토 대기", action_desc="x")
        for c in (1, 2)
        for t in ("시정조치", "예방조치")
    ]
    assert tasks(*waiting) == []


def test_approved_draft_asks_for_an_evaluation_plan_with_the_approved_content() -> None:
    rows = [
        row(
            1, "시정조치", "초안", 1, 1, "검토 대기",
            risk_desc="흡습", action_desc="밀폐", scope="제품 13",
            rationale="이유", containment_proposal="보류",
        ),
        row(1, "시정조치", "초안", 2, 1, "승인", reviewer_id=8),
    ]  # fmt: skip
    (task,) = pending_tasks(CAUSES, group_states(rows), only=(1, "시정조치"))
    assert (task.stage, task.rejected) == ("평가 계획", None)
    # 즉시조치 제안·제안 이유는 평가 계획 입력에 넣지 않는다
    assert task.approved_action == {"risk_desc": "흡습", "action_desc": "밀폐", "scope": "제품 13"}


def test_rejected_draft_is_rewritten_with_reason_and_previous_content() -> None:
    rows = [
        row(1, "예방조치", "초안", 1, 1, "검토 대기", action_desc="이전 안", scope="모호"),
        row(1, "예방조치", "초안", 2, 1, "반려", reason="적용 범위를 명시해 주세요", reviewer_id=8),
    ]
    (task,) = pending_tasks(CAUSES, group_states(rows), only=(1, "예방조치"))
    assert task.stage == "초안"
    assert task.rejected.reason == "적용 범위를 명시해 주세요"
    assert task.rejected.fields == {"action_desc": "이전 안", "scope": "모호"}


def test_rewritten_draft_waits_again_and_new_version_has_no_rejection() -> None:
    rows = [
        row(1, "예방조치", "초안", 1, 1, "검토 대기", action_desc="이전 안"),
        row(1, "예방조치", "초안", 2, 1, "반려", reason="x"),
        row(1, "예방조치", "초안", 3, 2, "검토 대기", action_desc="새 안"),
    ]
    assert tasks(*rows, only=(1, "예방조치")) == []
    state = group_states(rows)[(1, "예방조치", "초안")]
    assert (state.revision, state.status, state.content.action_desc) == (2, "검토 대기", "새 안")


def test_approved_plan_finishes_the_action_and_rejected_plan_is_rewritten() -> None:
    base = [
        row(1, "시정조치", "초안", 1, 1, "검토 대기", action_desc="밀폐"),
        row(1, "시정조치", "초안", 2, 1, "승인"),
        row(1, "시정조치", "평가 계획", 1, 1, "검토 대기", eval_metric="치핑률"),
    ]
    assert tasks(*base, only=(1, "시정조치")) == []
    approved = [*base, row(1, "시정조치", "평가 계획", 2, 1, "승인")]
    assert tasks(*approved, only=(1, "시정조치")) == []
    rejected = [*base, row(1, "시정조치", "평가 계획", 2, 1, "반려", reason="기간을 정해 주세요")]
    (task,) = pending_tasks(CAUSES, group_states(rejected), only=(1, "시정조치"))
    assert task.stage == "평가 계획" and task.rejected.fields == {"eval_metric": "치핑률"}
    assert task.approved_action == {"action_desc": "밀폐"}


def test_only_limits_tasks_to_one_action() -> None:
    assert tasks(only=(2, "예방조치")) == [(2, "예방조치", "초안")]


def test_stage_state_reads_the_last_event() -> None:
    assert StageState().status is None and StageState().revision == 0
    state = group_states(
        [row(1, "시정조치", "초안", 2, 1, "승인"), row(1, "시정조치", "초안", 1, 1, "검토 대기")]
    )[(1, "시정조치", "초안")]
    assert [r.seq for r in state.rows] == [1, 2]  # 입력 순서와 상관없이 seq 순서
    assert state.status == "승인"


def test_stale_results_are_not_saved() -> None:
    def item(stage):
        return CapaItemResult(cause_no=1, action_type="시정조치", stage=stage)

    draft_waiting = row(1, "시정조치", "초안", 1, 1, "검토 대기")
    states = group_states([draft_waiting])
    # 이미 검토 대기인 안에 늦게 도착한 결과는 버린다
    assert not _needs_content(item("초안"), states[(1, "시정조치", "초안")], states)
    # 초안이 승인되기 전의 평가 계획 결과도 버린다
    assert not _needs_content(item("평가 계획"), StageState(), states)
    assert _needs_content(item("초안"), StageState(), {})
    approved = group_states([draft_waiting, row(1, "시정조치", "초안", 2, 1, "승인")])
    assert _needs_content(item("평가 계획"), StageState(), approved)


def test_capa_number_follows_the_rca_number() -> None:
    assert capa_number("RCA-2021-0102-850") == "CAPA-2021-0102-850"
    assert len(capa_number("RCA-" + "9" * 80)) == 50
