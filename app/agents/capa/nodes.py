"""CAPA 부모 그래프 노드: 안별 팬아웃(`write_one`)과 결과 조립(`finish`).

안 하나가 실패해도 나머지는 이어 간다 — 실패한 안은 `failures`에 사유와 함께 남고,
서비스가 해당 안만 다시 쓰게 한다.
"""

import logging

from langchain_core.runnables import RunnableConfig
from langgraph.types import Send

from app.agents.capa.state import CONTEXT_KEY, CapaState, WriteTask
from app.agents.capa.write import MAX_ATTEMPTS, max_tool_calls
from app.agents.progress import emit_step
from app.schemas.capa_agent import CapaFailure, CapaResult, CapaTask

logger = logging.getLogger(__name__)

WRITE_STAGE = 1
"""진행 단계 번호. CAPA 실행은 안마다 한 단계(작성)로 보여 준다."""
ERROR_REASON = "작성 중 오류"
_ACTION_ORDER = {"시정조치": 0, "예방조치": 1}
_STAGE_ORDER = {"초안": 0, "평가 계획": 1}


def _label(task: CapaTask) -> str:
    return f"R{task.cause_no} {task.action_type} {task.stage}"


def fan_out(state: CapaState) -> list[Send] | str:
    """안마다 `write_one`을 따로 돌린다. 쓸 안이 없으면 곧바로 finish."""
    tasks = state.get("tasks") or []
    if not tasks:
        return "finish"
    causes = {c.cause_no: c for c in state.get("causes") or []}
    sends = []
    for task in tasks:
        cause = causes.get(task.cause_no)
        if cause is None:  # 서비스가 입력을 잘못 만든 구성 오류
            raise ValueError(f"task refers to unknown cause_no {task.cause_no}")
        sends.append(
            Send(
                "write_one",
                WriteTask(
                    capa_context=state[CONTEXT_KEY],
                    cause=cause,
                    task=task,
                    notes=state.get("notes") or [],
                ),
            )
        )
    return sends


def make_write_one(write_graph):
    async def write_one(payload: WriteTask, config: RunnableConfig) -> dict:
        task = payload["task"]
        label = _label(task)
        data = {
            "cause_no": task.cause_no,
            "action_type": task.action_type,
            "task_stage": task.stage,
        }
        start = emit_step(WRITE_STAGE, label, event="start", **data)
        failure_reason: str | None = None
        item = None
        try:
            sub_config = {
                **config,
                "recursion_limit": MAX_ATTEMPTS * (2 * max_tool_calls(config) + 6) + 10,
            }
            out = await write_graph.ainvoke(
                {
                    CONTEXT_KEY: payload["capa_context"],
                    "cause": payload["cause"],
                    "task": task,
                    "notes": payload["notes"],
                },
                sub_config,
            )
            item = out.get("item")
            if item is None:
                failure_reason = out.get("error") or ERROR_REASON
        except Exception as exc:
            # 안 하나가 실패해도 나머지는 이어 간다. 사유만 남기고 내용은 남기지 않는다.
            logger.warning(
                "capa write failed",
                extra={
                    "cause_no": task.cause_no,
                    "action_type": task.action_type,
                    "stage": task.stage,
                    "error_type": type(exc).__name__,
                },
            )
            failure_reason = ERROR_REASON
        done = emit_step(WRITE_STAGE, label, event="done", ok=item is not None, **data)
        if item is not None:
            return {"items": [item], "steps": [start, done]}
        failure = CapaFailure(
            cause_no=task.cause_no,
            action_type=task.action_type,
            stage=task.stage,
            reason=failure_reason or ERROR_REASON,
        )
        return {"failures": [failure], "steps": [start, done]}

    return write_one


def finish(state: CapaState) -> dict:
    def order(x):
        return (x.cause_no, _ACTION_ORDER[x.action_type], _STAGE_ORDER[x.stage])

    return {
        "result": CapaResult(
            items=sorted(state.get("items") or [], key=order),
            failures=sorted(state.get("failures") or [], key=order),
        )
    }
