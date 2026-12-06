"""안 하나를 쓰는 서브그래프. 원인 × 조치 유형 × 단계마다 따로 돈다 (부모 그래프가 Send로 팬아웃).

```
START → research ⇄ tools → write → check → END
                             ↑        │ 검증 거부 (MAX_ATTEMPTS까지)
                             └────────┘
```
- research: 단계별 툴만 묶은 모델이 근거를 모은다 (KGMP 검색, 배치 기록). 툴 호출 한도를 넘거나
  툴을 안 부르면 write.
- write: 지금까지의 대화(툴 결과 포함)로 `ActionDraft`/`PlanDraft`를 구조화 출력.
  인용 가능한 chunk_id 목록과 직전 거부 내용을 함께 준다.
- check: 결정적 검증 (`verify_action`/`verify_plan`). 거부되면 `feedback`을 달아 write로 되돌린다.
  재시도 횟수를 넘으면 실패로 끝낸다 — 틀린 인용이나 수치를 그대로 저장하지 않는다.
"""

import logging
from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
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
    verify_plan,
)
from app.agents.messages import answered_messages
from app.agents.tools import build_investigation_tools, search_regulation
from app.schemas.capa_agent import ActionDraft, CapaItemResult, PlanDraft

logger = logging.getLogger(__name__)

type ModelFactory = Callable[[str], BaseChatModel]

DEFAULT_MAX_TOOL_CALLS = 6
MAX_TOOL_CALLS_KEY = "capa_max_tool_calls"
"""configurable 키. 안 하나를 쓰는 동안 부를 수 있는 툴 호출 수."""
MAX_ATTEMPTS = 3
"""write → check를 돌리는 최대 횟수 (처음 한 번 + 재시도)."""
REJECTED_REASON = "근거 인용 검증을 통과하지 못함"


def max_tool_calls(config: RunnableConfig) -> int:
    return int(config.get("configurable", {}).get(MAX_TOOL_CALLS_KEY, DEFAULT_MAX_TOOL_CALLS))


def build_write_graph(model_factory: ModelFactory):
    tools = [*build_investigation_tools(CONTEXT_KEY), search_regulation]
    tools_by_name = {t.name: t for t in tools}

    async def research(state: WriteState, config: RunnableConfig) -> dict:
        task = state["task"]
        messages = state.get("messages") or []
        new: list[AnyMessage] = []
        if not messages:
            new.append(HumanMessage(prompts.task_message(state["cause"], task, state["notes"])))
        bound = model_factory(config["configurable"]["model"]).bind_tools(
            [tools_by_name[n] for n in prompts.research_tools(task.stage)]
        )
        system = SystemMessage(prompts.research_system(task, max_tool_calls(config)))
        response = await bound.ainvoke([system, *messages, *new], config)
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
        schema = ActionDraft if task.stage == "초안" else PlanDraft
        structured = model_factory(config["configurable"]["model"]).with_structured_output(schema)
        draft = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                *messages,
                HumanMessage(prompts.conclude_message(sources, state.get("feedback"))),
            ],
            config,
        )
        return {"draft": draft, "attempts": state.get("attempts", 0) + 1}

    def check(state: WriteState) -> dict[str, Any]:
        task, cause, draft = state["task"], state["cause"], state["draft"]
        messages = answered_messages(state["messages"])
        sources = collect_sources(messages)
        context = [*state["notes"], *tool_data_texts(messages)]
        try:
            if task.stage == "초안":
                item = CapaItemResult(
                    cause_no=task.cause_no,
                    action_type=task.action_type,
                    stage=task.stage,
                    action=verify_action(draft, task, cause, sources, context),
                )
            else:
                item = CapaItemResult(
                    cause_no=task.cause_no,
                    action_type=task.action_type,
                    stage=task.stage,
                    plan=verify_plan(draft, task, cause, sources, context),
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
    builder.add_node("tools", ToolNode(tools))
    builder.add_node("write", write)
    builder.add_node("check", check)
    builder.add_edge(START, "research")
    builder.add_conditional_edges("research", route_research, ["tools", "write"])
    builder.add_edge("tools", "research")
    builder.add_edge("write", "check")
    builder.add_conditional_edges("check", route_check, ["write", END])
    return builder.compile()
