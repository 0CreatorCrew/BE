import logging
from dataclasses import dataclass

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.pregel import Pregel
from langgraph.store.base import BaseStore

from app.agents.lazy import LazyLoadingAgent
from app.core.exceptions import AgentNotFoundError, AgentNotReadyError

logger = logging.getLogger(__name__)

# StateGraph(...).compile()의 CompiledStateGraph와 @entrypoint 함수 모두 Pregel이다.
type AgentGraph = Pregel
type AgentGraphLike = Pregel | LazyLoadingAgent


@dataclass(frozen=True)
class Agent:
    description: str
    graph_like: AgentGraphLike


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}

    def register(self, agent_id: str, agent: Agent) -> None:
        if agent_id in self._agents:
            raise ValueError(f"Agent '{agent_id}' is already registered")
        self._agents[agent_id] = agent

    def items(self) -> list[tuple[str, Agent]]:
        return list(self._agents.items())

    def get(self, agent_id: str) -> AgentGraph:
        agent = self._agents.get(agent_id)
        if agent is None:
            raise AgentNotFoundError(agent_id)
        graph_like = agent.graph_like
        if isinstance(graph_like, LazyLoadingAgent):
            if not graph_like.loaded:
                raise AgentNotReadyError(agent_id)
            return graph_like.get_graph()
        return graph_like

    async def load_all(self) -> None:
        """Lazy 에이전트를 로드한다. 실패해도 기동은 계속하고 해당 에이전트 호출만 503."""
        for agent_id, agent in self._agents.items():
            if not isinstance(agent.graph_like, LazyLoadingAgent):
                continue
            try:
                await agent.graph_like.load()
                logger.info("Agent loaded: %s", agent_id)
            except Exception:
                logger.exception("Failed to load agent: %s", agent_id)

    def attach_memory(self, checkpointer: BaseCheckpointSaver, store: BaseStore) -> None:
        for agent_id, _ in self.items():
            try:
                graph = self.get(agent_id)
            except AgentNotReadyError:
                continue
            graph.checkpointer = checkpointer
            graph.store = store


# 실제 에이전트는 여기서 등록한다.
# ex) agent_registry.register("chatbot", Agent(description="...", graph_like=chatbot))
agent_registry = AgentRegistry()
