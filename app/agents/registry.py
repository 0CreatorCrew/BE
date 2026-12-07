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
    chat: bool = True
    """False면 대화형 API(`/agents/{id}/invoke|stream`)에 노출하지 않는다.
    입력 state를 서비스가 만들어 넣어야 하는 에이전트(RCA 등)용."""
    memory: bool | None = None
    """lifespan의 공용 checkpointer/store를 붙일지. None이면 `chat`을 따른다.
    대화형 API에는 숨기지만 thread 단위 세션이 필요한 에이전트(물어보기)는 True."""

    @property
    def uses_memory(self) -> bool:
        return self.chat if self.memory is None else self.memory


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}

    def register(self, agent_id: str, agent: Agent) -> None:
        if agent_id in self._agents:
            raise ValueError(f"Agent '{agent_id}' is already registered")
        self._agents[agent_id] = agent

    def items(self, *, chat_only: bool = False) -> list[tuple[str, Agent]]:
        return [(k, a) for k, a in self._agents.items() if a.chat or not chat_only]

    def get_chat(self, agent_id: str) -> AgentGraph:
        """대화형 API용. chat=False 에이전트는 없는 것으로 본다."""
        agent = self._agents.get(agent_id)
        if agent is None or not agent.chat:
            raise AgentNotFoundError(agent_id)
        return self.get(agent_id)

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
        """`Agent.uses_memory`인 에이전트에만 붙인다. RCA처럼 한 번에 끝까지 돌고 재개하지 않는
        에이전트에는 붙이지 않는다 (큰 입력 state가 checkpointer에 쌓이지 않게)."""
        for agent_id, agent in self._agents.items():
            if not agent.uses_memory:
                continue
            try:
                graph = self.get(agent_id)
            except AgentNotReadyError:
                continue
            graph.checkpointer = checkpointer
            graph.store = store


# 실제 에이전트는 여기서 등록한다.
# ex) agent_registry.register("chatbot", Agent(description="...", graph_like=chatbot))
agent_registry = AgentRegistry()


def _register_agents() -> None:
    from app.agents.capa.graph import capa_graph  # noqa: PLC0415 — 순환 import 방지
    from app.agents.chat.graph import chat_graph  # noqa: PLC0415 — 순환 import 방지
    from app.agents.rca.graph import rca_graph  # noqa: PLC0415 — 순환 import 방지

    agent_registry.register(
        "rca",
        Agent(
            description="수율 일탈·이상 근본원인 분석 (6M 가설, 가설별 5 Why, 우선순위)",
            graph_like=rca_graph,
            chat=False,
        ),
    )
    agent_registry.register(
        "capa",
        Agent(
            description="CAPA 시정·예방조치 초안과 유효성 평가 계획 (문서 근거 검증, 수치 가드)",
            graph_like=capa_graph,
            chat=False,  # 입력 state(근본원인·배치 컨텍스트)를 서비스가 만든다
            memory=True,  # 안마다 thread 하나: 사람 검토(interrupt)에서 멈췄다 이어 간다
        ),
    )
    # 이름과 달리 chat=False: 입력 state(배치 컨텍스트)가 필요해 /agents/*로는 열지 않고
    # 전용 엔드포인트(POST /chat/threads/{thread_id}/messages)로만 실행한다.
    # memory=True: 대화 세션(대화·요약·관심 배치)은 공용 checkpointer에 thread 단위로 남는다.
    agent_registry.register(
        "chat",
        Agent(
            description="물어보기: 운영 정보 조회·배치 비교·규정 검색 (SSE 답변)",
            graph_like=chat_graph,
            chat=False,  # 입력 데이터를 서비스가 만든다 → /agents/* 대화형 API에는 숨긴다
            memory=True,  # thread 단위 세션 (대화·요약·관심 배치)
        ),
    )


_register_agents()
