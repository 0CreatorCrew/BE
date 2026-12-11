"""물어보기(Chat) 그래프.

```
START → understand → resolve ─┬→ answer_directly ──────────┐
                              └→ agent ⇄ tools → respond ───┴→ finalize → compact → END
```
- 턴 입력: `question`, `chat_contexts`(서비스가 질문·관심 배치로 만든 제품·공정별 컨텍스트),
  `missing_batch_nos`, `excluded_batches`, `past_cases`(지난 사건의 근본원인·CAPA).
- 세션: lifespan이 붙이는 checkpointer에 `thread_id` 단위로 `messages`·`summary`·`session`이 남는다.
- 출력: `result`(ChatResult). finalize가 쓰고 compact가 비운다 — 서비스는 finalize 직후의
  state에서 읽어 SSE `done`으로 보내고, 압축은 답을 보낸 뒤에 돈다.
- 진행: `emit_step`(→ SSE `status`), 답변: respond 노드 토큰과 `emit_answer`(→ SSE `delta`).
"""

from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from app.agents.chat.nodes import ChatNodes
from app.agents.chat.state import (
    CASE_EXCLUDE_KEY,
    CONTEXT_KEY,
    CONTEXTS_KEY,
    MY_TASKS_KEY,
    PAST_CASES_KEY,
    PAST_ONLY_KEY,
    ChatState,
)
from app.agents.model_routing import ModelFactory
from app.agents.tools import (
    build_case_tools,
    build_cross_scope_tools,
    build_investigation_tools,
    build_my_tasks_tool,
    search_regulation,
    search_sop,
    tool_error_message,
)
from app.core.llm import get_model


def build_chat_tools():
    """조회·계산 6 + 통계 6 (활성 컨텍스트) + 다른 제품 비교 1 (컨텍스트 목록) + 사건 4
    (지난 사건·진행·비슷한 사건·내 처리 대기) + 문서 검색 2 (규정·SOP)."""
    return [
        *build_investigation_tools(CONTEXT_KEY),
        *build_cross_scope_tools(CONTEXTS_KEY),
        *build_case_tools(PAST_CASES_KEY, CASE_EXCLUDE_KEY, PAST_ONLY_KEY),
        build_my_tasks_tool(MY_TASKS_KEY),
        search_regulation,
        search_sop,
    ]


def build_chat_graph(model_factory: ModelFactory = get_model):
    tools = build_chat_tools()
    nodes = ChatNodes(model_factory, tools)

    builder = StateGraph(ChatState)
    builder.add_node("understand", nodes.understand)
    builder.add_node("resolve", nodes.resolve)
    builder.add_node("answer_directly", nodes.answer_directly)
    builder.add_node("agent", nodes.agent)
    # 예상 못한 툴 예외도 [tool_failed] 결과로 바꿔 루프를 이어간다 (도구 실패를 답에 알리기 위해)
    builder.add_node(
        "tools",
        ToolNode(tools, handle_tool_errors=tool_error_message, messages_key="work"),
    )
    builder.add_node("respond", nodes.respond)
    builder.add_node("finalize", nodes.finalize)
    builder.add_node("compact", nodes.compact)

    builder.add_edge(START, "understand")
    builder.add_edge("understand", "resolve")
    builder.add_conditional_edges("resolve", nodes.route, ["answer_directly", "agent"])
    builder.add_conditional_edges("agent", nodes.route_tools, ["tools", "respond"])
    builder.add_edge("tools", "agent")
    builder.add_edge("answer_directly", "finalize")
    builder.add_edge("respond", "finalize")
    builder.add_edge("finalize", "compact")
    builder.add_edge("compact", END)
    return builder.compile(name="chat")


chat_graph = build_chat_graph()
