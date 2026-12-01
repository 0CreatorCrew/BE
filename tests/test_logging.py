import json
import logging
import re

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents import AgentRegistry
from app.api.deps import get_product_service
from app.core.logging_config import JsonFormatter, TextFormatter
from app.main import app

pytestmark = pytest.mark.anyio


def _access_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "app.access"]


async def test_generates_request_id_when_missing(client: AsyncClient) -> None:
    response = await client.get("/api/v1/agents")

    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])


async def test_keeps_valid_incoming_request_id(client: AsyncClient) -> None:
    response = await client.get("/api/v1/agents", headers={"X-Request-ID": "fe-abc_123"})

    assert response.headers["X-Request-ID"] == "fe-abc_123"


async def test_replaces_invalid_incoming_request_id(client: AsyncClient) -> None:
    response = await client.get("/api/v1/agents", headers={"X-Request-ID": "bad id <script>"})

    assert response.headers["X-Request-ID"] != "bad id <script>"
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])


async def test_writes_one_access_log_per_request(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    response = await client.get("/api/v1/agents", params={"secret": "q"})

    [record] = _access_records(caplog)
    assert record.levelno == logging.INFO
    assert (record.method, record.path, record.status) == ("GET", "/api/v1/agents", 200)
    assert record.duration_ms >= 0
    assert record.request_id == response.headers["X-Request-ID"]
    # 쿼리스트링은 기록하지 않는다
    assert "secret" not in JsonFormatter().format(record)


async def test_health_success_is_not_logged(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    await client.get("/health")

    assert _access_records(caplog) == []


async def test_unhandled_exception_is_logged_as_500(caplog: pytest.LogCaptureFixture) -> None:
    async def broken() -> None:
        raise RuntimeError("boom")

    app.dependency_overrides[get_product_service] = broken
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/v1/products")
    finally:
        app.dependency_overrides.pop(get_product_service, None)

    assert response.status_code == 500
    [record] = _access_records(caplog)
    assert record.levelno == logging.ERROR
    assert record.status == 500
    assert record.exc_info is not None


async def test_sse_stream_writes_one_access_log(
    client: AsyncClient, fake_registry: AgentRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    response = await client.post("/api/v1/agents/echo/stream", json={"message": "hi"})

    assert response.text.endswith("data: [DONE]\n\n")
    [record] = _access_records(caplog)
    assert record.status == 200
    assert not getattr(record, "client_disconnected", False)


def _record(**extra) -> logging.LogRecord:
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_outputs_one_line_with_extra_fields() -> None:
    line = JsonFormatter().format(_record(request_id="req-1", run_id="run-1", tokens=3))

    assert "\n" not in line
    payload = json.loads(line)
    assert payload["msg"] == "hello world"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"
    assert (payload["request_id"], payload["run_id"], payload["tokens"]) == ("req-1", "run-1", 3)


def test_text_formatter_shows_request_id_and_extra_fields() -> None:
    line = TextFormatter().format(
        _record(request_id="0123456789abcdef", status=200, path="/x", agent_id="echo")
    )

    assert "[req=01234567] app.test: hello world" in line
    # access 로그가 아니면 status 같은 필드도 그대로 보인다 (에이전트 요약의 status 등)
    assert "status=200" in line
    assert "path=/x" in line
    assert "agent_id=echo" in line


def test_text_formatter_omits_fields_already_in_access_message() -> None:
    record = _record(status=200, path="/x", method="GET", duration_ms=1.0, client_ip="1.2.3.4")
    record.name = "app.access"

    line = TextFormatter().format(record)

    assert "client_ip=1.2.3.4" in line
    assert "status=" not in line
    assert "path=" not in line
