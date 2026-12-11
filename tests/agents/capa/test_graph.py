"""안 하나 쓰기 (`write` 서브그래프): 대본 모델 + 합성 컨텍스트 + 실제 툴·검증.

사람 검토를 포함한 흐름(interrupt ⇄ resume)은 `test_flow.py`."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage

from app.agents.capa.state import CONTEXT_KEY
from app.agents.capa.verify import PROPOSAL_NOTE
from app.agents.capa.write import (
    MAX_ATTEMPTS,
    MAX_TOOL_CALLS_KEY,
    REJECTED_REASON,
    build_write_graph,
)
from app.agents.tools import document_tools
from app.core.exceptions import VectorStoreUnavailableError
from app.core.llm_models import ModelTask
from app.schemas.capa_agent import (
    ActionDraft,
    CapaCause,
    CapaItemResult,
    CapaTask,
    EvalDraft,
    PlanDraft,
    RejectedRevision,
)
from tests.agents.capa.fake_model import ScriptedCapaModel, TaskKey, tool_results
from tests.agents.routing import RoutingProbe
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
    if tool_results(messages) or key[2] == "유효성 평가":  # 평가에는 규정 검색 툴이 없다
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


def evaluate(key: TaskKey, _messages: list[BaseMessage], **kw: Any) -> EvalDraft:
    base = {
        "cause_no": key[0],
        "action_type": key[1],
        "rationale": "조치 후 배치 수율로 확인",
        "eval_result": "조치 후 배치가 모두 하한 이상이다",
        "judgment_basis": "밀폐 대기 뒤 수율이 회복됐다",
        "chunk_ids": [],
    }
    return EvalDraft(**base | kw)


def model(overrides: dict | None = None) -> ScriptedCapaModel:
    structured = {ActionDraft: action, PlanDraft: plan, EvalDraft: evaluate} | (overrides or {})
    return ScriptedCapaModel(structured, search_turn)


class Written:
    """안 하나를 쓴 결과 (`write` 서브그래프의 출력)."""

    def __init__(self, out: dict[str, Any]) -> None:
        self.item: CapaItemResult | None = out.get("item")
        self.error: str | None = out.get("error")


async def write(
    scripted: ScriptedCapaModel,
    task_: CapaTask,
    *,
    max_tool_calls: int | None = None,
) -> Written:
    graph = build_write_graph(lambda _name: scripted)
    configurable: dict[str, Any] = {"model": "fake"}
    if max_tool_calls is not None:
        configurable[MAX_TOOL_CALLS_KEY] = max_tool_calls
    out = await graph.ainvoke(
        {CONTEXT_KEY: make_context(), "cause": CAUSE, "task": task_, "notes": NOTES},
        {"configurable": configurable},
    )
    return Written(out)


async def test_each_llm_call_uses_its_task_model(kgmp) -> None:
    """CAPA 쓰기의 조사·초안이 자기 작업의 모델을 요청하고 `task:` tag를 붙인다."""
    kgmp(["KGMP-1", "KGMP-2"])
    probe = RoutingProbe(model())

    await build_write_graph(probe.factory).ainvoke(
        {CONTEXT_KEY: make_context(), "cause": CAUSE, "task": task("시정조치"), "notes": NOTES},
        probe.config(),
    )

    expected = {ModelTask.CAPA_WRITE_RESEARCH, ModelTask.CAPA_WRITE_DRAFT}
    assert probe.requested == expected
    assert probe.tagged == {str(t) for t in expected}


async def test_drafts_are_verified(kgmp) -> None:
    kgmp(["KGMP-1", "KGMP-2"])
    scripted = model()
    corrective = (await write(scripted, task("시정조치"))).item.action
    preventive = (await write(scripted, task("예방조치"))).item.action

    assert [(e.kind, e.ref, e.location) for e in corrective.evidence] == [
        ("document", "KGMP-1", "PDF 100쪽")
    ]
    assert corrective.containment_proposal == "배치 일부 보류"
    assert preventive.containment_proposal is None
    # 단계별 툴만 묶인다 (초안에는 통계 비교 툴이 없다)
    assert "compare_groups" not in scripted.bound_tools[(1, "시정조치", "초안")]
    assert "search_regulation" in scripted.bound_tools[(1, "시정조치", "초안")]
    assert "search_sop" in scripted.bound_tools[(1, "시정조치", "초안")]
    assert "search_sop" in scripted.bound_tools[(1, "예방조치", "초안")]
    assert "get_batch_values" in scripted.bound_tools[(1, "시정조치", "초안")]


async def test_number_not_in_the_input_is_marked_as_agent_proposal(kgmp) -> None:
    kgmp(["KGMP-1"])
    scripted = model(
        {ActionDraft: lambda k, m: action(k, m, action_desc="개방 시간을 10분 이내로 제한한다")}
    )
    desc = (await write(scripted, task())).item.action.action_desc
    assert PROPOSAL_NOTE.format(numbers="10분") in desc


async def test_rejected_citation_is_fed_back_and_rewritten(kgmp) -> None:
    kgmp(["KGMP-1"])
    attempts: list[int] = []

    def draft(key: TaskKey, messages: list[BaseMessage]) -> ActionDraft:
        attempts.append(1)
        return action(key, messages, chunk_ids=["made-up"] if len(attempts) == 1 else ["KGMP-1"])

    scripted = model({ActionDraft: draft})
    written = await write(scripted, task())

    assert len(attempts) == 2 and written.error is None
    assert [e.ref for e in written.item.action.evidence] == ["KGMP-1"]
    retry_prompt = str(scripted.structured_calls[1][1][-1].content)
    assert "made-up" in retry_prompt and "검증을 통과하지 못했습니다" in retry_prompt
    # 첫 시도에는 거부 내용이 없다
    assert "검증을 통과하지 못했습니다" not in str(scripted.structured_calls[0][1][-1].content)


async def test_gives_up_after_max_attempts(kgmp) -> None:
    kgmp(["KGMP-1"])
    scripted = model({ActionDraft: lambda k, m: action(k, m, chunk_ids=["made-up"])})
    written = await write(scripted, task("예방조치"))

    assert written.item is None and written.error == REJECTED_REASON
    assert len(scripted.structured_calls) == MAX_ATTEMPTS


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
    written = await write(scripted, task(), max_tool_calls=2)
    assert max(seen) == 2  # 호출 2번까지만 실행되고 그다음 요청은 버려진다
    assert written.error is None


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
    item = (await write(scripted, task("시정조치", "평가 계획", approved_action=approved))).item

    assert "compare_groups" in scripted.bound_tools[(1, "시정조치", "평가 계획")]
    assert PROPOSAL_NOTE.format(numbers="20분") not in item.plan.eval_metric  # 승인된 조치의 값
    assert PROPOSAL_NOTE.format(numbers="100%") in item.plan.acceptance_criteria
    assert item.action is None


async def test_rejected_revision_reaches_the_prompt(kgmp) -> None:
    kgmp(["KGMP-1"])
    rejected = RejectedRevision(reason="적용 범위를 명시해 주세요", fields={"scope": "제품 13"})
    scripted = model()
    await write(scripted, task("예방조치", rejected=rejected))
    first = "".join(str(m.content) for m in scripted.structured_calls[0][1])
    assert "적용 범위를 명시해 주세요" in first and "[직전 반려안]" in first


async def test_search_outage_still_produces_a_draft_without_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(_settings):
        raise VectorStoreUnavailableError

    monkeypatch.setattr(document_tools, "get_vector_search_repository", unavailable)
    scripted = model({ActionDraft: lambda k, m: action(k, m, chunk_ids=[])})
    written = await write(scripted, task())

    assert written.item.action.evidence == []
    last = str(scripted.structured_calls[0][1][-1].content)
    assert "규정 검색을 할 수 없었습니다" in last


async def test_warning_chunks_cannot_be_cited(kgmp) -> None:
    kgmp(["KGMP-1"], warning="개정 전 조문")
    written = await write(model(), task())
    assert written.item is None and written.error == REJECTED_REASON


async def test_each_task_is_written_from_its_own_cause(kgmp) -> None:
    kgmp(["KGMP-1"])
    scripted = model()
    await write(scripted, task())
    text = "".join(str(m.content) for m in scripted.structured_calls[0][1])
    assert CAUSE.cause_desc in text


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
    written = await write(cites, task())
    assert written.item is None and written.error == REJECTED_REASON

    # 인용 없이 쓰면 통과한다 — 없는 툴 호출은 오류 메시지가 되어 돌아올 뿐 실행을 깨지 않는다
    clean = ScriptedCapaModel(
        {ActionDraft: lambda k, m: action(k, m, chunk_ids=[]), PlanDraft: plan}, hallucinated
    )
    written = await write(clean, task())
    assert written.item.action_type == "시정조치" and written.item.action.evidence == []
