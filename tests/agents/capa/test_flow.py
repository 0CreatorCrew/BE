"""CAPA 흐름 그래프: 안 하나 = thread 하나. 초안 → 검토(interrupt) → 평가 계획 → 검토 →
조치 대기(interrupt) → 유효성 평가 → 검토 → 끝.

대본 모델 + 실제 툴·검증 + InMemorySaver. 사람의 결정은 `Command(resume=ReviewAnswer)`로 넘긴다.
"""

from typing import Any

import pytest
from langchain_core.messages import BaseMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agents.capa.graph import build_capa_graph
from app.agents.capa.nodes import DONE, ERROR_REASON, initial_state
from app.agents.capa.state import CONTEXT_KEY
from app.agents.capa.write import REJECTED_REASON
from app.schemas.capa_agent import ActionDraft, FlowPause, ReviewAnswer
from tests.agents.capa.fake_model import ScriptedCapaModel, TaskKey
from tests.agents.capa.test_graph import CAUSE, NOTES, action, model
from tests.agents.tools.conftest import make_context

pytestmark = pytest.mark.anyio


class Flow:
    """한 안의 흐름(thread). `go`는 다음 멈춤까지 돌리고 멈춘 곳을 돌려준다 (끝나면 None)."""

    def __init__(self, scripted: ScriptedCapaModel, action_type: str = "시정조치") -> None:
        self.saver = InMemorySaver()
        self.graph = build_capa_graph(lambda _name: scripted).copy(
            update={"checkpointer": self.saver}
        )
        self.config: dict[str, Any] = {"configurable": {"thread_id": "t", "model": "fake"}}
        self.action_type = action_type
        self.steps: list[dict] = []

    async def go(self, flow_input: Any) -> FlowPause | None:
        async for event in self.graph.astream(
            flow_input, self.config, stream_mode="custom", durability="exit"
        ):
            self.steps.append(event.content[0])
        snapshot = await self.graph.aget_state(self.config)
        if not snapshot.interrupts:
            return None
        return FlowPause.model_validate(snapshot.interrupts[0].value)

    async def start(self) -> FlowPause | None:
        update = {CONTEXT_KEY: make_context(), "notes": NOTES}
        return await self.go({**initial_state(CAUSE, self.action_type), **update})

    async def answer(self, decision: str, revision: int | None = None, reason=None, **update):
        resume = ReviewAnswer(decision=decision, revision=revision, reason=reason).model_dump()
        update = {CONTEXT_KEY: make_context(), "notes": NOTES} | update
        return await self.go(Command(resume=resume, update=update))

    async def values(self) -> dict[str, Any]:
        return (await self.graph.aget_state(self.config)).values


async def test_one_thread_carries_the_whole_review_flow(kgmp) -> None:
    kgmp(["KGMP-1"])
    scripted = model()
    flow = Flow(scripted)

    draft = await flow.start()
    assert (draft.kind, draft.stage, draft.revision) == ("review", "초안", 1)
    assert draft.content.action.evidence[0].ref == "KGMP-1"

    # 반려 → 같은 단계를 사유를 넣어 다시 쓴다 (새 버전)
    rewritten = await flow.answer("반려", 1, "적용 범위를 명시해 주세요")
    assert (rewritten.stage, rewritten.revision) == ("초안", 2)
    prompt = "".join(str(m.content) for m in scripted.structured_calls[-1][1])
    assert "적용 범위를 명시해 주세요" in prompt and "[직전 반려안]" in prompt

    # 승인 → 승인된 조치로 평가 계획을 쓴다
    evaluation = await flow.answer("승인", 2)
    assert (evaluation.stage, evaluation.revision) == ("평가 계획", 1)
    plan_prompt = "".join(str(m.content) for m in scripted.structured_calls[-1][1])
    assert draft.content.action.action_desc in plan_prompt

    # 평가 계획 승인 → 조치 대기 (확정을 기다린다, LLM 호출 없음)
    calls = len(scripted.structured_calls)
    waiting = await flow.answer("승인", 1)
    assert (waiting.kind, waiting.stage) == ("execution", "유효성 평가")
    assert len(scripted.structured_calls) == calls

    # 조치 완료(확정) → 조치 후 배치로 유효성 평가. 판정은 서버가 정한다
    after = [
        {"order_id": 9, "step_no": 3, "batch_no": "901", "yield_pct": 98.4},
        {"order_id": 10, "step_no": 3, "batch_no": "902", "yield_pct": 98.9},
    ]
    evaluation = await flow.answer("조치 완료", eval_batches=after)
    assert (evaluation.kind, evaluation.stage, evaluation.revision) == ("review", "유효성 평가", 1)
    content = evaluation.content.evaluation
    assert content.effectiveness == "유효"
    assert [b.batch_no for b in content.eval_batches] == ["901", "902"]
    eval_prompt = "".join(str(m.content) for m in scripted.structured_calls[-1][1])
    assert "조치 후 배치 901" in eval_prompt and "판정: 유효" in eval_prompt

    # 유효성 평가 승인 → 흐름 끝
    assert await flow.answer("승인", 1) is None
    values = await flow.values()
    assert (values["stage"], values["status"]) == (DONE, DONE)
    assert set(values["approved"]) == {"초안", "평가 계획", "유효성 평가"}
    assert values["revision"] == {"초안": 2, "평가 계획": 1, "유효성 평가": 1}
    assert values["eval_batches"] is None  # 쓰고 나면 비운다


async def test_evaluation_without_later_batches_is_on_hold(kgmp) -> None:
    kgmp(["KGMP-1"])
    flow = Flow(model())
    await flow.start()
    await flow.answer("승인", 1)
    await flow.answer("승인", 1)
    evaluation = await flow.answer("조치 완료", eval_batches=[])
    assert evaluation.content.evaluation.effectiveness == "판단 보류"


async def test_big_context_is_not_kept_in_the_checkpoint(kgmp) -> None:
    kgmp(["KGMP-1"])
    flow = Flow(model())
    await flow.start()
    values = await flow.values()
    assert values[CONTEXT_KEY] is None
    assert "messages" not in values  # 툴 루프는 서브그래프 안에만 있다


async def test_failed_writing_waits_for_retry_without_the_details(kgmp) -> None:
    kgmp(["KGMP-1"])
    failures = {"left": 1}

    def flaky(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        if failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("secret internal detail")
        return action(key, messages)

    flow = Flow(model({ActionDraft: flaky}))
    held = await flow.start()
    assert (held.kind, held.stage, held.reason) == ("retry", "초안", ERROR_REASON)
    assert "secret" not in str(await flow.values())

    again = await flow.answer("재시도")
    assert (again.kind, again.revision) == ("review", 1)


async def test_rejected_citations_wait_for_retry(kgmp) -> None:
    kgmp(["KGMP-1"])
    flow = Flow(model({ActionDraft: lambda k, m: action(k, m, chunk_ids=["made-up"])}))
    held = await flow.start()
    assert (held.kind, held.reason) == ("retry", REJECTED_REASON)
    assert "made-up" not in str(await flow.values())


async def test_progress_steps_mark_start_and_end_of_writing(kgmp) -> None:
    kgmp(["KGMP-1"])
    flow = Flow(model(), "예방조치")
    await flow.start()
    assert [(s["data"]["event"], s["data"]["task_stage"]) for s in flow.steps] == [
        ("start", "초안"),
        ("done", "초안"),
    ]
    assert flow.steps[-1]["data"]["ok"] is True
    assert all("밀폐" not in str(s) for s in flow.steps)  # 진행 기록에 조치 내용은 없다


async def test_answer_for_another_revision_is_refused(kgmp) -> None:
    kgmp(["KGMP-1"])
    flow = Flow(model())
    await flow.start()
    with pytest.raises(ValueError, match="unexpected review answer"):
        await flow.answer("승인", 2)
