"""3단계 5 Why 서브그래프. 가설 하나마다 따로 돈다 (부모 그래프가 Send로 팬아웃).

```
START → investigate ⇄ tools → conclude → verify → END
```
- investigate: 6M별 playbook 툴만 묶은 모델이 툴을 부른다.
  툴 호출 한도를 넘거나 툴을 안 부르면 conclude.
- conclude: 지금까지의 대화(툴 결과 포함)로 `FiveWhyDraft`를 구조화 출력.
- verify: 근거 규칙을 결정적으로 적용한다 (`verify_chain`).
  `확인`은 이 루프에서 성공한 툴 호출을 근거로 가리킬 때만 남고, 아니면 `추정`으로 내린다.

메시지는 서브그래프 안에만 있고 부모 state로 섞이지 않는다.
"""

import json
from collections.abc import Callable
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from app.agents.rca import prompts
from app.agents.rca.state import CONTEXT_KEY
from app.agents.tools import build_investigation_tools, search_regulation
from app.agents.tools._tooling import as_context
from app.schemas.investigation import EvidenceRef
from app.schemas.rca_agent import (
    MAX_WHYS,
    EvidenceKind,
    FiveWhyChain,
    FiveWhyDraft,
    Hypothesis,
    Screening,
    WhyEvidence,
    WhyStep,
)

type ModelFactory = Callable[[str], BaseChatModel]

DEFAULT_MAX_TOOL_CALLS = 10
MAX_TOOL_CALLS_KEY = "rca_max_tool_calls"
"""configurable 키. 가설 하나에서 부를 수 있는 툴 호출 수."""

STAT_TOOLS = {
    "list_variables",
    "compare_to_usual",
    "detect_outliers",
    "correlate_with_outcome",
    "compare_groups",
    "rank_factors",
}
RECORD_TOOLS = {"get_focus_batch", "get_batch_values", "get_batch_records", "find_batches"}
DOCUMENT_TOOLS = {"search_regulation"}
TOOL_LABELS = {
    "get_focus_batch": "조사 배치 정보",
    "get_batch_values": "배치 값 비교",
    "get_batch_records": "배치 기록",
    "find_batches": "같은 로트·설비 배치",
    "list_variables": "분석 변수 목록",
    "compare_to_usual": "평소 값 비교",
    "detect_outliers": "이상치 분석",
    "correlate_with_outcome": "수율 순위상관",
    "compare_groups": "그룹 비교",
    "rank_factors": "변수 중요도",
}


class FiveWhyState(TypedDict, total=False):
    rca_context: Any
    screening: Screening
    hypothesis: Hypothesis
    messages: Annotated[list[AnyMessage], add_messages]
    tool_calls_used: int
    draft: FiveWhyDraft
    chain: FiveWhyChain


def max_tool_calls(config: RunnableConfig) -> int:
    return int(config.get("configurable", {}).get(MAX_TOOL_CALLS_KEY, DEFAULT_MAX_TOOL_CALLS))


def evidence_kind(tool: str) -> EvidenceKind:
    if tool in DOCUMENT_TOOLS:
        return "document"
    if tool in RECORD_TOOLS:
        return "record"
    return "stat"


def _answered_messages(messages: list[AnyMessage]) -> list[AnyMessage]:
    """응답(ToolMessage)이 없는 tool_calls를 가진 AIMessage를 뺀다 (한도 초과로 멈춘 경우)."""
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    result = []
    for m in messages:
        if isinstance(m, AIMessage) and m.tool_calls:
            if any(c["id"] not in answered for c in m.tool_calls):
                continue
        result.append(m)
    return result


def tool_call_log(messages: list[AnyMessage]) -> dict[str, dict[str, Any]]:
    """tool_call_id → {id, name, args, error, content}. 응답이 있는 호출만."""
    calls: dict[str, dict[str, Any]] = {}
    for m in messages:
        if isinstance(m, AIMessage):
            for c in m.tool_calls:
                calls[c["id"]] = {"id": c["id"], "name": c["name"], "args": c["args"]}
    log: dict[str, dict[str, Any]] = {}
    for m in messages:
        if isinstance(m, ToolMessage) and m.tool_call_id in calls:
            log[m.tool_call_id] = {
                **calls[m.tool_call_id],
                "error": m.status == "error",
                "content": m.content,
            }
    return log


def _document_ref(content: Any, summary: str) -> EvidenceRef | None:
    try:
        results = json.loads(content)["results"]
    except (TypeError, ValueError, KeyError):
        return None
    if not results:
        return None
    cited = [r for r in results if r.get("chunk_id") and r["chunk_id"] in summary]
    chosen = cited[0] if cited else results[0]
    return EvidenceRef.model_validate(chosen["evidence"]) if chosen.get("evidence") else None


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def _verified_evidence(summary: str, call: dict[str, Any]) -> WhyEvidence:
    name = call["name"]
    args = call["args"] or {}
    variables = _as_list(args.get("variables"))
    batches = _as_list(args.get("batch_nos"))
    kind = evidence_kind(name)
    if kind == "document":
        ref = _document_ref(call["content"], summary)
    else:
        target = ",".join(variables or batches) or name
        ref = EvidenceRef(kind="db", label=TOOL_LABELS.get(name, name), ref=f"{name}:{target}")
    return WhyEvidence(
        kind=kind, summary=summary, tool=name, variables=variables, batches=batches, ref=ref
    )


def verify_chain(
    hypothesis: Hypothesis, draft: FiveWhyDraft, messages: list[AnyMessage]
) -> FiveWhyChain:
    """LLM이 정리한 5 Why에 근거 규칙을 적용한다.

    - evidence의 tool_call_id가 이 루프에서 성공한 툴 호출이면 근거로 인정 (툴 이름·변수·배치 붙임).
    - 없거나 오류였던 호출을 가리키면 전문지식(domain) 근거로 내린다.
    - 데이터·문서 근거가 하나도 없는 Why는 `추정`.
    """
    log = tool_call_log(messages)
    whys: list[WhyStep] = []
    for i, why in enumerate(draft.whys[:MAX_WHYS], start=1):
        evidence: list[WhyEvidence] = []
        for ev in why.evidence:
            call = log.get(ev.tool_call_id or "")
            if ev.kind != "domain" and call is not None and not call["error"]:
                evidence.append(_verified_evidence(ev.summary, call))
            else:
                evidence.append(WhyEvidence(kind="domain", summary=ev.summary))
        confirmed = any(e.kind != "domain" for e in evidence)
        whys.append(
            WhyStep(
                seq=i,
                question=why.question,
                answer=why.answer,
                confirmation="확인" if confirmed else "추정",
                evidence=evidence,
            )
        )
    tools_used = list(dict.fromkeys(c["name"] for c in log.values()))
    stop_reason = draft.stop_reason
    if not whys:
        stop_reason = stop_reason or "근거를 찾지 못함"
    return FiveWhyChain(
        hypothesis_code=hypothesis.code,
        whys=whys,
        stop_reason=stop_reason,
        verdict=draft.verdict,
        tools_used=tools_used,
    )


def data_gap_chain(hypothesis: Hypothesis, yield_text: str) -> FiveWhyChain:
    """분석 데이터가 없는 가설. LLM을 부르지 않고 추가 조사 항목으로 남긴다."""
    return FiveWhyChain(
        hypothesis_code=hypothesis.code,
        whys=[
            WhyStep(
                seq=1,
                question=f"왜 수율이 {yield_text}인가 — {hypothesis.category_6m} 영향이 있었나",
                answer=f"{hypothesis.title}: 분석 데이터에 없어 확인할 수 없음",
                confirmation="추정",
            )
        ],
        stop_reason=hypothesis.data_gap,
        verdict="insufficient",
    )


def failed_chain(hypothesis: Hypothesis) -> FiveWhyChain:
    return FiveWhyChain(
        hypothesis_code=hypothesis.code, stop_reason="5 Why 분석 중 오류", verdict="insufficient"
    )


def build_five_why_graph(model_factory: ModelFactory):
    tools = [*build_investigation_tools(CONTEXT_KEY), search_regulation]
    tools_by_name = {t.name: t for t in tools}

    async def investigate(state: FiveWhyState, config: RunnableConfig) -> dict:
        hypothesis = state["hypothesis"]
        bound = model_factory(config["configurable"]["model"]).bind_tools(
            [tools_by_name[n] for n in prompts.playbook_tools(hypothesis.category_6m)]
        )
        messages = state.get("messages") or []
        new: list[AnyMessage] = []
        if not messages:
            ctx = as_context(state[CONTEXT_KEY], CONTEXT_KEY)
            new.append(HumanMessage(prompts.five_why_task(ctx, state["screening"], hypothesis)))
        system = SystemMessage(prompts.five_why_system(hypothesis, max_tool_calls(config)))
        response = await bound.ainvoke([system, *messages, *new], config)
        return {
            "messages": [*new, response],
            "tool_calls_used": state.get("tool_calls_used", 0) + len(response.tool_calls),
        }

    def route(state: FiveWhyState, config: RunnableConfig) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            if state.get("tool_calls_used", 0) <= max_tool_calls(config):
                return "tools"
        return "conclude"

    async def conclude(state: FiveWhyState, config: RunnableConfig) -> dict:
        messages = _answered_messages(state["messages"])
        calls = list(tool_call_log(messages).values())
        structured = model_factory(config["configurable"]["model"]).with_structured_output(
            FiveWhyDraft
        )
        draft = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                *messages,
                HumanMessage(prompts.five_why_conclude(calls)),
            ],
            config,
        )
        return {"draft": draft}

    def verify(state: FiveWhyState) -> dict:
        return {
            "chain": verify_chain(
                state["hypothesis"], state["draft"], _answered_messages(state["messages"])
            )
        }

    builder = StateGraph(FiveWhyState)
    builder.add_node("investigate", investigate)
    builder.add_node("tools", ToolNode(tools))
    builder.add_node("conclude", conclude)
    builder.add_node("verify", verify)
    builder.add_edge(START, "investigate")
    builder.add_conditional_edges("investigate", route, ["tools", "conclude"])
    builder.add_edge("tools", "investigate")
    builder.add_edge("conclude", "verify")
    builder.add_edge("verify", END)
    return builder.compile()
