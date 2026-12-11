"""Chat 그래프 테스트 공용: 배치 번호 컨텍스트와 그래프 실행 도우미."""

from collections.abc import Sequence
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.chat.graph import build_chat_graph
from app.agents.chat.nodes import turn_input
from app.agents.tools import document_tools
from app.core.batch_variables import FIXED_VARIABLES, ipc_variable
from app.schemas.chat import ChatResult, ChatSessionMemory
from app.schemas.investigation import BatchContextSet, InvestigationContext
from app.schemas.vector_search import (
    ClauseContext,
    KgmpChunk,
    KgmpKind,
    KgmpSearchHit,
    SopChunk,
    SopSearchHit,
)
from tests.agents.chat.fake_model import ScriptedChatModel
from tests.agents.tools.conftest import make_context

# 본압축력 평균(타정 압력): 850 = 12.0, 851 = 13.5, 849는 기록 없음
COMP_FORCE = {"849": None, "850": 12.0, "851": 13.5}


def make_chat_context(
    focus: Sequence[str] = ("850", "851"),
    *,
    missing: Sequence[str] = (),
    excluded: dict[str, str] | None = None,
) -> InvestigationContext:
    """make_context(722~851) + 본압축력 평균 열, focus 행 = 질문의 배치 (배치 번호 컨텍스트)."""
    base = make_context().model_dump()
    row_ids = base["table"]["row_ids"]
    base["table"]["features"]["main_comp_force_mean"] = [COMP_FORCE.get(b, 12.5) for b in row_ids]
    base["table"]["units"]["main_comp_force_mean"] = "kN"
    base["table"]["focus_row_ids"] = list(focus)
    base["variables"]["main_comp_force_mean"] = FIXED_VARIABLES["main_comp_force_mean"]
    base["focus"].update(incident_id=None, incident_no=None, incident_type=None)
    base["scope"]["n_reference_batches"] = len(row_ids) - len(focus)
    base["missing_batch_nos"] = list(missing)
    base["excluded_batches"] = excluded or {}
    return InvestigationContext.model_validate(base)


def with_powder_moisture(ctx: InvestigationContext) -> InvestigationContext:
    """용기 투입 시 수분(분말 수분) 열을 더한다: 851 = 3.382%, 나머지 3.1%."""
    data = ctx.model_dump()
    info = ipc_variable("powder_container_moisture", "용기 투입 시 수분", "%")
    data["variables"][info.name] = info
    data["table"]["units"][info.name] = "%"
    data["table"]["features"][info.name] = [
        3.382 if b == "851" else 3.1 for b in data["table"]["row_ids"]
    ]
    return InvestigationContext.model_validate(data)


def value(ctx: InvestigationContext, name: str, batch: str) -> float | None:
    return ctx.table.features[name][ctx.table.row_ids.index(batch)]


class ChatRun:
    def __init__(self) -> None:
        self.result: ChatResult | None = None
        self.custom: list[dict[str, Any]] = []
        self.tokens: list[tuple[str, str]] = []  # (node, text)
        self.state: dict[str, Any] = {}

    @property
    def statuses(self) -> list[tuple[int, str]]:
        return [(c["stage"], c["text"]) for c in self.custom if c["type"] == "agent_step"]

    @property
    def answer_deltas(self) -> list[str]:
        return [c["text"] for c in self.custom if c["type"] == "answer_delta"]

    @property
    def streamed_answer(self) -> str:
        return "".join(text for node, text in self.tokens if node == "respond")


def as_data(ctx: InvestigationContext | BatchContextSet | None) -> BatchContextSet:
    """테스트용: 컨텍스트 하나(또는 없음) → 서비스가 넘기는 BatchContextSet."""
    if ctx is None:
        return BatchContextSet()
    if isinstance(ctx, BatchContextSet):
        return ctx
    return BatchContextSet(
        contexts=[ctx],
        missing_batch_nos=ctx.missing_batch_nos,
        excluded_batches=ctx.excluded_batches,
    )


async def _stream(graph, state: dict[str, Any], configurable: dict[str, Any]) -> ChatRun:
    run = ChatRun()
    async for mode, event in graph.astream(
        state,
        config={"configurable": configurable},
        stream_mode=["custom", "messages", "values"],
    ):
        if mode == "custom":
            run.custom.append(event.content[0])
        elif mode == "messages":
            chunk, metadata = event
            # AgentService와 같은 기준: LLM 토큰(AIMessageChunk)만, skip_stream 태그는 제외
            if (
                isinstance(chunk, AIMessageChunk)
                and "skip_stream" not in metadata.get("tags", [])
                and chunk.content
            ):
                run.tokens.append((metadata.get("langgraph_node"), str(chunk.content)))
        else:
            # ChatService와 같은 기준: finalize 직후 state의 result (compact가 끝에 비운다)
            run.state = event
            if run.result is None and event.get("result") is not None:
                run.result = event["result"]
    return run


async def run_chat(
    model: ScriptedChatModel,
    ctx: InvestigationContext | BatchContextSet | None,
    question: str,
    *,
    session: ChatSessionMemory | None = None,
    max_tool_calls: int | None = None,
    past_cases: list[dict[str, Any]] | None = None,
    asker_role: str | None = None,
    my_tasks: dict[str, Any] | None = None,
) -> ChatRun:
    """한 턴 (checkpointer 없음). 세션은 `session`으로 직접 넣는다."""
    graph = build_chat_graph(lambda _name: model)
    configurable: dict[str, Any] = {"model": "fake"}
    if max_tool_calls is not None:
        configurable["chat_max_tool_calls"] = max_tool_calls
    state = turn_input(question, as_data(ctx), past_cases, asker_role=asker_role, my_tasks=my_tasks)
    if session is not None:
        state["session"] = session.model_dump(mode="json")
    return await _stream(graph, state, configurable)


class ChatConversation:
    """같은 thread_id로 여러 턴 (InMemorySaver). 턴마다 대본 모델을 바꿀 수 있다."""

    def __init__(self, **configurable: Any) -> None:
        self.model: ScriptedChatModel | None = None
        self.graph = build_chat_graph(lambda _name: self.model)
        self.graph.checkpointer = InMemorySaver()
        self.configurable = {"model": "fake", "thread_id": str(uuid4()), **configurable}

    async def ask(
        self,
        model: ScriptedChatModel,
        question: str,
        ctx: InvestigationContext | BatchContextSet | None,
        past_cases: list[dict[str, Any]] | None = None,
    ) -> ChatRun:
        self.model = model
        state = turn_input(question, as_data(ctx), past_cases)
        return await _stream(self.graph, state, self.configurable)

    async def state(self) -> dict[str, Any]:
        snapshot = await self.graph.aget_state({"configurable": self.configurable})
        return dict(snapshot.values)


# ── 가짜 문서 검색 (KGMP·SOP) ──────────────────────────────────────────────────

SOP_TITLE = "타정 수율 일탈 대응 표준작업절차서"


class _FakeKgmp:
    def __init__(self, chunk_ids: list[str], sop_ids: list[str] | None = None) -> None:
        self.chunk_ids = chunk_ids
        self.sop_ids = sop_ids or []

    async def search_sop(self, query, *, limit, score_threshold=None):
        return [
            SopSearchHit(
                point_id=100 + i,
                score=0.88 - i * 0.01,
                chunk=SopChunk.model_validate(
                    {
                        "id": chunk_id,
                        "kind": SOP_TITLE,
                        "location": "3. 작업 절차 > 3.2 분말 대기·투입",
                        "heading": "3.2 분말 대기·투입",
                        "text": "호퍼가 준비되면 그때 뚜껑을 열고 바로 투입한다 (개방 3분 이내).",
                    }
                ),
            )
            for i, chunk_id in enumerate(self.sop_ids)
        ]

    async def search_kgmp(self, query, *, limit, kinds=None, score_threshold=None):
        return [
            KgmpSearchHit(
                point_id=i,
                score=0.9 - i * 0.01,
                chunk=KgmpChunk(
                    id=chunk_id,
                    kind=KgmpKind.MANUFACTURE.value,
                    document_id="doc-1",
                    location=f"PDF {300 + i}쪽",
                    heading="공정 관리",
                    text="제조공정 중 수율을 확인하고 기준을 벗어나면 조사한다.",
                    clause_context=[ClauseContext(id="c", text="[별표 1]")],
                ),
            )
            for i, chunk_id in enumerate(self.chunk_ids)
        ]


def use_kgmp(
    monkeypatch: pytest.MonkeyPatch, chunk_ids: list[str], sop_ids: list[str] | None = None
) -> None:
    monkeypatch.setattr(
        document_tools,
        "get_vector_search_repository",
        lambda _settings: _FakeKgmp(chunk_ids, sop_ids),
    )
