"""물어보기(Chat) 그래프 노드.

| 노드 | 방식 |
|---|---|
| understand | LLM 구조화 출력 `ChatPlan` (토큰은 답변으로 내보내지 않음) |
| resolve | 결정적. 세션과 합쳐 대상·배치 상태·활성 컨텍스트·경로 결정 (`resolve_targets`) |
| answer_directly | 결정적 문장 (확인 질문, 배치 없음, 원인 확정 불가) |
| agent ⇄ tools | 공용 툴 ReAct 루프 (토큰은 답변으로 내보내지 않음) |
| respond | 툴 결과로 최종 답변 LLM 1회 — 이 노드의 토큰만 답변 조각(delta)으로 나간다 |
| finalize | 결정적. 툴 기록에서 출처·데이터 상태·비교 표 → `ChatResult`, 세션 갱신, 대화 기록 |

대화 기록(`messages`)과 툴 루프(`work`)는 분리한다. 세션에는 질문·최종 답만 남고,
툴 결과·컨텍스트 같은 턴 임시 값은 finalize가 비운다.
"""

import json
from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from app.agents.chat import prompts
from app.agents.chat.state import CONTEXT_KEY, CONTEXTS_KEY, ChatState, session_of
from app.agents.chat.targets import resolve_targets, update_session
from app.agents.messages import answered_messages, tool_call_log
from app.agents.progress import SKIP_STREAM_TAG, emit_answer, emit_step
from app.agents.tools import as_context, parse_tool_error, search_regulation
from app.schemas.chat import (
    ChatComparison,
    ChatIssue,
    ChatIssueKind,
    ChatResult,
    ChatSessionView,
    ChatSource,
)
from app.schemas.chat_agent import ChatPlan
from app.schemas.investigation import BatchContextSet

type ModelFactory = Callable[[str], BaseChatModel]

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
    "compare_across_products": "다른 제품 배치와 비교하고 있어요",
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
        elif name in ("compare_batches", "compare_across_products"):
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


def batch_data(state: ChatState) -> BatchContextSet:
    """이번 턴 입력의 배치 데이터 (여러 제품·공정 컨텍스트)."""
    return BatchContextSet(
        contexts=[as_context(c, CONTEXTS_KEY) for c in state.get(CONTEXTS_KEY) or []],
        missing_batch_nos=state.get("missing_batch_nos") or [],
        excluded_batches=state.get("excluded_batches") or {},
    )


def _conversation(state: ChatState) -> dict[str, Any]:
    return prompts.conversation(state.get("summary") or "", state.get("messages") or [])


def _calls(state: ChatState) -> list[dict[str, Any]]:
    return list(tool_call_log(answered_messages(state.get("work") or [])).values())


TURN_RESET: dict[str, Any] = {
    "work": [RemoveMessage(id=REMOVE_ALL_MESSAGES)],
    CONTEXTS_KEY: [],
    CONTEXT_KEY: None,
    "missing_batch_nos": [],
    "excluded_batches": {},
    "plan": None,
    "targets": None,
    "issues": [],
    "direct_answer": "",
    "tool_calls_used": 0,
}
"""finalize가 비우는 턴 임시 값. 세션(checkpointer)에 큰 컨텍스트·툴 결과가 남지 않게."""


# ── 노드 ──────────────────────────────────────────────────────────────────────


class ChatNodes:
    def __init__(self, model_factory: ModelFactory, tools: list[BaseTool]) -> None:
        self._factory = model_factory
        self._tools = tools

    async def understand(self, state: ChatState, config: RunnableConfig) -> dict:
        emit_step(STAGE_UNDERSTAND, "질문을 이해하고 있어요")
        structured = (
            _model(self._factory, config)
            .with_structured_output(ChatPlan)
            .with_config(tags=[SKIP_STREAM_TAG])
        )
        plan = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                HumanMessage(
                    prompts.understand_prompt(
                        state["question"],
                        summary=state.get("summary") or "",
                        messages=state.get("messages") or [],
                        session=session_of(state),
                        data=batch_data(state),
                    )
                ),
            ],
            config,
        )
        return {"plan": plan}

    @staticmethod
    def resolve(state: ChatState) -> dict:
        resolution = resolve_targets(state["plan"], session_of(state), batch_data(state))
        return {
            CONTEXT_KEY: resolution.active,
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

    def _tools_for(self, state: ChatState) -> list[BaseTool]:
        """배치 데이터가 없으면 규정 검색만, 한 제품이면 다른 제품 비교 툴은 뺀다."""
        if state.get(CONTEXT_KEY) is None:
            return [search_regulation]
        if len(state.get(CONTEXTS_KEY) or []) < 2:
            return [t for t in self._tools if t.name != "compare_across_products"]
        return self._tools

    async def agent(self, state: ChatState, config: RunnableConfig) -> dict:
        active = state.get(CONTEXT_KEY)
        bound = (
            _model(self._factory, config)
            .bind_tools(self._tools_for(state))
            .with_config(tags=[SKIP_STREAM_TAG])
        )
        work = state.get("work") or []
        new = []
        if not work:
            task = prompts.agent_task(
                state["question"],
                state["targets"],
                as_context(active, CONTEXT_KEY) if active is not None else None,
                batch_data(state),
                _conversation(state),
            )
            new.append(HumanMessage(task))
        system = SystemMessage(prompts.agent_system(max_tool_calls(config)))
        response = await bound.ainvoke([system, *work, *new], config)
        for call in response.tool_calls:
            emit_step(
                STAGE_LOOKUP,
                TOOL_STATUS.get(call["name"], "데이터를 확인하고 있어요"),
                tool=call["name"],
            )
        return {
            "work": [*new, response],
            "tool_calls_used": state.get("tool_calls_used", 0) + len(response.tool_calls),
        }

    @staticmethod
    def route_tools(state: ChatState, config: RunnableConfig) -> str:
        last = state["work"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            if state.get("tool_calls_used", 0) <= max_tool_calls(config):
                return "tools"
        return "respond"

    async def respond(self, state: ChatState, config: RunnableConfig) -> dict:
        emit_step(STAGE_RESPOND, "답변을 정리하고 있어요")
        calls = _calls(state)
        _, tool_issues, _ = collect_tool_outcomes(calls)
        prompt = prompts.respond_prompt(
            state["question"],
            state["targets"],
            calls,
            _dedupe([*(state.get("issues") or []), *tool_issues]),
            _conversation(state),
        )
        response = await _model(self._factory, config).ainvoke([HumanMessage(prompt)], config)
        return {"answer": str(response.content)}

    @staticmethod
    def finalize(state: ChatState) -> dict:
        calls = _calls(state)
        sources, tool_issues, comparisons = collect_tool_outcomes(calls)
        targets = state["targets"]
        clarify = state.get("needs_clarification", False)
        session = update_session(
            session_of(state),
            targets=targets,
            needs_clarification=clarify,
            data=batch_data(state),
            sources=sources,
            comparisons=comparisons,
        )
        result = ChatResult(
            answer=state["answer"],
            intent=targets.intent,
            needs_clarification=clarify,
            session=ChatSessionView(
                focus=session.focus,
                interest_batches=session.interest,
                summarized=bool(state.get("summary")),
            ),
            sources=sources,
            issues=_dedupe([*(state.get("issues") or []), *tool_issues]),
            comparisons=comparisons,
            tools_used=list(dict.fromkeys(c["name"] for c in calls)),
        )
        return {
            **TURN_RESET,
            "result": result,
            "session": session.model_dump(mode="json"),
            "messages": [HumanMessage(state["question"]), AIMessage(state["answer"])],
        }
