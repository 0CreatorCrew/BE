"""물어보기(Chat) 그래프 노드.

| 노드 | 방식 |
|---|---|
| understand | LLM 구조화 출력 `ChatPlan` (토큰은 답변으로 내보내지 않음) |
| resolve | 결정적. 이전 맥락과 합쳐 대상 확정·배치 상태 구별·경로 결정 (`resolve_targets`) |
| answer_directly | 결정적 문장 (확인 질문, 배치 없음, 원인 확정 불가) |
| agent ⇄ tools | 공용 툴 ReAct 루프 (토큰은 답변으로 내보내지 않음) |
| respond | 툴 결과로 최종 답변 LLM 1회 — 이 노드의 토큰만 답변 조각(delta)으로 나간다 |
| finalize | 결정적. 툴 기록에서 출처·데이터 상태·비교 표·다음 맥락을 모아 `ChatResult` |
"""

import json
from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from app.agents.chat import prompts
from app.agents.chat.state import CONTEXT_KEY, ChatState
from app.agents.chat.targets import resolve_targets
from app.agents.messages import answered_messages, tool_call_log
from app.agents.progress import emit_answer, emit_step
from app.agents.tools import as_context, parse_tool_error
from app.schemas.chat import ChatContext
from app.schemas.chat_agent import (
    ChatComparison,
    ChatIssue,
    ChatIssueKind,
    ChatPlan,
    ChatResult,
    ChatSource,
    ChatTargets,
)

type ModelFactory = Callable[[str], BaseChatModel]

SKIP_STREAM = "skip_stream"
"""이 태그가 붙은 LLM 호출의 토큰은 답변 조각으로 내보내지 않는다 (AgentService가 거른다)."""

DEFAULT_MAX_TOOL_CALLS = 8
MAX_TOOL_CALLS_KEY = "chat_max_tool_calls"
"""configurable 키. 질문 하나에서 부를 수 있는 툴 호출 수."""

STAGE_UNDERSTAND, STAGE_LOOKUP, STAGE_RESPOND = 1, 2, 3

TOOL_STATUS: dict[str, str] = {
    "get_focus_batch": "배치 정보를 확인하고 있어요",
    "get_batch_values": "배치 값을 조회하고 있어요",
    "get_batch_records": "배치 기록을 확인하고 있어요",
    "find_batches": "같은 로트·설비 배치를 찾고 있어요",
    "compare_batches": "배치를 비교하고 있어요",
    "aggregate_values": "배치 값을 집계하고 있어요",
    "list_variables": "분석할 수 있는 데이터를 확인하고 있어요",
    "compare_to_usual": "평소 값과 비교하고 있어요",
    "detect_outliers": "이상치를 찾고 있어요",
    "correlate_with_outcome": "수율과의 관계를 분석하고 있어요",
    "compare_groups": "그룹을 비교하고 있어요",
    "rank_factors": "영향을 준 인자를 분석하고 있어요",
    "search_regulation": "규정 문서를 찾고 있어요",
}

# 툴 오류 코드 → 데이터 상태. invalid_input(LLM 인자 실수)은 LLM이 고쳐 다시 부르므로 남기지 않는다.
_ERROR_KINDS: dict[str | None, ChatIssueKind] = {
    "batch_not_found": "batch_not_found",
    "batch_out_of_scope": "batch_out_of_scope",
    "unknown_variable": "unknown_metric",
    "search_unavailable": "tool_failed",
    "tool_failed": "tool_failed",
    None: "tool_failed",
}


def max_tool_calls(config: RunnableConfig) -> int:
    return int(config.get("configurable", {}).get(MAX_TOOL_CALLS_KEY, DEFAULT_MAX_TOOL_CALLS))


def tool_error_message(exc: Exception) -> str:
    """ToolNode의 예상 못한 툴 예외 → LLM에 돌려줄 오류. 내부 메시지는 넣지 않는다."""
    return f"[tool_failed] 도구 실행 중 오류가 났습니다 ({type(exc).__name__}). 다시 부르지 마세요."


def _model(factory: ModelFactory, config: RunnableConfig) -> BaseChatModel:
    return factory(config["configurable"]["model"])


# ── 결과 조립 (결정적) ──────────────────────────────────────────────────────────


def _json_body(content: Any) -> dict[str, Any] | None:
    try:
        body = json.loads(content)
    except (TypeError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def _missing_issue(tool: str, entries: list[dict[str, Any]]) -> list[ChatIssue]:
    return [
        ChatIssue(
            kind="missing_value",
            message=f"{', '.join(e['batches'])}번 배치에 {e['label']} 기록이 없습니다.",
            batches=list(e["batches"]),
            variables=[e["variable"]],
            tool=tool,
        )
        for e in entries
        if e.get("batches")
    ]


def collect_tool_outcomes(
    calls: list[dict[str, Any]],
) -> tuple[list[ChatSource], list[ChatIssue], list[ChatComparison]]:
    """툴 호출 기록 → (문헌 출처, 데이터 상태, 비교 표).

    - 출처: 성공한 search_regulation 결과 그대로 (chunk_id 중복 제거). 답이 인용할 수 있는 범위다.
    - 상태: 툴 오류 코드, 결과 없음, 누락값을 구별한다.
    """
    sources: dict[str, ChatSource] = {}
    issues: list[ChatIssue] = []
    comparisons: list[ChatComparison] = []
    for call in calls:
        name = call["name"]
        if call["error"]:
            code, message = parse_tool_error(str(call["content"]))
            if code == "invalid_input":
                continue
            kind = _ERROR_KINDS.get(code, "tool_failed")
            batches = [str(b) for b in call["args"].get("batch_nos") or []]
            issues.append(ChatIssue(kind=kind, message=message, batches=batches, tool=name))
            continue
        body = _json_body(call["content"]) or {}
        if name == "search_regulation":
            if body.get("status") == "no_results":
                issues.append(
                    ChatIssue(
                        kind="no_documents",
                        message="검색어와 맞는 규정 조항을 찾지 못했습니다.",
                        tool=name,
                    )
                )
            for hit in body.get("results", []):
                sources.setdefault(hit["chunk_id"], ChatSource.model_validate(hit))
        elif name == "compare_batches":
            comparisons.extend(ChatComparison.model_validate(row) for row in body.get("rows", []))
            issues.extend(_missing_issue(name, body.get("missing", [])))
        elif name == "get_batch_values":
            issues.extend(_missing_issue(name, body.get("missing", [])))
        elif name == "aggregate_values":
            issues.extend(
                _missing_issue(
                    name,
                    [
                        {**row, "batches": row["missing_batches"]}
                        for row in body.get("rows", [])
                        if row.get("value") is None
                    ],
                )
            )
    return list(sources.values()), issues, comparisons


def _dedupe(issues: list[ChatIssue]) -> list[ChatIssue]:
    seen: set[tuple] = set()
    result = []
    for issue in issues:
        key = (issue.kind, issue.message)
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result


def next_context(targets: ChatTargets, comparisons: list[ChatComparison]) -> ChatContext:
    """다음 질문에 이어 줄 맥락. 비교했다면 실제로 쓴 지표를 남긴다."""
    metrics = targets.metrics or list(dict.fromkeys(c.variable for c in comparisons))
    return ChatContext(
        batch_nos=targets.batch_nos,
        base_batch_no=targets.base_batch_no,
        process_name=targets.process_name,
        metrics=metrics,
        intent=targets.intent,
    )


# ── 노드 ──────────────────────────────────────────────────────────────────────


class ChatNodes:
    def __init__(self, model_factory: ModelFactory, tools: list[BaseTool]) -> None:
        self._factory = model_factory
        self._tools = tools

    async def understand(self, state: ChatState, config: RunnableConfig) -> dict:
        step = emit_step(STAGE_UNDERSTAND, "질문을 이해하고 있어요")
        ctx = as_context(state[CONTEXT_KEY], CONTEXT_KEY)
        structured = (
            _model(self._factory, config)
            .with_structured_output(ChatPlan)
            .with_config(tags=[SKIP_STREAM])
        )
        plan = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                HumanMessage(
                    prompts.understand_prompt(
                        state["question"], state.get("history") or [], state.get("prior"), ctx
                    )
                ),
            ],
            config,
        )
        return {"plan": plan, "steps": [step]}

    @staticmethod
    def resolve(state: ChatState) -> dict:
        ctx = as_context(state[CONTEXT_KEY], CONTEXT_KEY)
        resolution = resolve_targets(state["plan"], state.get("prior"), ctx)
        return {
            "targets": resolution.targets,
            "issues": resolution.issues,
            "route": resolution.route,
            "needs_clarification": resolution.needs_clarification,
            "direct_answer": resolution.direct_answer or "",
        }

    @staticmethod
    def route(state: ChatState) -> str:
        return "answer_directly" if state["route"] == "direct" else "agent"

    @staticmethod
    def answer_directly(state: ChatState) -> dict:
        answer = state["direct_answer"]
        emit_answer(answer)
        return {"answer": answer}

    async def agent(self, state: ChatState, config: RunnableConfig) -> dict:
        ctx = as_context(state[CONTEXT_KEY], CONTEXT_KEY)
        bound = (
            _model(self._factory, config).bind_tools(self._tools).with_config(tags=[SKIP_STREAM])
        )
        messages = state.get("messages") or []
        new = []
        if not messages:
            new.append(HumanMessage(prompts.agent_task(state["question"], state["targets"], ctx)))
        system = SystemMessage(prompts.agent_system(max_tool_calls(config)))
        response = await bound.ainvoke([system, *messages, *new], config)
        steps = [
            emit_step(
                STAGE_LOOKUP,
                TOOL_STATUS.get(call["name"], "데이터를 확인하고 있어요"),
                tool=call["name"],
            )
            for call in response.tool_calls
        ]
        return {
            "messages": [*new, response],
            "tool_calls_used": state.get("tool_calls_used", 0) + len(response.tool_calls),
            "steps": steps,
        }

    @staticmethod
    def route_tools(state: ChatState, config: RunnableConfig) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            if state.get("tool_calls_used", 0) <= max_tool_calls(config):
                return "tools"
        return "respond"

    async def respond(self, state: ChatState, config: RunnableConfig) -> dict:
        step = emit_step(STAGE_RESPOND, "답변을 정리하고 있어요")
        calls = list(tool_call_log(answered_messages(state.get("messages") or [])).values())
        _, tool_issues, _ = collect_tool_outcomes(calls)
        prompt = prompts.respond_prompt(
            state["question"],
            state["targets"],
            calls,
            _dedupe([*state.get("issues", []), *tool_issues]),
        )
        response = await _model(self._factory, config).ainvoke([HumanMessage(prompt)], config)
        return {"answer": str(response.content), "steps": [step]}

    @staticmethod
    def finalize(state: ChatState) -> dict:
        calls = list(tool_call_log(answered_messages(state.get("messages") or [])).values())
        sources, tool_issues, comparisons = collect_tool_outcomes(calls)
        targets = state["targets"]
        result = ChatResult(
            answer=state["answer"],
            intent=targets.intent,
            needs_clarification=state.get("needs_clarification", False),
            context=next_context(targets, comparisons),
            sources=sources,
            issues=_dedupe([*state.get("issues", []), *tool_issues]),
            comparisons=comparisons,
            tools_used=list(dict.fromkeys(c["name"] for c in calls)),
        )
        return {"result": result}
