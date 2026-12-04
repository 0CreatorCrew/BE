"""Chat 그래프 테스트 공용: 배치 번호 컨텍스트와 그래프 실행 도우미."""

from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessageChunk

from app.agents.chat.graph import build_chat_graph
from app.core.batch_variables import FIXED_VARIABLES
from app.schemas.chat import ChatContext
from app.schemas.chat_agent import ChatResult
from app.schemas.investigation import InvestigationContext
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


async def run_chat(
    model: ScriptedChatModel,
    ctx: InvestigationContext,
    question: str,
    *,
    prior: ChatContext | None = None,
    max_tool_calls: int | None = None,
) -> ChatRun:
    graph = build_chat_graph(lambda _name: model)
    configurable: dict[str, Any] = {"model": "fake"}
    if max_tool_calls is not None:
        configurable["chat_max_tool_calls"] = max_tool_calls
    run = ChatRun()
    async for mode, event in graph.astream(
        {"chat_context": ctx, "question": question, "history": [], "prior": prior},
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
            run.state = event
    run.result = run.state.get("result")
    return run
