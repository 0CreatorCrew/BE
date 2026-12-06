"""CAPA 그래프 전체 실행 (대본 모델 + 합성 컨텍스트 + 실제 툴·검증)."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage

from app.agents.capa.graph import build_capa_graph
from app.agents.capa.nodes import ERROR_REASON
from app.agents.capa.state import CONTEXT_KEY
from app.agents.capa.verify import PROPOSAL_NOTE
from app.agents.capa.write import MAX_ATTEMPTS, MAX_TOOL_CALLS_KEY, REJECTED_REASON
from app.agents.tools import document_tools
from app.core.exceptions import VectorStoreUnavailableError
from app.schemas.capa_agent import (
    ActionDraft,
    CapaCause,
    CapaResult,
    CapaTask,
    PlanDraft,
    RejectedRevision,
)
from tests.agents.capa.fake_model import ScriptedCapaModel, TaskKey, tool_results
from tests.agents.tools.conftest import make_context

pytestmark = pytest.mark.anyio

CAUSE = CapaCause(
    cause_no=1,
    category_6m="방법",
    cause_desc="투입 준비 중 용기를 개방한 채 59분 대기해 혼합분말이 흡습했다.",
    adoption_evidence="투입 직전 수분 4.03%, 최대 배출력 288 N.",
)
NOTES = ["개방·밀폐 비교시험에서 밀폐 조건의 치핑이 0.6%였다."]


def task(action_type="시정조치", stage="초안", **kw) -> CapaTask:
    return CapaTask(cause_no=1, action_type=action_type, stage=stage, **kw)


def search_turn(key: TaskKey, messages: list[BaseMessage]) -> AIMessage:
    if tool_results(messages):
        return AIMessage(content="조사 끝")
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "search_regulation",
                "args": {"query": "분말 개방 대기"},
                "id": f"s_{key[0]}_{key[1]}_{key[2]}",
                "type": "tool_call",
            }
        ],
    )


def action(key: TaskKey, _messages: list[BaseMessage], **kw: Any) -> ActionDraft:
    base = {
        "cause_no": key[0],
        "action_type": key[1],
        "rationale": "비교시험에서 밀폐 조건의 치핑이 적었다",
        "risk_desc": "혼합분말 흡습" if key[1] == "시정조치" else "다른 품목의 흡습",
        "action_desc": "밀폐 상태로 대기·이송하고 개방 시각을 기록한다",
        "scope": "제품 13",
        "chunk_ids": ["KGMP-1"],
        "containment_proposal": "배치 일부 보류" if key[1] == "시정조치" else "",
    }
    return ActionDraft(**base | kw)


def plan(key: TaskKey, _messages: list[BaseMessage], **kw: Any) -> PlanDraft:
    base = {
        "cause_no": key[0],
        "action_type": key[1],
        "rationale": "후속 배치로 확인",
        "eval_metric": "후속 배치의 치핑 폐기량 비교",
        "eval_scope": "후속 배치 기록",
        "eval_period": "후속 배치",
        "acceptance_criteria": "제안: 치핑 폐기량이 줄었는지 확인",
        "chunk_ids": [],
    }
    return PlanDraft(**base | kw)


def model(overrides: dict | None = None) -> ScriptedCapaModel:
    structured = {ActionDraft: action, PlanDraft: plan} | (overrides or {})
    return ScriptedCapaModel(structured, search_turn)


async def run(
    scripted: ScriptedCapaModel,
    tasks: list[CapaTask],
    *,
    max_tool_calls: int | None = None,
    max_concurrency: int | None = None,
    causes: list[CapaCause] | None = None,
) -> dict[str, Any]:
    graph = build_capa_graph(lambda _name: scripted)
    configurable: dict[str, Any] = {"model": "fake"}
    if max_tool_calls is not None:
        configurable[MAX_TOOL_CALLS_KEY] = max_tool_calls
    config: dict[str, Any] = {"configurable": configurable}
    if max_concurrency is not None:
        config["max_concurrency"] = max_concurrency
    return await graph.ainvoke(
        {
            CONTEXT_KEY: make_context(),
            "causes": causes if causes is not None else [CAUSE],
            "tasks": tasks,
            "notes": NOTES,
        },
        config,
    )


async def test_drafts_are_verified_and_ordered(kgmp) -> None:
    kgmp(["KGMP-1", "KGMP-2"])
    scripted = model()
    out = await run(scripted, [task("예방조치"), task("시정조치")])
    result: CapaResult = out["result"]

    assert [(i.action_type, i.stage) for i in result.items] == [
        ("시정조치", "초안"),
        ("예방조치", "초안"),
    ]
    assert result.failures == []
    corrective, preventive = (i.action for i in result.items)
    assert [(e.kind, e.ref, e.location) for e in corrective.evidence] == [
        ("document", "KGMP-1", "PDF 100쪽")
    ]
    assert corrective.containment_proposal == "배치 일부 보류"
    assert preventive.containment_proposal is None
    # 단계별 툴만 묶인다 (초안에는 통계 비교 툴이 없다)
    assert "compare_groups" not in scripted.bound_tools[(1, "시정조치", "초안")]
    assert "search_regulation" in scripted.bound_tools[(1, "시정조치", "초안")]


async def test_progress_steps_are_returned_for_every_task(kgmp) -> None:
    kgmp(["KGMP-1"])
    out = await run(model(), [task("시정조치"), task("예방조치")])
    events = sorted((s.data["action_type"], s.data["event"]) for s in out["steps"])
    assert events == [
        ("시정조치", "done"),
        ("시정조치", "start"),
        ("예방조치", "done"),
        ("예방조치", "start"),
    ]
    assert all(s.stage == 1 and s.data["ok"] for s in out["steps"] if s.data["event"] == "done")
    # 진행 기록에는 조치 내용이 들어가지 않는다
    assert all("밀폐" not in s.text and "밀폐" not in str(s.data) for s in out["steps"])


async def test_number_not_in_the_input_is_marked_as_agent_proposal(kgmp) -> None:
    kgmp(["KGMP-1"])
    scripted = model(
        {ActionDraft: lambda k, m: action(k, m, action_desc="개방 시간을 10분 이내로 제한한다")}
    )
    out = await run(scripted, [task()])
    desc = out["result"].items[0].action.action_desc
    assert PROPOSAL_NOTE.format(numbers="10분") in desc


async def test_rejected_citation_is_fed_back_and_rewritten(kgmp) -> None:
    kgmp(["KGMP-1"])
    attempts: list[int] = []

    def draft(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        attempts.append(1)
        return action(key, messages, chunk_ids=["made-up"] if len(attempts) == 1 else ["KGMP-1"])

    scripted = model({ActionDraft: draft})
    out = await run(scripted, [task()])

    assert len(attempts) == 2 and out["result"].failures == []
    assert [e.ref for e in out["result"].items[0].action.evidence] == ["KGMP-1"]
    retry_prompt = str(scripted.structured_calls[1][1][-1].content)
    assert "made-up" in retry_prompt and "검증을 통과하지 못했습니다" in retry_prompt
    # 첫 시도에는 거부 내용이 없다
    assert "검증을 통과하지 못했습니다" not in str(scripted.structured_calls[0][1][-1].content)


async def test_gives_up_after_max_attempts_but_other_tasks_continue(kgmp) -> None:
    kgmp(["KGMP-1"])

    def bad_for_preventive(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        return action(key, messages, chunk_ids=["made-up"] if key[1] == "예방조치" else ["KGMP-1"])

    scripted = model({ActionDraft: bad_for_preventive})
    out = await run(scripted, [task("시정조치"), task("예방조치")])
    result: CapaResult = out["result"]

    assert [i.action_type for i in result.items] == ["시정조치"]
    assert [(f.action_type, f.reason) for f in result.failures] == [("예방조치", REJECTED_REASON)]
    preventive_calls = [c for c in scripted.structured_calls if c[0][1] == "예방조치"]
    assert len(preventive_calls) == MAX_ATTEMPTS
    assert "made-up" not in repr(result)  # 거부된 내용은 결과에 남지 않는다


async def test_unexpected_error_in_one_task_does_not_stop_the_others(kgmp) -> None:
    kgmp(["KGMP-1"])

    def explode_for_preventive(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        if key[1] == "예방조치":
            raise RuntimeError("secret internal detail")
        return action(key, messages)

    out = await run(model({ActionDraft: explode_for_preventive}), [task(), task("예방조치")])
    result: CapaResult = out["result"]
    assert [i.action_type for i in result.items] == ["시정조치"]
    assert [(f.action_type, f.reason) for f in result.failures] == [("예방조치", ERROR_REASON)]
    assert "secret" not in repr(result)  # 내부 오류 내용은 결과에 싣지 않는다


async def test_tool_budget_stops_the_research_loop(kgmp) -> None:
    kgmp(["KGMP-1"])
    seen: list[int] = []

    def always_search(key: TaskKey, messages: list[BaseMessage]) -> AIMessage:
        n = len(tool_results(messages))
        seen.append(n)
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "search_regulation",
                    "args": {"query": "q"},
                    "id": f"c{n}",
                    "type": "tool_call",
                }
            ],
        )

    scripted = ScriptedCapaModel({ActionDraft: action, PlanDraft: plan}, always_search)
    out = await run(scripted, [task()], max_tool_calls=2)
    assert max(seen) == 2  # 호출 2번까지만 실행되고 그다음 요청은 버려진다
    assert out["result"].failures == []


async def test_plan_stage_uses_statistics_tools_and_approved_action_numbers(kgmp) -> None:
    kgmp(["KGMP-1"])
    approved = {"action_desc": "대기 시간을 20분으로 제한한다", "scope": "제품 13"}
    scripted = model(
        {
            PlanDraft: lambda k, m: plan(
                k,
                m,
                eval_metric="대기 20분 준수 여부와 치핑 폐기량",
                acceptance_criteria="대상 품목 100%에서 치핑 폐기 없음",
            )
        }
    )
    out = await run(scripted, [task("시정조치", "평가 계획", approved_action=approved)])
    content = out["result"].items[0].plan

    assert "compare_groups" in scripted.bound_tools[(1, "시정조치", "평가 계획")]
    assert PROPOSAL_NOTE.format(numbers="20분") not in content.eval_metric  # 승인된 조치의 값
    assert PROPOSAL_NOTE.format(numbers="100%") in content.acceptance_criteria
    assert out["result"].items[0].action is None


async def test_rejected_revision_reaches_the_prompt(kgmp) -> None:
    kgmp(["KGMP-1"])
    rejected = RejectedRevision(reason="적용 범위를 명시해 주세요", fields={"scope": "제품 13"})
    scripted = model()
    await run(scripted, [task("예방조치", rejected=rejected)])
    first = str(scripted.structured_calls[0][1][0].content) + "".join(
        str(m.content) for m in scripted.structured_calls[0][1]
    )
    assert "적용 범위를 명시해 주세요" in first and "[직전 반려안]" in first


async def test_search_outage_still_produces_a_draft_without_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(_settings):
        raise VectorStoreUnavailableError

    monkeypatch.setattr(document_tools, "get_vector_search_repository", unavailable)
    scripted = model({ActionDraft: lambda k, m: action(k, m, chunk_ids=[])})
    out = await run(scripted, [task()])

    assert out["result"].items[0].action.evidence == []
    last = str(scripted.structured_calls[0][1][-1].content)
    assert "규정 검색을 할 수 없었습니다" in last


async def test_warning_chunks_cannot_be_cited(kgmp) -> None:
    kgmp(["KGMP-1"], warning="개정 전 조문")
    out = await run(model(), [task()])
    assert out["result"].items == []
    assert out["result"].failures[0].reason == REJECTED_REASON


async def test_no_tasks_gives_an_empty_result() -> None:
    out = await run(model(), [])
    assert out["result"] == CapaResult(items=[], failures=[])


async def test_task_for_an_unknown_cause_is_a_configuration_error() -> None:
    with pytest.raises(ValueError, match="unknown cause_no"):
        await run(model(), [CapaTask(cause_no=9, action_type="시정조치", stage="초안")])


SECOND_CAUSE = CapaCause(
    cause_no=2,
    category_6m="자재",
    cause_desc="주성분 로트 205의 수분이 높았다.",
    adoption_evidence="로트 205 배치의 수분이 평소보다 높았다.",
)


def _tasks_for(*cause_nos: int) -> list[CapaTask]:
    return [
        CapaTask(cause_no=n, action_type=t, stage="초안")
        for n in cause_nos
        for t in ("시정조치", "예방조치")
    ]


async def test_each_task_is_written_from_its_own_cause(kgmp) -> None:
    kgmp(["KGMP-1"])
    scripted = model()
    out = await run(scripted, _tasks_for(1, 2), causes=[CAUSE, SECOND_CAUSE])

    assert [(i.cause_no, i.action_type) for i in out["result"].items] == [
        (1, "시정조치"),
        (1, "예방조치"),
        (2, "시정조치"),
        (2, "예방조치"),
    ]
    for key, messages in scripted.structured_calls:
        text = "".join(str(m.content) for m in messages)
        mine, other = (CAUSE, SECOND_CAUSE) if key[0] == 1 else (SECOND_CAUSE, CAUSE)
        assert mine.cause_desc in text and other.cause_desc not in text


async def test_max_concurrency_limits_parallel_writing(kgmp) -> None:
    kgmp(["KGMP-1"])
    serial = ScriptedCapaModel({ActionDraft: action, PlanDraft: plan}, search_turn, delay=0.02)
    await run(serial, _tasks_for(1, 2), causes=[CAUSE, SECOND_CAUSE], max_concurrency=1)
    assert serial.max_active == 1

    parallel = ScriptedCapaModel({ActionDraft: action, PlanDraft: plan}, search_turn, delay=0.02)
    out = await run(parallel, _tasks_for(1, 2), causes=[CAUSE, SECOND_CAUSE], max_concurrency=4)
    assert parallel.max_active > 1 and len(out["result"].items) == 4


async def test_unknown_tool_name_does_not_break_the_run_and_gives_no_citation_credit(
    kgmp,
) -> None:
    kgmp(["KGMP-1"])

    def hallucinated(key: TaskKey, messages: list[BaseMessage]) -> AIMessage:
        if tool_results(messages):
            return AIMessage(content="조사 끝")
        return AIMessage(
            content="",
            tool_calls=[{"name": "delete_everything", "args": {}, "id": "x1", "type": "tool_call"}],
        )

    # 검색을 한 번도 하지 않았으므로 KGMP-1을 인용하면 거부된다 (실제 검색 결과에 없다)
    cites = ScriptedCapaModel({ActionDraft: action, PlanDraft: plan}, hallucinated)
    out = await run(cites, [task()])
    assert out["result"].items == []
    assert out["result"].failures[0].reason == REJECTED_REASON

    # 인용 없이 쓰면 통과한다 — 없는 툴 호출은 오류 메시지가 되어 돌아올 뿐 실행을 깨지 않는다
    clean = ScriptedCapaModel(
        {ActionDraft: lambda k, m: action(k, m, chunk_ids=[]), PlanDraft: plan}, hallucinated
    )
    out = await run(clean, [task()])
    assert [i.action_type for i in out["result"].items] == ["시정조치"]
    assert out["result"].items[0].action.evidence == []
