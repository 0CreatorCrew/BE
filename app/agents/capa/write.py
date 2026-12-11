"""안 하나를 쓰는 서브그래프. 흐름 그래프(`graph.py`)의 `write` 노드가 단계마다 부른다.

```
START → research ⇄ tools → write → check → END
                             ↑        │ 검증 거부 (MAX_ATTEMPTS까지)
                             └────────┘
```
- research: 단계별 툴만 묶은 모델이 근거를 모은다 (SOP·KGMP 검색, 배치 기록). 툴 호출 한도를 넘거나
  툴을 안 부르면 write.
- write: 지금까지의 대화(툴 결과 포함)로 `ActionDraft`/`PlanDraft`/`EvalDraft`를 구조화 출력.
  인용 가능한 chunk_id 목록과 직전 거부 내용을 함께 준다.
- check: 결정적 검증 (`verify_action`/`verify_plan`/`verify_evaluation`). 거부되면 `feedback`을
  달아 write로 되돌린다.
  재시도 횟수를 넘으면 실패로 끝낸다 — 틀린 인용이나 수치를 그대로 저장하지 않는다.
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from app.agents.capa import prompts
from app.agents.capa.state import CONTEXT_KEY, WriteState
from app.agents.capa.verify import (
    DraftRejected,
    collect_sources,
    tool_data_texts,
    verify_action,
    verify_evaluation,
    verify_plan,
)
from app.agents.messages import answered_messages
from app.agents.model_routing import ModelFactory, task_config, task_model
from app.agents.tools import (
    build_investigation_tools,
    search_regulation,
    search_sop,
    tool_error_message,
)
from app.core.llm_models import ModelTask
from app.schemas.capa_agent import (
    DRAFT,
    EVAL,
    PLAN,
    ActionDraft,
    CapaItemResult,
    EvalDraft,
    PlanDraft,
)

DRAFT_SCHEMAS = {DRAFT: ActionDraft, PLAN: PlanDraft, EVAL: EvalDraft}
VERIFIERS = {
    DRAFT: (verify_action, "action"),
    PLAN: (verify_plan, "plan"),
    EVAL: (verify_evaluation, "evaluation"),
}
"""단계 → (검증 함수, `CapaItemResult` 칸)."""

logger = logging.getLogger(__name__)


DEFAULT_MAX_TOOL_CALLS = 6
MAX_TOOL_CALLS_KEY = "capa_max_tool_calls"
"""configurable 키. 안 하나를 쓰는 동안 부를 수 있는 툴 호출 수."""
MAX_ATTEMPTS = 3
"""write → check를 돌리는 최대 횟수 (처음 한 번 + 재시도)."""
REJECTED_REASON = "근거 인용 검증을 통과하지 못함"


def max_tool_calls(config: RunnableConfig) -> int:
    return int(config.get("configurable", {}).get(MAX_TOOL_CALLS_KEY, DEFAULT_MAX_TOOL_CALLS))


def build_write_graph(model_factory: ModelFactory):
    tools = [*build_investigation_tools(CONTEXT_KEY), search_regulation, search_sop]
    tools_by_name = {t.name: t for t in tools}

    async def research(state: WriteState, config: RunnableConfig) -> dict:
        task = state["task"]
        messages = state.get("messages") or []
        new: list[AnyMessage] = []
        if not messages:
            new.append(HumanMessage(prompts.task_message(state["cause"], task, state["notes"])))
        model_task = ModelTask.CAPA_WRITE_RESEARCH
        bound = task_model(model_factory, config, model_task).bind_tools(
            [tools_by_name[n] for n in prompts.research_tools(task.stage)]
        )
        system = SystemMessage(prompts.research_system(task, max_tool_calls(config)))
        response = await bound.ainvoke([system, *messages, *new], task_config(config, model_task))
        return {
            "messages": [*new, response],
            "tool_calls_used": state.get("tool_calls_used", 0) + len(response.tool_calls),
        }

    def route_research(state: WriteState, config: RunnableConfig) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            if state.get("tool_calls_used", 0) <= max_tool_calls(config):
                return "tools"
        return "write"

    async def write(state: WriteState, config: RunnableConfig) -> dict[str, Any]:
        task = state["task"]
        messages = answered_messages(state["messages"])
        sources = collect_sources(messages)
        schema = DRAFT_SCHEMAS[task.stage]
        model_task = ModelTask.CAPA_WRITE_DRAFT
        structured = task_model(model_factory, config, model_task).with_structured_output(schema)
        draft = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                *messages,
                HumanMessage(prompts.conclude_message(sources, state.get("feedback"))),
            ],
            task_config(config, model_task),
        )
        return {"draft": draft, "attempts": state.get("attempts", 0) + 1}

    def check(state: WriteState) -> dict[str, Any]:
        task, cause, draft = state["task"], state["cause"], state["draft"]
        messages = answered_messages(state["messages"])
        sources = collect_sources(messages)
        # 유효성 평가 비교 문장도 입력이다 (그 안의 수치는 근거 있는 값)
        context = [*state["notes"], *tool_data_texts(messages), *prompts.evaluation_lines(task)]
        verify, field = VERIFIERS[task.stage]
        try:
            item = CapaItemResult(
                cause_no=task.cause_no,
                action_type=task.action_type,
                stage=task.stage,
                **{field: verify(draft, task, cause, sources, context)},
            )
        except DraftRejected as rejected:
            logger.info(
                "capa draft rejected",
                extra={
                    "cause_no": task.cause_no,
                    "action_type": task.action_type,
                    "stage": task.stage,
                    "field": rejected.feedback["필드"],
                    "attempt": state.get("attempts", 0),
                },
            )
            if state.get("attempts", 0) >= MAX_ATTEMPTS:
                return {"item": None, "error": REJECTED_REASON, "feedback": None}
            return {"item": None, "feedback": rejected.feedback}
        return {"item": item, "error": None, "feedback": None}

    def route_check(state: WriteState) -> str:
        return END if state.get("item") is not None or state.get("error") else "write"

    builder = StateGraph(WriteState)
    builder.add_node("research", research)
    builder.add_node("tools", ToolNode(tools, handle_tool_errors=tool_error_message))
    builder.add_node("write", write)
    builder.add_node("check", check)
    builder.add_edge(START, "research")
    builder.add_conditional_edges("research", route_research, ["tools", "write"])
    builder.add_edge("tools", "research")
    builder.add_edge("write", "check")
    builder.add_conditional_edges("check", route_check, ["write", END])
    # 부모(흐름 그래프)의 checkpointer를 물려받지 않는다: 툴 결과·배치 컨텍스트가 checkpoint에
    # 남지 않고, 실패한 작성은 처음부터 다시 쓴다.
    return builder.compile(checkpointer=False)
