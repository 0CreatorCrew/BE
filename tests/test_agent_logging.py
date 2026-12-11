"""에이전트 실행 요약 로그. 메시지 내용이 로그에 남지 않는지도 확인한다."""

import logging
from collections.abc import AsyncIterator, Iterator

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig, RunnableLambda
from langchain_core.tools import ToolException, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph

from app.agents import Agent, AgentRegistry
from app.agents.callbacks import AgentRunLogger
from app.api.deps import get_agent_registry
from app.core.llm_models import ModelPrice, OpenAIModelName
from app.core.logging_config import JsonFormatter
from app.main import app

pytestmark = pytest.mark.anyio

SECRET_INPUT = "my-secret-prompt-text"
SECRET_OUTPUT = "my-secret-llm-answer"
SECRET_TOOL_ARG = "my-secret-tool-arg"


@tool
async def lookup(query: str) -> str:
    """Look something up."""
    return "result"


def _build(node) -> StateGraph:
    builder = StateGraph(MessagesState)
    builder.add_node("node", node)
    builder.add_edge(START, "node")
    return builder.compile(checkpointer=InMemorySaver())


async def _llm_node(state: MessagesState, config: RunnableConfig) -> dict:
    model = GenericFakeChatModel(
        messages=iter(
            [
                AIMessage(
                    content=SECRET_OUTPUT,
                    usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                )
            ]
        )
    )
    return {"messages": [await model.ainvoke(state["messages"], config)]}


async def _tool_node(state: MessagesState, config: RunnableConfig) -> dict:
    result = await lookup.ainvoke({"query": SECRET_TOOL_ARG}, config)
    return {"messages": [AIMessage(content=result)]}


async def _failing_node(state: MessagesState) -> dict:
    raise ValueError("node failed")


@pytest.fixture
def registry() -> Iterator[AgentRegistry]:
    registry = AgentRegistry()
    for agent_id, node in {"llm": _llm_node, "tool": _tool_node, "fail": _failing_node}.items():
        registry.register(agent_id, Agent(description=agent_id, graph_like=_build(node)))
    app.dependency_overrides[get_agent_registry] = lambda: registry
    yield registry
    app.dependency_overrides.pop(get_agent_registry, None)


@pytest.fixture
async def no_raise_client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _run_summary(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    [record] = [r for r in caplog.records if r.getMessage() == "agent run finished"]
    return record


def _all_logs_as_json(caplog: pytest.LogCaptureFixture) -> str:
    formatter = JsonFormatter()
    return "\n".join(formatter.format(r) for r in caplog.records)


async def test_invoke_writes_run_summary_with_ids(
    client: AsyncClient, fake_registry: AgentRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    response = await client.post("/api/v1/agents/echo/invoke", json={"message": "hi"})

    body = response.json()
    record = _run_summary(caplog)
    assert (record.mode, record.status) == ("invoke", "ok")
    assert record.agent_id == "echo"
    assert record.thread_id == body["thread_id"]
    assert record.run_id == body["run_id"]
    assert record.request_id == response.headers["X-Request-ID"]
    assert record.llm_calls == 0
    # 같은 요청의 access 로그에도 실행 ID가 붙는다
    [access] = [r for r in caplog.records if r.name == "app.access"]
    assert access.run_id == body["run_id"]


async def test_stream_writes_run_summary(
    client: AsyncClient, fake_registry: AgentRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    response = await client.post("/api/v1/agents/echo/stream", json={"message": "hi"})

    record = _run_summary(caplog)
    assert (record.mode, record.status) == ("stream", "ok")
    assert record.request_id == response.headers["X-Request-ID"]


async def test_llm_calls_and_tokens_are_counted_without_content(
    client: AsyncClient, registry: AgentRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    response = await client.post("/api/v1/agents/llm/invoke", json={"message": SECRET_INPUT})

    assert response.json()["content"] == SECRET_OUTPUT
    record = _run_summary(caplog)
    assert (record.llm_calls, record.input_tokens, record.output_tokens) == (1, 10, 5)
    logs = _all_logs_as_json(caplog)
    assert SECRET_INPUT not in logs
    assert SECRET_OUTPUT not in logs


async def test_tool_calls_are_counted_without_arguments(
    client: AsyncClient, registry: AgentRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    await client.post("/api/v1/agents/tool/stream", json={"message": "hi"})

    record = _run_summary(caplog)
    assert (record.tool_calls, record.tool_errors) == (1, 0)
    [tool_log] = [r for r in caplog.records if r.getMessage() == "tool finished"]
    assert tool_log.tool == "lookup"
    assert SECRET_TOOL_ARG not in _all_logs_as_json(caplog)


async def test_failed_run_is_logged_as_error(
    no_raise_client: AsyncClient, registry: AgentRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    response = await no_raise_client.post("/api/v1/agents/fail/invoke", json={"message": "hi"})

    assert response.status_code == 500
    record = _run_summary(caplog)
    assert record.levelno == logging.ERROR
    assert (record.status, record.error_type) == ("error", "ValueError")


# ── 모델 선택 지표 (이슈 #71): 모델별 토큰·추정 비용·작업별 집계·정확도 ─────────────

LUNA_PRICE = ModelPrice(input=0.1, output=0.5, cached_input=0.01)


def _fake_llm(model_name: str | None, n_in: int, n_out: int, cached: int = 0):
    usage: dict = {"input_tokens": n_in, "output_tokens": n_out, "total_tokens": n_in + n_out}
    if cached:
        usage["input_token_details"] = {"cache_read": cached}
    metadata = {"model_name": model_name} if model_name else {}
    return GenericFakeChatModel(
        messages=iter(
            [AIMessage(content=SECRET_OUTPUT, usage_metadata=usage, response_metadata=metadata)]
        )
    )


async def test_tokens_cost_and_tasks_are_counted_per_model_and_task() -> None:
    run_logger = AgentRunLogger({OpenAIModelName.GPT_6_LUNA: LUNA_PRICE})

    for task, n_in in [("chat.respond", 1_000_000), ("chat.respond", 0), ("rca.draft", 0)]:
        model = _fake_llm("gpt-6-luna-2026-11-01", n_in, 200_000, cached=n_in // 2)
        await model.ainvoke(SECRET_INPUT, {"callbacks": [run_logger], "tags": [f"task:{task}"]})

    summary = run_logger.summary()
    assert summary["tokens_by_model"] == {
        "gpt-6-luna-2026-11-01": {"input": 1_000_000, "output": 600_000, "cached": 500_000}
    }
    assert summary["cached_input_tokens"] == 500_000
    # 50만×0.1 + 50만×0.01 + 60만×0.5 (USD / 1M)
    assert summary["cost_usd"] == pytest.approx(0.05 + 0.005 + 0.3)
    assert set(summary["tasks"]) == {"chat.respond", "rca.draft"}
    assert summary["tasks"]["chat.respond"]["calls"] == 2
    assert summary["tasks"]["chat.respond"]["input_tokens"] == 1_000_000
    assert summary["tasks"]["rca.draft"]["output_tokens"] == 200_000
    assert summary["tasks"]["rca.draft"]["duration_ms"] >= 0


async def test_cost_is_null_when_a_model_has_no_price() -> None:
    run_logger = AgentRunLogger({OpenAIModelName.GPT_6_LUNA: LUNA_PRICE})

    await _fake_llm("gpt-6-luna", 10, 5).ainvoke("q", {"callbacks": [run_logger]})
    await _fake_llm("gpt-6.1-terra", 10, 5).ainvoke("q", {"callbacks": [run_logger]})

    summary = run_logger.summary()
    assert summary["cost_usd"] is None  # 일부 모델만 더한 비용은 비교에 쓸 수 없다
    # task tag가 없는 호출은 "-"로 묶인다
    [(task, stats)] = summary["tasks"].items()
    assert (task, stats["calls"], stats["input_tokens"]) == ("-", 2, 20)
    assert AgentRunLogger().summary()["cost_usd"] is None  # LLM 호출 없음


async def test_handled_tool_errors_are_counted() -> None:
    @tool
    async def strict(query: str) -> str:
        """Fails with a handled error."""
        raise ToolException(f"[unknown_variable] {SECRET_TOOL_ARG}")

    strict.handle_tool_error = True
    run_logger = AgentRunLogger()
    call = {"type": "tool_call", "id": "1", "name": "strict", "args": {"query": SECRET_TOOL_ARG}}

    result = await strict.ainvoke(call, {"callbacks": [run_logger]})

    assert result.status == "error"
    assert (run_logger.tool_calls, run_logger.tool_errors) == (1, 1)


async def test_structured_output_failures_are_counted_once_per_task() -> None:
    def parse(_: object) -> object:
        raise OutputParserException("bad json")

    chain = RunnableLambda(lambda x: x) | RunnableLambda(parse)
    run_logger = AgentRunLogger()

    with pytest.raises(OutputParserException):
        await chain.ainvoke("q", {"callbacks": [run_logger], "tags": ["task:rca.draft"]})

    assert run_logger.summary()["structured_errors"] == {"rca.draft": 1}


async def test_run_summary_log_has_model_metrics_without_content(
    client: AsyncClient, registry: AgentRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    await client.post("/api/v1/agents/llm/invoke", json={"message": SECRET_INPUT})

    record = _run_summary(caplog)
    assert record.tokens_by_model == {"unknown": {"input": 10, "output": 5, "cached": 0}}
    assert record.cost_usd is None
    assert record.tasks["-"]["calls"] == 1
    assert record.structured_errors == {}
    logs = _all_logs_as_json(caplog)
    assert '"tokens_by_model"' in logs
    assert SECRET_INPUT not in logs and SECRET_OUTPUT not in logs
