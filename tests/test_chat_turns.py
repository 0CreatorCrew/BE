"""ChatService 턴 실행 — 연결과 분리된 턴 태스크, 대화별 한 번에 한 질문 (DB 불필요).

- `done`은 답이 나오자마자(압축 전에) 나가고, 그 뒤 클라이언트가 떠나도 턴은 압축·저장까지 끝난다.
- 답을 만들다 실패한 턴은 대화·세션을 바꾸지 않고, 다음 턴은 실패 지점의 state를 이어받지 않는다.
- 답을 만드는 중인 대화에 새 질문 → 409, 압축 중이면 끝날 때까지 기다렸다 이어간다.
"""

import asyncio
import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver

from app.agents import Agent, AgentRegistry
from app.agents.chat.graph import build_chat_graph
from app.agents.chat.prompts import SUMMARY_SYSTEM
from app.core.config import Settings
from app.core.exceptions import ChatThreadBusyError
from app.models import ChatThread
from app.schemas.auth import UserProfile
from app.schemas.chat import DEFAULT_THREAD_TITLE, ChatMessageRequest, ChatStreamEvent
from app.schemas.chat_agent import ChatPlan
from app.schemas.investigation import BatchContextSet
from app.services.agent_service import AgentService
from app.services.chat_service import ChatService, ChatTurnRegistry
from tests.agents.chat.conftest import use_kgmp
from tests.agents.chat.fake_model import ScriptedChatModel, call, one_call

pytestmark = pytest.mark.anyio

USER = 1
PROFILE = UserProfile(person_id=USER, login_id="user", person_name=None, role=None)
LONG_ANSWER = "청소 밸리데이션은 잔류물 허용 기준을 정하고 확인한다. " * 25  # ≈ 350토큰


class _NoBatches:
    """지식 질문만 쓰므로 배치 데이터는 늘 없다."""

    async def build_batch_contexts(self, batch_nos, **_kwargs) -> BatchContextSet:
        return BatchContextSet()


class _Threads:
    """chat_thread 대신 (이 테스트는 DB 없이 턴 실행만 본다)."""

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, ChatThread] = {}

    def add(self) -> uuid.UUID:
        thread_id = uuid.uuid4()
        self.rows[thread_id] = ChatThread(
            thread_id=thread_id, user_id=str(USER), owner_person_id=USER, title=DEFAULT_THREAD_TITLE
        )
        return thread_id

    async def get(self, thread_id: uuid.UUID) -> ChatThread | None:
        return self.rows.get(thread_id)

    async def touch(self, thread_id: uuid.UUID, *, title: str | None = None) -> None:
        if title is not None:
            self.rows[thread_id].title = title


class _GatedModel(ScriptedChatModel):
    """요약 호출이 `gate`가 열릴 때까지 멈춘다 (압축이 done 뒤에 도는지 보려고)."""

    def __init__(self, *args: Any, gate: asyncio.Event | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.gate = gate

    async def ainvoke(
        self, messages: list[BaseMessage], config: RunnableConfig | None = None
    ) -> AIMessage:
        summarizing = isinstance(messages[0], SystemMessage) and (
            messages[0].content == SUMMARY_SYSTEM
        )
        if summarizing and self.gate is not None:
            await self.gate.wait()
        return await super().ainvoke(messages, config)


def _knowledge_model(**kwargs: Any) -> _GatedModel:
    return _GatedModel(
        ChatPlan(intent="knowledge", batch_ref="none"),
        one_call(lambda _t: call("search_regulation", {"query": "청소 밸리데이션"})),
        answer=lambda _p: LONG_ANSWER,
        summary=lambda _p: "청소 밸리데이션 기준을 물었다",
        **kwargs,
    )


class _Chat:
    """실제 Chat 그래프 + 대본 LLM + InMemorySaver, 압축 한도는 작게(한 턴 넘으면 압축)."""

    def __init__(self) -> None:
        self.model: ScriptedChatModel | None = None
        graph = build_chat_graph(lambda _name: self.model)
        graph.checkpointer = InMemorySaver()
        registry = AgentRegistry()
        registry.register(
            "chat", Agent(description="chat", graph_like=graph, chat=False, memory=True)
        )
        settings = Settings(CHAT_MEMORY_MAX_TOKENS=500, CHAT_MEMORY_KEEP_TURNS=1)
        self.agents = AgentService(registry, settings)
        self.turns = ChatTurnRegistry()
        self.threads = _Threads()
        self.service = ChatService(
            _NoBatches(), self.threads, self.agents, settings, turns=self.turns
        )
        self._ids: dict[str, uuid.UUID] = {}

    def thread(self, key: str) -> str:
        """테스트 안의 이름 → 대화 ID (처음이면 대화를 만든다)."""
        if key not in self._ids:
            self._ids[key] = self.threads.add()
        return str(self._ids[key])

    async def ask(self, model: ScriptedChatModel, message: str, key: str):
        self.model = model
        thread_id = uuid.UUID(self.thread(key))
        return await self.service.prepare(thread_id, ChatMessageRequest(message=message), PROFILE)

    async def events(self, prepared) -> list[ChatStreamEvent]:
        return [e async for e in self.service.stream(prepared)]

    async def turn(self, model: ScriptedChatModel, message: str, key: str):
        """질문 → 이벤트 끝까지 → 턴(압축·저장)이 끝날 때까지."""
        events = await self.events(await self.ask(model, message, key))
        await self.wait(key)
        return events

    async def wait(self, key: str) -> None:
        await self.turns.wait(self.thread(key))

    def running(self, key: str) -> bool:
        return self.turns.is_running(self.thread(key))

    async def state(self, key: str) -> dict[str, Any]:
        return await self.agents.get_state("chat", self.thread(key))


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> _Chat:
    use_kgmp(monkeypatch, ["KGMP-p310-s1"])
    return _Chat()


async def test_done_comes_before_compaction_and_leaving_keeps_the_turn(chat: _Chat) -> None:
    await chat.turn(_knowledge_model(), "청소 밸리데이션 기준이 뭐야?", "t1")
    gate = asyncio.Event()
    prepared = await chat.ask(_knowledge_model(gate=gate), "잔류물 기준은?", "t1")

    stream = chat.service.stream(prepared)
    seen = []
    async for event in stream:
        seen.append(event.type)
        if event.type == "done":
            break
    await stream.aclose()  # done을 받고 바로 연결을 닫는 클라이언트

    assert seen[-1] == "done" and "error" not in seen
    assert chat.running("t1")  # 압축(요약)이 아직 남아 있다
    gate.set()
    await chat.wait("t1")

    state = await chat.state("t1")
    assert state["summary"] == "청소 밸리데이션 기준을 물었다"
    assert [m.content for m in state["messages"]] == ["잔류물 기준은?", LONG_ANSWER]
    assert state["session"]["turn"] == 2
    assert not chat.running("t1")


async def test_failed_turn_leaves_session_unchanged(chat: _Chat) -> None:
    await chat.turn(_knowledge_model(), "청소 밸리데이션 기준이 뭐야?", "t1")
    before = await chat.state("t1")

    def fail(_prompt: str) -> str:
        raise RuntimeError("answer model down")

    broken = _GatedModel(
        ChatPlan(intent="knowledge", batch_ref="none"),
        one_call(lambda _t: call("search_regulation", {"query": "잔류물"})),
        answer=fail,
    )
    events = await chat.turn(broken, "잔류물 기준은?", "t1")

    assert [e.type for e in events][-1] == "error"
    after = await chat.state("t1")
    assert [m.content for m in after["messages"]] == [m.content for m in before["messages"]]
    assert after["session"] == before["session"]

    # 다음 턴은 실패한 턴의 툴 루프를 이어받지 않는다 (새 작업 지시로 시작)
    retry = _knowledge_model()
    events = await chat.turn(retry, "잔류물 기준은?", "t1")
    assert events[-1].type == "done"
    assert retry.agent_calls == 2  # 툴 호출 1번 + 끝 (대본이 새 작업 지시를 찾았다)
    assert (await chat.state("t1"))["session"]["turn"] == 2


async def test_question_while_compacting_waits_for_it(chat: _Chat) -> None:
    await chat.turn(_knowledge_model(), "청소 밸리데이션 기준이 뭐야?", "t1")
    gate = asyncio.Event()
    first = await chat.events(await chat.ask(_knowledge_model(gate=gate), "잔류물 기준은?", "t1"))
    assert first[-1].type == "done"

    # 대본 모델은 _Chat이 하나를 공유하므로 다음 모델도 같은 gate (앞 턴 압축이 계속 멈춰 있게)
    waiting = asyncio.create_task(chat.ask(_knowledge_model(gate=gate), "표면 시료 채취는?", "t1"))
    await asyncio.sleep(0.05)
    assert not waiting.done()  # 앞 턴 압축이 끝나길 기다린다
    gate.set()
    events = await chat.events(await waiting)
    await chat.wait("t1")

    assert events[-1].type == "done"
    state = await chat.state("t1")
    assert state["session"]["turn"] == 3
    assert state["summary"]  # 앞 턴 압축이 저장된 뒤에 이어졌다


async def test_thread_answering_is_busy() -> None:
    turns = ChatTurnRegistry()
    turn = await turns.claim("t1")

    with pytest.raises(ChatThreadBusyError):
        await turns.claim("t1")
    assert (await turns.claim("t2")).thread_id == "t2"  # 다른 대화는 상관없다

    turns.release(turn)
    assert (await turns.claim("t1")).thread_id == "t1"


async def test_compaction_that_takes_too_long_is_busy() -> None:
    turns = ChatTurnRegistry()
    turn = await turns.claim("t1")
    gate = asyncio.Event()
    turns.start(turn, gate.wait())
    turn.answered = True

    with pytest.raises(ChatThreadBusyError):
        await turns.claim("t1", wait_seconds=0.01)
    gate.set()
    assert (await turns.claim("t1")).thread_id == "t1"


async def test_failed_prepare_releases_the_thread(chat: _Chat) -> None:
    async def broken_state(*_args: Any) -> dict[str, Any]:
        raise RuntimeError("checkpointer down")

    chat.agents.get_state = broken_state  # type: ignore[method-assign]

    with pytest.raises(RuntimeError):
        await chat.ask(_knowledge_model(), "청소 밸리데이션 기준이 뭐야?", "t1")
    assert not chat.running("t1")
