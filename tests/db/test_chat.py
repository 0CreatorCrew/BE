"""물어보기 API `POST /api/v1/chat/messages` — 실제 PostgreSQL 18 (testcontainers).

- 대본 그래프: SSE 이벤트 순서·종료(done / error), 스트림 전 검증(400·404·422),
  스트림 동안 DB 트랜잭션 없음.
- 실제 Chat 그래프 + 대본 LLM(`ScriptedChatModel`): seed 배치 값·차이, 없는 배치,
  누락 측정값, 후속 질문 맥락 유지.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, StateGraph
from sqlalchemy import text

from app.agents import Agent, AgentRegistry
from app.agents.chat.graph import build_chat_graph
from app.agents.chat.state import CONTEXTS_KEY, ChatState
from app.agents.progress import emit_answer, emit_step
from app.api import sse
from app.api.deps import get_agent_registry
from app.core.config import get_settings
from app.db import Database
from app.main import app
from app.schemas.chat import ChatFocus, ChatResult, ChatSessionView
from app.schemas.chat_agent import ChatPlan
from app.services.chat_service import extract_batch_candidates
from tests.agents.chat.conftest import use_kgmp
from tests.agents.chat.fake_model import ScriptedChatModel, call, one_call
from tests.db.test_investigation_context import _seed

pytestmark = pytest.mark.anyio

URL = "/api/v1/chat/messages"


# ── 도우미 ─────────────────────────────────────────────────────────────────────


def _events(response: Response) -> list[tuple[str, dict[str, Any]]]:
    """`event: <type>\\ndata: <json>` 블록들 → [(type, content)]."""
    events = []
    for block in response.text.strip().split("\n\n"):
        lines = block.split("\n")
        name = lines[0].removeprefix("event: ")
        payload = json.loads("\n".join(line.removeprefix("data: ") for line in lines[1:]))
        assert payload["type"] == name
        events.append((name, payload["content"]))
    return events


def _use_graph(graph) -> None:
    registry = AgentRegistry()
    registry.register("chat", Agent(description="fake", graph_like=graph, chat=False))
    app.dependency_overrides[get_agent_registry] = lambda: registry


@pytest.fixture
def restore_registry() -> Iterator[None]:
    yield
    app.dependency_overrides.pop(get_agent_registry, None)


def _scripted_graph(*, fail: bool = False, db: Database | None = None):
    """진행 1건 → 답변 조각 2건 → 결과. fail이면 답변 도중 예외."""
    observed: dict[str, Any] = {}

    async def run(state: ChatState) -> dict:
        if db is not None:
            # 스트림 중: 요청 세션의 트랜잭션이 이미 끝났는지 (다른 연결에서 확인)
            async with db.transaction() as session:
                observed["open_transactions"] = await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND state LIKE 'idle in transaction%' AND pid <> pg_backend_pid()"
                    )
                )
        observed["focus_row_ids"] = [
            b for ctx in state[CONTEXTS_KEY] for b in ctx.table.focus_row_ids
        ]
        emit_step(1, "질문을 이해하고 있어요")
        emit_answer("B8 수율은 ")
        if fail:
            raise RuntimeError("boom")
        emit_answer("96.506%입니다.")
        return {
            "result": ChatResult(
                answer="B8 수율은 96.506%입니다.",
                intent="lookup",
                session=ChatSessionView(
                    focus=ChatFocus(batch_nos=["B8"], metrics=["yield_pct"], intent="lookup")
                ),
            )
        }

    builder = StateGraph(ChatState)
    builder.add_node("run", run)
    builder.add_edge(START, "run")
    return builder.compile(), observed


def _compare_call(t: dict) -> object:
    others = [b for b in t["batch_nos"] if b != t["base_batch_no"]]
    return call(
        "compare_batches",
        {"base_batch_no": t["base_batch_no"], "batch_nos": others, "variables": t["metrics"]},
    )


class _ScriptedChat:
    """실제 Chat 그래프 + 대본 LLM. 요청 사이에 세션이 남도록 checkpointer를 붙인다."""

    def __init__(self) -> None:
        self.model: ScriptedChatModel | None = None
        graph = build_chat_graph(lambda _name: self.model)
        graph.checkpointer = InMemorySaver()
        _use_graph(graph)

    def use(self, model: ScriptedChatModel) -> None:
        self.model = model


@pytest.fixture
def scripted_chat(restore_registry: None) -> _ScriptedChat:
    return _ScriptedChat()


# ── SSE 순서·종료 ──────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("restore_registry")
async def test_stream_ends_with_done(client: AsyncClient, database: Database) -> None:
    await _seed(database)
    graph, observed = _scripted_graph(db=database)
    _use_graph(graph)

    response = await client.post(URL, json={"message": "B8 수율 알려줘"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(sse.MEDIA_TYPE)
    assert response.headers["cache-control"] == "no-cache"
    events = _events(response)
    assert [name for name, _ in events] == ["status", "delta", "delta", "done"]
    assert events[0][1]["text"] == "질문을 이해하고 있어요"
    done = events[-1][1]
    assert "".join(c["text"] for n, c in events if n == "delta") == done["answer"]
    assert done["session"]["focus"]["batch_nos"] == ["B8"]
    assert done["thread_id"]
    assert done["run_id"]
    assert "[DONE]" not in response.text
    # 서비스가 질문의 배치 번호로 컨텍스트를 적재했다
    assert observed["focus_row_ids"] == ["B8"]
    # 스트림 동안 요청 세션의 트랜잭션은 이미 닫혀 있다
    assert observed["open_transactions"] == 0


@pytest.mark.usefixtures("restore_registry")
async def test_error_mid_stream_ends_with_error(client: AsyncClient, database: Database) -> None:
    await _seed(database)
    graph, _ = _scripted_graph(fail=True)
    _use_graph(graph)

    response = await client.post(URL, json={"message": "B8 수율 알려줘"})

    assert response.status_code == 200  # 스트림이 이미 시작됐다
    events = _events(response)
    assert [name for name, _ in events] == ["status", "delta", "error"]
    error = events[-1][1]
    assert "boom" not in error["message"]  # 내부 오류 내용은 내보내지 않는다
    assert error["run_id"]


# ── 스트림 전 검증 (일반 JSON) ──────────────────────────────────────────────────


async def test_unavailable_model_is_400_before_stream(
    client: AsyncClient, database: Database
) -> None:
    no_key = get_settings().model_copy(update={"OPENAI_API_KEY": None})
    app.dependency_overrides[get_settings] = lambda: no_key
    try:
        response = await client.post(URL, json={"message": "B8 수율", "model": "gpt-6-luna"})
    finally:
        app.dependency_overrides.pop(get_settings, None)

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/json")


async def test_empty_message_is_422(client: AsyncClient, database: Database) -> None:
    response = await client.post(URL, json={"message": ""})

    assert response.status_code == 422


async def test_knowledge_question_on_empty_database(
    client: AsyncClient,
    database: Database,
    scripted_chat: _ScriptedChat,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """배치 데이터가 하나도 없어도 규정 질문에는 답한다 (배치 데이터는 필요할 때만)."""
    use_kgmp(monkeypatch, ["KGMP-p300-s1"])
    scripted_chat.use(
        ScriptedChatModel(
            ChatPlan(intent="knowledge", batch_ref="none"),
            one_call(lambda _t: call("search_regulation", {"query": "수율 일탈 조사"})),
        )
    )

    response = await client.post(URL, json={"message": "수율 일탈은 어떻게 조사해?"})

    name, done = _events(response)[-1]
    assert name == "done"
    assert [s["chunk_id"] for s in done["sources"]] == ["KGMP-p300-s1"]


# ── 실제 Chat 그래프 + 대본 LLM ─────────────────────────────────────────────────


async def test_compare_values_match_seed_and_follow_up_keeps_direction(
    client: AsyncClient, database: Database, scripted_chat: _ScriptedChat
) -> None:
    """'B7과 B8의 타정 수율을 비교해 줘' → '그럼 셋업 시간은?' 에서 같은 두 배치·방향."""
    await _seed(database)
    scripted_chat.use(
        ScriptedChatModel(
            ChatPlan(
                intent="compare",
                batch_nos=["B7", "B8"],
                base_batch_no="B7",
                process_name="타정",
                metrics=["yield_pct"],
            ),
            one_call(_compare_call),
            answer=lambda _p: "B8 수율이 B7보다 2.494%p 낮습니다.",
        )
    )

    first = await client.post(URL, json={"message": "B7과 B8의 타정 수율을 비교해 줘"})

    events = _events(first)
    names = [name for name, _ in events]
    assert names[0] == "status" and names[-1] == "done"
    assert "delta" in names and names.count("done") == 1
    done = events[-1][1]
    [row] = done["comparisons"]
    assert (row["base_batch"], row["batch"], row["variable"]) == ("B7", "B8", "yield_pct")
    assert (row["base_value"], row["value"]) == (99.0, 96.506)  # seed 값
    assert row["diff"] == pytest.approx(96.506 - 99.0, abs=1e-3)
    assert "".join(c["text"] for n, c in events if n == "delta") == done["answer"]
    assert done["session"]["focus"]["batch_nos"] == ["B7", "B8"]
    assert done["session"]["focus"]["base_batch_no"] == "B7"

    # 후속 질문: 배치 없이 지표만 — 같은 thread_id만 보내면 서버가 맥락을 이어받는다
    scripted_chat.use(
        ScriptedChatModel(
            ChatPlan(intent="lookup", metrics=["setup_duration_min"]), one_call(_compare_call)
        )
    )

    second = await client.post(
        URL, json={"message": "그럼 셋업 시간은?", "thread_id": done["thread_id"]}
    )

    follow = _events(second)[-1]
    assert follow[0] == "done"
    [row] = follow[1]["comparisons"]
    assert (row["base_batch"], row["batch"]) == ("B7", "B8")  # 같은 두 배치, 같은 방향
    assert (row["variable"], row["base_value"], row["value"]) == ("setup_duration_min", 48, 212)
    assert row["diff"] == 164
    assert follow[1]["session"]["focus"]["base_batch_no"] == "B7"
    assert follow[1]["thread_id"] == done["thread_id"]


async def test_nonexistent_batch_is_reported(
    client: AsyncClient, database: Database, scripted_chat: _ScriptedChat
) -> None:
    await _seed(database)
    model = ScriptedChatModel(ChatPlan(intent="lookup", batch_nos=["999"], metrics=["yield_pct"]))
    scripted_chat.use(model)

    response = await client.post(URL, json={"message": "999번 배치 수율 알려줘"})

    name, done = _events(response)[-1]
    assert name == "done"
    [issue] = done["issues"]
    assert (issue["kind"], issue["batches"]) == ("batch_not_found", ["999"])
    assert model.agent_calls == 0  # 조회할 배치가 없으니 툴 루프를 돌지 않는다


async def test_missing_measurement_is_not_zero(
    client: AsyncClient, database: Database, scripted_chat: _ScriptedChat
) -> None:
    """B5는 타정 요약 기록이 없다 → 셋업 시간 차이는 null, missing_value issue."""
    await _seed(database)
    scripted_chat.use(
        ScriptedChatModel(
            ChatPlan(
                intent="compare",
                batch_nos=["B4", "B5"],
                base_batch_no="B4",
                metrics=["setup_duration_min"],
            ),
            one_call(_compare_call),
        )
    )

    response = await client.post(URL, json={"message": "B4와 B5 셋업 시간 비교"})

    name, done = _events(response)[-1]
    assert name == "done"
    [row] = done["comparisons"]
    assert (row["base_value"], row["value"], row["diff"]) == (48, None, None)
    assert any(i["kind"] == "missing_value" and i["batches"] == ["B5"] for i in done["issues"])


# ── 배치 번호 후보 추출 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("850번과 851번의 타정 수율을 비교해 줘", ["850", "851"]),
        ("Batch 851이 왜 낮나요", ["851"]),
        ("배치851 수율", ["851"]),
        ("B8과 X01 비교", ["B8", "X01"]),
        ("2021년 3월 851번", ["851"]),
        ("최근 10개 배치 평균 수율, 97% 이상?", []),
    ],
)
def test_extract_batch_candidates(message: str, expected: list[str]) -> None:
    assert extract_batch_candidates(message) == expected


def test_extract_batch_candidates_keeps_prior_batches() -> None:
    assert extract_batch_candidates("그럼 평균 타정 압력은?", ["850", "851"]) == ["850", "851"]
