"""CAPA 흐름 그래프 노드: 쓰기(`write`), 사람 검토(`review`), 실패 후 대기(`hold`),
조치 대기(`execute`).

`review`·`hold`·`execute`는 `interrupt()`로 멈춘다. 서비스가 사람의 결정을
`Command(resume=ReviewAnswer)`로 넘기면 같은 thread에서 이어 간다. 안의 내용·버전·승인 여부는
모두 이 state가 들고 있다.
"""

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END
from langgraph.types import interrupt

from app.agents.capa import evaluation
from app.agents.capa.state import CONTEXT_KEY, CapaFlowState
from app.agents.capa.write import MAX_ATTEMPTS, max_tool_calls
from app.agents.progress import emit_step
from app.schemas.capa_agent import (
    ACTION_FIELDS,
    DRAFT,
    EVAL,
    PLAN,
    PLAN_FIELDS,
    CapaCause,
    CapaItemResult,
    CapaTask,
    FlowPause,
    RejectedRevision,
    ReviewAnswer,
    task_label,
)

logger = logging.getLogger(__name__)

WRITE_STAGE = 1
"""진행 단계 번호. CAPA 실행은 안마다 한 단계(작성)로 보여 준다."""
ERROR_REASON = "작성 중 오류"
DONE = "완료"
WRITING, WAITING, HOLD, EXECUTION = "작성 중", "검토 대기", "재시도 대기", "조치 대기"


def content_fields(item: dict[str, Any]) -> dict[str, str]:
    """안(CapaItemResult dict)의 글 칸 → 값. 근거·판정 대상 배치·빈 칸은 뺀다."""
    content = item.get("action") or item.get("plan") or item.get("evaluation") or {}
    return {
        k: v for k, v in content.items() if k not in ("evidence", "eval_batches") and v is not None
    }


def initial_state(cause: CapaCause, action_type: str) -> CapaFlowState:
    """새 흐름의 입력. 컨텍스트·notes는 서비스가 더한다."""
    return {
        "cause": cause.model_dump(mode="json"),
        "action_type": action_type,
        "stage": DRAFT,
        "status": WRITING,
        "revision": {},
        "current": None,
        "approved": {},
        "rejected": None,
        "error": None,
    }


def restore_state(
    cause: CapaCause,
    action_type: str,
    *,
    revisions: dict[str, int],
    approved: dict[str, CapaItemResult],
    pending: CapaItemResult | None,
    rejected_reason: str | None,
    executed: bool,
) -> tuple[CapaFlowState, str]:
    """검토 이력(정본)으로 흐름을 다시 세운다 (thread가 없거나 이력과 다를 때).

    `(state, as_node)`를 돌려준다. `as_node`가 낸 값처럼 쓰면 그 노드의 엣지가 다음 노드를 정한다.
    - `pending` 검토 대기 → `write`가 낸 것처럼: 다음은 review (그 내용으로 다시 멈춘다)
    - `pending` 반려 → `review`가 낸 것처럼: 다음은 write (반려 사유를 넣어 다시 쓴다)
    - 없음 → 승인된 다음 단계로: 초안까지 승인 → 평가 계획을 쓴다, 평가 계획까지 승인 →
      확정(`executed`) 전이면 조치 대기, 뒤면 유효성 평가를 쓴다, 유효성 평가까지 승인 → 끝
    """
    state = initial_state(cause, action_type)
    state["revision"] = dict(revisions)
    state["approved"] = {s: item.model_dump(mode="json") for s, item in approved.items()}
    if pending is not None and rejected_reason is None:
        state |= {"stage": pending.stage, "status": WAITING}
        state["current"] = pending.model_dump(mode="json")
        return state, "write"
    if pending is not None:
        fields = content_fields(pending.model_dump(mode="json"))
        state["stage"] = pending.stage
        state["rejected"] = RejectedRevision(reason=rejected_reason, fields=fields).model_dump()
    elif EVAL in approved:
        state |= {"stage": DONE, "status": DONE}
    elif PLAN in approved:
        state |= {"stage": EVAL, "status": WRITING if executed else EXECUTION}
    elif DRAFT in approved:
        state["stage"] = PLAN
    return state, "review"


def _task(state: CapaFlowState) -> CapaTask:
    stage = state["stage"]
    approved_action = approved_plan = facts = None
    if stage in (PLAN, EVAL):
        fields = content_fields(state["approved"][DRAFT])
        approved_action = {k: v for k, v in fields.items() if k in ACTION_FIELDS}
    if stage == EVAL:
        approved_plan = content_fields(state["approved"][PLAN])
        # CAPA 보고서에서 사람이 고친 값(확정 조치)이 원안보다 우선한다. 키는 원안 그대로
        if confirmed := state.get("confirmed"):
            approved_action = _overlay(approved_action, confirmed, ACTION_FIELDS)
            approved_plan = _overlay(approved_plan, confirmed, PLAN_FIELDS)
        focus = state[CONTEXT_KEY].focus
        facts = evaluation.for_action(
            evaluation.assess(focus, state.get("eval_batches") or []),
            approved_plan.get("criteria_basis"),
        )
    rejected = state.get("rejected")
    return CapaTask(
        cause_no=state["cause"]["cause_no"],
        action_type=state["action_type"],
        stage=stage,
        approved_action=approved_action,
        approved_plan=approved_plan,
        evaluation=facts,
        rejected=RejectedRevision.model_validate(rejected) if rejected else None,
    )


def _overlay(base: dict[str, Any], values: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """`keys` 칸을 `values`의 값(None 제외)으로 바꾼다. 원안에 없던 칸도 채운다."""
    return base | {k: values[k] for k in keys if values.get(k) is not None}


def make_write(write_graph):
    async def write(state: CapaFlowState, config: RunnableConfig) -> dict:
        task = _task(state)
        label = task_label(task.cause_no, task.action_type, task.stage)
        data = {
            "cause_no": task.cause_no,
            "action_type": task.action_type,
            "task_stage": task.stage,
        }
        emit_step(WRITE_STAGE, label, event="start", **data)
        failure: str | None = None
        item: CapaItemResult | None = None
        try:
            sub_config = {
                **config,
                "recursion_limit": MAX_ATTEMPTS * (2 * max_tool_calls(config) + 6) + 10,
            }
            out = await write_graph.ainvoke(
                {
                    CONTEXT_KEY: state[CONTEXT_KEY],
                    "cause": CapaCause.model_validate(state["cause"]),
                    "task": task,
                    "notes": state.get("notes") or [],
                },
                sub_config,
            )
            item = out.get("item")
            if item is None:
                failure = out.get("error") or ERROR_REASON
        except Exception as exc:
            # 내용은 남기지 않는다. 흐름은 hold에서 사람(다시 시작)을 기다린다.
            logger.warning(
                "capa write failed",
                extra={**data, "error_type": type(exc).__name__},
            )
            failure = ERROR_REASON
        emit_step(WRITE_STAGE, label, event="done", ok=item is not None, **data)
        # 큰 컨텍스트는 checkpoint에 남기지 않는다 (재개 때 서비스가 다시 넣는다)
        cleared: dict[str, Any] = {CONTEXT_KEY: None, "eval_batches": None, "confirmed": None}
        if item is None:
            return {**cleared, "status": HOLD, "error": failure}
        revisions = state.get("revision") or {}
        revision = {**revisions, task.stage: revisions.get(task.stage, 0) + 1}
        return {
            **cleared,
            "status": WAITING,
            "current": item.model_dump(mode="json"),
            "revision": revision,
            "rejected": None,
            "error": None,
        }

    return write


def _wait_for_person(pause: FlowPause) -> ReviewAnswer:
    """멈춘 곳을 알리고(interrupt) 서비스가 넘긴 결정(`Command(resume=…)`)을 받는다."""
    return ReviewAnswer.model_validate(interrupt(pause.model_dump(mode="json")))


def review(state: CapaFlowState) -> dict:
    """검토 대기. 사람의 승인·반려를 기다린다."""
    stage = state["stage"]
    revision = state["revision"][stage]
    pause = FlowPause(
        kind="review",
        stage=stage,
        revision=revision,
        content=CapaItemResult.model_validate(state["current"]),
    )
    answer = _wait_for_person(pause)
    if answer.decision == "재시도" or answer.revision != revision:
        # 서비스가 이력·버전을 확인한 뒤 넘기므로 여기 오면 구성 오류다
        raise ValueError(f"unexpected review answer {answer.decision} v{answer.revision}")
    current = state["current"]
    if answer.decision == "반려":
        rejected = RejectedRevision(reason=answer.reason or "", fields=content_fields(current))
        return {"status": WRITING, "rejected": rejected.model_dump(), "current": None}
    approved = {**state.get("approved", {}), stage: current}
    if stage == DRAFT:
        return {"stage": PLAN, "status": WRITING, "approved": approved, "current": None}
    if stage == PLAN:  # CAPA 보고서 승인(= 조치 완료)을 기다린다
        return {"stage": EVAL, "status": EXECUTION, "approved": approved, "current": None}
    return {"stage": DONE, "status": DONE, "approved": approved, "current": None}


def hold(state: CapaFlowState) -> dict:
    """작성 실패. 다시 시작(재시도)을 기다린다."""
    pause = FlowPause(kind="retry", stage=state["stage"], reason=state.get("error") or ERROR_REASON)
    answer = _wait_for_person(pause)
    if answer.decision != "재시도":
        raise ValueError(f"unexpected retry answer {answer.decision}")
    return {"status": WRITING, "error": None}


def execute(state: CapaFlowState) -> dict:
    """조치 대기. CAPA 보고서가 승인되면(= 조치 완료) 서비스가 이어 유효성 평가를 쓴다."""
    answer = _wait_for_person(FlowPause(kind="execution", stage=EVAL))
    if answer.decision != "조치 완료":
        raise ValueError(f"unexpected execution answer {answer.decision}")
    return {"status": WRITING}


def after_write(state: CapaFlowState) -> str:
    return "review" if state["status"] == WAITING else "hold"


def after_review(state: CapaFlowState) -> str:
    if state["status"] == DONE:
        return END
    return "execute" if state["status"] == EXECUTION else "write"
