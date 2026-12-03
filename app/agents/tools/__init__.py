"""RCA·CAPA 에이전트 공용 툴.

- 통계 툴: `build_stats_tools(context_key)` — state[context_key]의 InvestigationContext를 읽는다.
  계산 로직은 `analysis` 모듈 (state 무관, 단위 테스트는 여기서).
- 문서 툴: `search_regulation` — KGMP 고시 검색 (state 불필요).

툴은 `app.core.stats`, `app.schemas`, `vector_search_repository`만 쓴다.
DB 조회는 서비스가 미리 해서 state로 넘긴다.
"""

from app.agents.tools.document_tools import search_regulation
from app.agents.tools.stats_tools import DEFAULT_CONTEXT_KEY, build_stats_tools

__all__ = ["DEFAULT_CONTEXT_KEY", "build_stats_tools", "search_regulation"]
