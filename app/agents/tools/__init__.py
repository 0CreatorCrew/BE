"""RCA·CAPA 에이전트 공용 툴.

- 통계 툴: `build_stats_tools(context_key)` — 계산은 `analysis` 모듈.
- 조회·계산 툴: `build_context_tools(context_key)` — 배치 값·기록 찾기, 배치 차이·집계.
  계산은 `lookup` 모듈.
- 둘 다: `build_investigation_tools(context_key)`.
- 여러 제품·공정: `build_cross_scope_tools(contexts_key)` — 컨텍스트 목록에서 기록값 비교.
- 사건: `build_case_tools(cases_key, exclude_key, past_only_key)` — 지난 사건의 근본원인과
  실제 수행한 CAPA (`get_past_cases`, 배치가 없으면 종결된 가장 최근 사건)·진행 상황
  (`get_incident_status`)·원인이 비슷한 다른 배치의 사건(`find_similar_cases`),
  `build_my_tasks_tool(tasks_key)` — 질문자의 처리 대기.
- 문서 툴: `search_regulation` — KGMP 고시 검색, `search_literature` — 수율 일탈 원인 논문 검색,
  `search_sop` — 사내 SOP 검색 (state 불필요).

컨텍스트 툴은 state[context_key]의 InvestigationContext만 읽는다.
DB 조회는 서비스가 미리 해서 넘긴다.
툴은 `app.core.stats`, `app.schemas`, `vector_search_repository`만 쓴다.

툴 오류는 `[code] 설명` 형식 (`format_tool_error` / `parse_tool_error`).
ToolNode의 예상 못한 툴 예외는 `tool_error_message`(`[tool_failed]`)로 LLM에 돌려준다.
"""

from langchain_core.tools import BaseTool

from app.agents.tools._tooling import (
    DEFAULT_CONTEXT_KEY,
    as_context,
    format_tool_error,
    parse_tool_error,
    tool_error_message,
)
from app.agents.tools.case_tools import build_case_tools, build_my_tasks_tool
from app.agents.tools.context_tools import build_context_tools, build_cross_scope_tools
from app.agents.tools.document_tools import search_literature, search_regulation, search_sop
from app.agents.tools.stats_tools import build_stats_tools


def build_investigation_tools(context_key: str = DEFAULT_CONTEXT_KEY) -> list[BaseTool]:
    """조회·계산 툴 6개 + 통계 툴 6개."""
    return [*build_context_tools(context_key), *build_stats_tools(context_key)]


__all__ = [
    "DEFAULT_CONTEXT_KEY",
    "as_context",
    "build_case_tools",
    "build_my_tasks_tool",
    "build_context_tools",
    "build_cross_scope_tools",
    "build_investigation_tools",
    "build_stats_tools",
    "format_tool_error",
    "parse_tool_error",
    "search_literature",
    "search_regulation",
    "search_sop",
    "tool_error_message",
]
