"""CAPA 검토 흐름의 순수 함수: 흐름(thread)과 이력으로 안마다 할 일을 정한다. DB 없이 돈다."""

from datetime import datetime

from app.models import CapaActionRevision
from app.schemas.capa_agent import CapaCause, ReviewAnswer
from app.services.agent_service import ThreadState
from app.services.capa_agent_service import (
    FlowTask,
    StageState,
    capa_number,
    group_states,
    overall_judgment,
    plan_flow,
)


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


CAUSE = CapaCause(cause_no=1, category_6m="방법", cause_desc="원인 1", adoption_evidence="근거")


def thread(*, stage="초안", interrupt=None, next_=(), cause=CAUSE) -> ThreadState:
    return ThreadState(
        values={"cause": cause.model_dump(mode="json"), "stage": stage},
        interrupts=[interrupt] if interrupt else [],
        next=next_,
    )


ACTION = {"risk_desc": "위험", "action_desc": "안", "scope": "범위", "rationale": "이유"}


def waiting(seq=1, revision=1, stage="초안", **kw) -> CapaActionRevision:
    return row(1, "시정조치", stage, seq, revision, "검토 대기", **{**ACTION, **kw})


def review(stage="초안", revision=1, **kw) -> dict:
    content = {"cause_no": 1, "action_type": "시정조치", "stage": stage}
    content["action"] = {**ACTION, **kw}
    return {"kind": "review", "stage": stage, "revision": revision, "content": content}


def plan(th: ThreadState, *rows: CapaActionRevision, executed: bool = False):
    return plan_flow(CAUSE, "시정조치", th, group_states(rows), executed=executed)


def test_new_action_starts_from_the_draft() -> None:
    task = plan(ThreadState())
    assert (task.step, task.stage, task.reset) == ("start", "초안", False)


def test_thread_for_a_replaced_cause_is_reset() -> None:
    old = CapaCause(cause_no=1, category_6m="방법", cause_desc="옛 원인", adoption_evidence="")
    task = plan(thread(interrupt=review(), cause=old))
    assert (task.step, task.reset) == ("start", True)


def test_waiting_for_review_is_left_alone() -> None:
    assert plan(thread(interrupt=review()), waiting()) is None


def test_lost_thread_is_restored_from_the_history_not_rewritten() -> None:
    # thread가 사라졌다 (memory 백엔드 재시작 등). 새로 쓰면 사람이 본 v1과 다른 v1이 생긴다
    task = plan(ThreadState(), waiting())
    values, as_node = task.restore
    assert (task.step, task.reset, as_node) == ("restore", False, "write")  # 다음 = review
    assert (values["stage"], values["status"], values["revision"]) == (
        "초안",
        "검토 대기",
        {"초안": 1},
    )
    assert values["current"]["action"]["action_desc"] == "안"


def test_restored_flow_carries_the_saved_decision() -> None:
    approved = [waiting(), row(1, "시정조치", "초안", 2, 1, "승인")]
    values, as_node = plan(ThreadState(), *approved).restore
    assert (as_node, values["stage"], values["status"]) == ("review", "평가 계획", "작성 중")
    assert values["approved"]["초안"]["action"]["scope"] == "범위"

    rejected = [waiting(), row(1, "시정조치", "초안", 2, 1, "반려", reason="범위를 명시")]
    values, as_node = plan(ThreadState(), *rejected).restore
    assert (as_node, values["stage"]) == ("review", "초안")  # 다음 = write (사유 반영)
    assert values["rejected"]["reason"] == "범위를 명시"


def test_flow_that_differs_from_the_history_is_restored() -> None:
    # 같은 v1인데 흐름의 안이 사람이 본 안과 다르다 (동시 실행 등)
    task = plan(thread(interrupt=review(action_desc="다른 안")), waiting())
    assert (task.step, task.reset) == ("restore", True)
    # 흐름이 이력보다 뒤처졌다
    rows = [waiting(), row(1, "시정조치", "초안", 2, 1, "반려", reason="x"), waiting(3, 2)]
    assert plan(thread(interrupt=review()), *rows).step == "restore"


def test_finished_flow_is_left_alone() -> None:
    assert plan(thread(stage="완료")) is None


def test_failed_writing_is_retried() -> None:
    task = plan(thread(interrupt={"kind": "retry", "stage": "초안", "reason": "작성 중 오류"}))
    assert (task.step, task.answer.decision) == ("resume", "재시도")


def test_run_that_broke_midway_continues_from_its_checkpoint() -> None:
    task = plan(thread(stage="평가 계획", next_=("write",)))
    assert (task.step, task.stage) == ("continue", "평가 계획")


def test_pause_missing_from_the_history_is_only_recorded() -> None:
    # 흐름은 v2 검토 대기로 멈췄는데 이력에는 v1 반려까지만 있다 (저장 전에 멈춤)
    rows = [waiting(action_desc="이전 안"), row(1, "시정조치", "초안", 2, 1, "반려", reason="x")]
    task = plan(thread(interrupt=review(revision=2)), *rows)
    assert (task.step, task.stage) == ("record", "초안")


def test_saved_decision_that_did_not_reach_the_flow_is_resumed() -> None:
    rows = [waiting(), row(1, "시정조치", "초안", 2, 1, "반려", reason="범위를 명시해 주세요")]
    task = plan(thread(interrupt=review()), *rows)
    assert task.step == "resume"
    assert task.answer == ReviewAnswer(decision="반려", revision=1, reason="범위를 명시해 주세요")


def test_only_tasks_that_write_need_the_batch_context() -> None:
    approved = row(1, "시정조치", "초안", 2, 1, "승인")
    assert plan(ThreadState()).writes  # 새 초안
    assert plan(thread(interrupt=review()), waiting(), approved).writes  # 초안 승인 → 평가 계획
    assert not plan(thread(interrupt=review(revision=2)), waiting()).writes  # 이력만 남김
    assert not plan(ThreadState(), waiting()).writes  # 검토 대기로 되돌림
    assert plan(ThreadState(), waiting(), approved).writes  # 되돌린 뒤 평가 계획을 씀
    approve = ReviewAnswer(decision="승인", revision=1)
    end = FlowTask(CAUSE, "시정조치", "평가 계획", "resume", approve)
    assert not end.writes  # 평가 계획 승인 → 끝


def test_action_wait_continues_to_the_evaluation_only_after_finalize() -> None:
    wait = thread(stage="유효성 평가", interrupt={"kind": "execution", "stage": "유효성 평가"})
    assert plan(wait) is None  # 확정 전: 조치를 기다린다
    task = plan(wait, executed=True)
    assert (task.step, task.stage, task.answer.decision) == ("resume", "유효성 평가", "조치 완료")
    assert task.writes


def test_lost_thread_after_plan_approval_restores_to_wait_or_evaluation() -> None:
    plan_ = {"eval_metric": "m", "eval_scope": "s", "eval_period": "p", "acceptance_criteria": "c"}
    rows = [
        waiting(),
        row(1, "시정조치", "초안", 2, 1, "승인"),
        row(1, "시정조치", "평가 계획", 1, 1, "검토 대기", rationale="r", **plan_),
        row(1, "시정조치", "평가 계획", 2, 1, "승인"),
    ]
    values, as_node = plan(ThreadState(), *rows).restore
    assert (as_node, values["stage"], values["status"]) == ("review", "유효성 평가", "조치 대기")
    task = plan(ThreadState(), *rows, executed=True)
    assert task.restore[0]["status"] == "작성 중" and task.writes


def test_stage_state_reads_the_last_event() -> None:
    assert StageState().status is None and StageState().revision == 0
    state = group_states(
        [row(1, "시정조치", "초안", 2, 1, "승인"), row(1, "시정조치", "초안", 1, 1, "검토 대기")]
    )[(1, "시정조치", "초안")]
    assert [r.seq for r in state.rows] == [1, 2]  # 입력 순서와 상관없이 seq 순서
    assert state.status == "승인"


def test_capa_number_follows_the_rca_number() -> None:
    assert capa_number("RCA-2021-0102-850") == "CAPA-2021-0102-850"
    assert len(capa_number("RCA-" + "9" * 80)) == 50


def test_overall_judgment_maps_action_results_to_the_report_value() -> None:
    assert overall_judgment(["유효", "유효"]) == "효과적"
    assert overall_judgment(["유효", "미흡", "판단 보류"]) == "미흡"
    assert overall_judgment(["유효", "판단 보류"]) == "추가 관찰"


def test_after_capa_report_approval_only_the_evaluation_is_written() -> None:
    # 이력 없는 안(시드로 만든 계획 등): 확정 전에는 초안부터, 승인 뒤에는 쓸 것이 없다
    assert plan(ThreadState()).step == "start"
    assert plan(ThreadState(), executed=True) is None


def test_plan_approval_not_yet_in_the_flow_goes_straight_to_the_evaluation() -> None:
    plan_ = {"eval_metric": "m", "eval_scope": "s", "eval_period": "p", "acceptance_criteria": "c"}
    rows = [
        waiting(),
        row(1, "시정조치", "초안", 2, 1, "승인"),
        row(1, "시정조치", "평가 계획", 1, 1, "검토 대기", rationale="r", **plan_),
        row(1, "시정조치", "평가 계획", 2, 1, "승인"),
    ]
    pause = {
        "kind": "review",
        "stage": "평가 계획",
        "revision": 1,
        "content": {
            "cause_no": 1,
            "action_type": "시정조치",
            "stage": "평가 계획",
            "plan": {**plan_, "rationale": "r"},
        },
    }
    paused = thread(stage="평가 계획", interrupt=pause)
    assert plan(paused, *rows).step == "resume"  # 확정 전: 승인으로 이어 조치 대기
    task = plan(paused, *rows, executed=True)
    assert (task.step, task.stage, task.writes) == ("restore", "유효성 평가", True)


def test_evaluated_action_is_not_started_again() -> None:
    """평가가 승인된 안은 흐름이 어디에 있든 할 일이 없다 (다음은 품질 담당자의 평가 승인)."""
    done = row(1, "시정조치", "유효성 평가", 2, 1, "승인")
    written = row(1, "시정조치", "유효성 평가", 1, 1, "검토 대기", effectiveness="유효")
    pause = {"kind": "review", "stage": "유효성 평가", "revision": 1}
    for th in (ThreadState(), thread(stage="유효성 평가", interrupt=pause)):
        assert plan(th, written, done, executed=True) is None
