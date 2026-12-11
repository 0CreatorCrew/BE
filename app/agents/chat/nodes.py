"""물어보기(Chat) 그래프 노드.

| 노드 | 방식 |
|---|---|
| understand | LLM 구조화 출력 `ChatPlan` (토큰은 답변으로 내보내지 않음) |
| resolve | 결정적. 세션과 합쳐 대상·배치 상태·활성 컨텍스트·경로 결정 (`resolve_targets`) |
| answer_directly | 결정적 문장 (확인 질문, 배치 없음, 원인 확정 불가) |
| agent ⇄ tools | 공용 툴 ReAct 루프 (토큰은 답변으로 내보내지 않음) |
| respond | 툴 결과로 최종 답변 LLM 1회 — 이 노드의 토큰만 답변 조각(delta)으로 나간다 |
| finalize | 결정적. 툴 기록에서 출처·데이터 상태·비교 표 → `ChatResult`, 세션 갱신, 대화 기록 |
| compact | 대화가 길면 오래된 턴을 요약으로 접는다 (LLM 1회, 토큰 내보내지 않음). 출력 비움 |

대화 기록(`messages`)과 툴 루프(`work`)는 분리한다. 세션에는 질문·최종 답만 남고,
툴 결과·컨텍스트 같은 턴 임시 값은 finalize가, 턴 출력(`result`)은 compact가 비운다.
서비스는 `result`가 나오면(finalize 직후) 답을 보내고, compact는 그 뒤에 돈다.
"""

import json
import logging
from typing import Any

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from app.agents.chat import prompts
from app.agents.chat.state import (
    CASE_EXCLUDE_KEY,
    CONTEXT_KEY,
    CONTEXTS_KEY,
    MY_TASKS_KEY,
    PAST_CASES_KEY,
    PAST_ONLY_KEY,
    ChatState,
    session_of,
)
from app.agents.chat.targets import (
    apply_history_hint,
    apply_similar_hint,
    resolve_targets,
    update_session,
)
from app.agents.messages import answered_messages, tool_call_log
from app.agents.model_routing import ModelFactory, task_config, task_model
from app.agents.progress import SKIP_STREAM_TAG, emit_answer, emit_step
from app.agents.tools import as_context, parse_tool_error
from app.core.llm_models import ModelTask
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

logger = logging.getLogger(__name__)


DEFAULT_MAX_TOOL_CALLS = 8
MAX_TOOL_CALLS_KEY = "chat_max_tool_calls"
"""configurable 키. 질문 하나에서 부를 수 있는 툴 호출 수."""

DEFAULT_MEMORY_MAX_TOKENS = 3000
MEMORY_MAX_TOKENS_KEY = "chat_memory_max_tokens"
"""configurable 키. 대화(`messages`)가 이 토큰 수(근사)를 넘으면 압축한다."""
DEFAULT_MEMORY_KEEP_TURNS = 3
MEMORY_KEEP_TURNS_KEY = "chat_memory_keep_turns"
"""configurable 키. 압축할 때 요약하지 않고 그대로 남길 최근 턴 수 (턴 = 질문 + 답)."""
CHARS_PER_TOKEN = 2.0
"""토큰 근사. 한국어는 글자당 토큰이 영어보다 많아 기본값(4)보다 작게 잡는다."""

STAGE_UNDERSTAND, STAGE_LOOKUP, STAGE_RESPOND = 1, 2, 3

BATCHLESS_TOOLS = {
    "search_regulation",
    "search_sop",
    "get_past_cases",
    "get_incident_status",
    "find_similar_cases",
    "get_my_tasks",
}
"""배치 데이터 없이 쓸 수 있는 툴."""
PAST_ONLY_TOOLS = {"get_past_cases", "search_regulation", "search_sop"}
"""배치를 쓰지 않은 지난 사건 질문('저번에…')의 툴. 진행 중인 사건을 돌려주는 사건 툴은 뺀다."""

NO_DOCUMENT_MESSAGES: dict[str, str] = {
    "search_regulation": "검색어와 맞는 규정 조항을 찾지 못했습니다.",
    "search_sop": "검색어와 맞는 SOP 절을 찾지 못했습니다.",
}
"""출처가 되는 문서 검색 툴 → 결과 없음(`no_documents`) 문구."""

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
    "search_sop": "SOP를 찾고 있어요",
    "get_past_cases": "지난 사건의 원인과 CAPA를 찾고 있어요",
    "find_similar_cases": "원인이 비슷한 사건을 찾고 있어요",
    "get_incident_status": "사건 진행 상황을 확인하고 있어요",
    "get_my_tasks": "처리할 보고서를 확인하고 있어요",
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
    return _configurable_int(config, MAX_TOOL_CALLS_KEY, DEFAULT_MAX_TOOL_CALLS)


def _configurable_int(config: RunnableConfig, key: str, default: int) -> int:
    return int(config.get("configurable", {}).get(key, default))


def conversation_tokens(messages: list[AnyMessage]) -> int:
    return count_tokens_approximately(messages, chars_per_token=CHARS_PER_TOKEN)


def messages_to_fold(messages: list[AnyMessage], *, max_tokens: int, keep_turns: int) -> list:
    """압축할 오래된 메시지. 한도 이하이거나 남길 턴 말고는 없으면 []."""
    if conversation_tokens(messages) <= max_tokens:
        return []
    return messages[: max(len(messages) - keep_turns * 2, 0)]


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


SIMILAR_REASONS: dict[str, str] = {
    "no_base_case": "{batch} 사건 기록이 없어 원인이 비슷한 사건을 찾을 수 없습니다.",
    "no_base_cause": "{batch} 사건의 원인이 아직 나오지 않아 비슷한 사건을 찾을 수 없습니다.",
    "unknown_variable": "질문의 원인 지표를 찾지 못해 비슷한 사건을 찾을 수 없습니다.",
    "no_match": "원인이 비슷한 사건 기록이 없습니다.",
}
"""`find_similar_cases`의 `reason` → 결과 없음(`no_cases`) 문구."""


def _no_similar_issue(body: dict[str, Any]) -> ChatIssue:
    batch = body.get("base_batch_no")
    message = SIMILAR_REASONS[body["reason"]].format(batch=f"{batch}번 배치의" if batch else "기준")
    return ChatIssue(
        kind="no_cases",
        message=message,
        batches=[batch] if batch else [],
        tool="find_similar_cases",
    )


def _no_cases_issue(tool: str, body: dict[str, Any]) -> ChatIssue:
    missing = [str(b) for b in body.get("not_found") or []]
    if missing:
        message = f"{', '.join(missing)}번 배치의 사건 기록이 없습니다."
    elif body.get("selection") == "batches":
        message = "그 배치의 사건 기록이 없습니다."
    else:
        message = "종결된 지난 사건 기록이 없습니다."
    return ChatIssue(kind="no_cases", message=message, batches=missing, tool=tool)


def collect_tool_outcomes(
    calls: list[dict[str, Any]],
) -> tuple[list[ChatSource], list[ChatIssue], list[ChatComparison]]:
    """툴 호출 기록 → (문헌 출처, 데이터 상태, 비교 표).

    - 출처: 성공한 문서 검색(search_regulation·search_sop) 결과 그대로 (chunk_id 중복 제거).
      답이 인용할 수 있는 범위다.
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
        if name in NO_DOCUMENT_MESSAGES:
            if body.get("status") == "no_results":
                issues.append(
                    ChatIssue(
                        kind="no_documents",
                        message=NO_DOCUMENT_MESSAGES[name],
                        tool=name,
                    )
                )
            for hit in body.get("results", []):
                sources.setdefault(hit["chunk_id"], ChatSource.model_validate(hit))
        elif name in ("compare_batches", "compare_across_products"):
            comparisons.extend(ChatComparison.model_validate(row) for row in body.get("rows", []))
            issues.extend(_missing_issue(name, body.get("missing", [])))
        elif name in ("get_past_cases", "get_incident_status"):
            if body.get("status") == "no_results":
                issues.append(_no_cases_issue(name, body))
        elif name == "find_similar_cases":
            if body.get("status") == "no_results":
                issues.append(_no_similar_issue(body))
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
    PAST_CASES_KEY: [],
    CASE_EXCLUDE_KEY: [],
    PAST_ONLY_KEY: False,
    MY_TASKS_KEY: {},
    "plan": None,
    "targets": None,
    "issues": [],
    "direct_answer": "",
    "tool_calls_used": 0,
}
"""finalize가 비우는 턴 임시 값. 세션(checkpointer)에 큰 컨텍스트·툴 결과가 남지 않게."""


def turn_input(
    question: str,
    data: BatchContextSet,
    past_cases: list[dict[str, Any]] | None = None,
    *,
    asker_role: str | None = None,
    my_tasks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """한 턴의 그래프 입력. 임시 값을 먼저 비운다.

    `asker_role`: 질문자 역할(프롬프트의 답 관점), `my_tasks`: 질문자의 처리 대기(`get_my_tasks`).

    실패한 턴은 finalize를 거치지 않아 실패 지점의 state(툴 루프 `work` 등)가 checkpoint에
    남는다. 다음 턴이 그 위에서 시작해도 이전 턴의 툴 결과를 보지 않게 한다.
    """
    return {
        **TURN_RESET,
        "question": question,
        CONTEXTS_KEY: data.contexts,
        "missing_batch_nos": data.missing_batch_nos,
        "excluded_batches": data.excluded_batches,
        PAST_CASES_KEY: past_cases or [],
        "asker_role": asker_role,
        MY_TASKS_KEY: my_tasks or {"role": asker_role, "tasks": []},
        "result": None,
    }


# ── 노드 ──────────────────────────────────────────────────────────────────────


class ChatNodes:
    def __init__(self, model_factory: ModelFactory, tools: list[BaseTool]) -> None:
        self._factory = model_factory
        self._tools = tools

    async def understand(self, state: ChatState, config: RunnableConfig) -> dict:
        emit_step(STAGE_UNDERSTAND, "질문을 이해하고 있어요")
        model_task = ModelTask.CHAT_UNDERSTAND
        structured = task_model(self._factory, config, model_task).with_structured_output(ChatPlan)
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
            task_config(config, model_task, SKIP_STREAM_TAG),
        )
        question = state["question"]
        return {"plan": apply_history_hint(apply_similar_hint(plan, question), question)}

    @staticmethod
    def resolve(state: ChatState) -> dict:
        resolution = resolve_targets(state["plan"], session_of(state), batch_data(state))
        return {
            CONTEXT_KEY: resolution.active,
            "targets": resolution.targets,
            "issues": resolution.issues,
            CASE_EXCLUDE_KEY: resolution.case_exclude,
            PAST_ONLY_KEY: resolution.past_only,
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
        """지난 사건 질문이면 지난 사건·문서 검색만, 배치 데이터가 없으면 문서 검색(규정·SOP)·
        사건 툴만, 한 제품이면 다른 제품 비교 툴은 뺀다."""
        if state.get(PAST_ONLY_KEY):
            return [t for t in self._tools if t.name in PAST_ONLY_TOOLS]
        if state.get(CONTEXT_KEY) is None:
            return [t for t in self._tools if t.name in BATCHLESS_TOOLS]
        if len(state.get(CONTEXTS_KEY) or []) < 2:
            return [t for t in self._tools if t.name != "compare_across_products"]
        return self._tools

    async def agent(self, state: ChatState, config: RunnableConfig) -> dict:
        active = state.get(CONTEXT_KEY)
        model_task = ModelTask.CHAT_AGENT
        bound = task_model(self._factory, config, model_task).bind_tools(self._tools_for(state))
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
        system = SystemMessage(
            prompts.agent_system(max_tool_calls(config), state.get("asker_role"))
        )
        response = await bound.ainvoke(
            [system, *work, *new], task_config(config, model_task, SKIP_STREAM_TAG)
        )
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
            state.get("asker_role"),
        )
        model_task = ModelTask.CHAT_RESPOND
        response = await task_model(self._factory, config, model_task).ainvoke(
            [HumanMessage(prompt)], task_config(config, model_task)
        )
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

    async def compact(self, state: ChatState, config: RunnableConfig) -> dict:
        """대화가 길면 최근 턴만 남기고 이전 대화를 기존 요약과 합쳐 다시 요약한다.

        관심 배치·focus는 `session`(구조화 필드)에 있어 압축과 무관하게 남는다.
        요약이 실패하면 압축 없이 끝낸다 — 답은 이미 나갔고, 다음 턴에 다시 시도한다.
        """
        done: dict[str, Any] = {"result": None}  # 턴 출력은 세션에 남기지 않는다
        messages = state.get("messages") or []
        old = messages_to_fold(
            messages,
            max_tokens=_configurable_int(config, MEMORY_MAX_TOKENS_KEY, DEFAULT_MEMORY_MAX_TOKENS),
            keep_turns=_configurable_int(config, MEMORY_KEEP_TURNS_KEY, DEFAULT_MEMORY_KEEP_TURNS),
        )
        if not old:
            return done
        try:
            model_task = ModelTask.CHAT_COMPACT
            response = await task_model(self._factory, config, model_task).ainvoke(
                [
                    SystemMessage(prompts.SUMMARY_SYSTEM),
                    HumanMessage(prompts.summary_prompt(state.get("summary") or "", old)),
                ],
                task_config(config, model_task, SKIP_STREAM_TAG),
            )
            summary = str(response.content).strip()
            if not summary:
                raise ValueError("empty summary")
        except Exception as exc:
            logger.warning(
                "chat memory compaction failed", extra={"error_type": type(exc).__name__}
            )
            return done
        logger.info(
            "chat memory compacted",
            extra={
                "folded_messages": len(old),
                "kept_messages": len(messages) - len(old),
                "summary_chars": len(summary),
            },
        )
        return {
            **done,
            "summary": summary[: prompts.SUMMARY_MAX_CHARS],
            "messages": [RemoveMessage(id=m.id) for m in old],
        }
