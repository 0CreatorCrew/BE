"""서비스 기동 시 async 초기화(MCP 클라이언트, 외부 리소스 등)가 필요한 에이전트의 기반 클래스."""

from abc import ABC, abstractmethod

from langgraph.pregel import Pregel


class LazyLoadingAgent(ABC):
    def __init__(self) -> None:
        self._loaded = False
        self._graph: Pregel | None = None

    @property
    def loaded(self) -> bool:
        return self._loaded

    @abstractmethod
    async def load(self) -> None:
        """외부 연결/도구를 준비하고 self._graph를 만든 뒤 self._loaded = True로 설정한다."""

    def get_graph(self) -> Pregel:
        if not self._loaded:
            raise RuntimeError("Agent not loaded. Call load() first.")
        if self._graph is None:
            raise RuntimeError("Agent graph not created during load().")
        return self._graph
