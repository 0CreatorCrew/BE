"""LangSmith 트레이싱 설정. langsmith.Client는 생성 시 네트워크를 쓰므로 가짜로 교체한다."""

from typing import Any

import pytest
from langchain_core.tracers.langchain import LangChainTracer

from app.core import tracing as tracing_module
from app.core.config import Settings
from app.core.tracing import Tracing


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)


class FakeClient:
    instances: list["FakeClient"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.flushed = False
        FakeClient.instances.append(self)

    def flush(self) -> None:
        self.flushed = True


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> type[FakeClient]:
    FakeClient.instances = []
    monkeypatch.setattr(tracing_module, "Client", FakeClient)
    monkeypatch.setattr(tracing_module, "wait_for_all_tracers", lambda: None)
    return FakeClient


def test_settings_defaults() -> None:
    settings = _settings()

    assert settings.langsmith_enabled is False
    assert settings.langsmith_project == "creatorcrew-be-local"
    assert settings.langsmith_hide_content is False


def test_tracing_requires_api_key() -> None:
    assert _settings(LANGSMITH_TRACING=True).langsmith_enabled is False
    assert _settings(LANGSMITH_TRACING=True, LANGSMITH_API_KEY="k").langsmith_enabled is True


def test_hide_content_defaults_to_prod_only_and_can_be_overridden() -> None:
    assert _settings(APP_ENV="dev").langsmith_hide_content is False
    assert _settings(APP_ENV="prod").langsmith_hide_content is True
    assert _settings(APP_ENV="prod", LANGSMITH_HIDE_CONTENT=False).langsmith_hide_content is False
    assert _settings(APP_ENV="local", LANGSMITH_HIDE_CONTENT=True).langsmith_hide_content is True


def test_disabled_tracing_returns_no_callbacks(fake_client: type[FakeClient]) -> None:
    tracing = Tracing()
    tracing.configure(_settings(LANGSMITH_TRACING=True))  # 키 없음

    assert tracing.enabled is False
    assert tracing.callbacks() == []
    assert fake_client.instances == []


def test_enabled_tracing_builds_one_client_and_tracer_per_run(
    fake_client: type[FakeClient],
) -> None:
    tracing = Tracing()
    tracing.configure(
        _settings(
            LANGSMITH_TRACING=True,
            LANGSMITH_API_KEY="lsv2-test",
            LANGSMITH_PROJECT="my-project",
            LANGSMITH_SAMPLING_RATE=0.25,
        )
    )

    [client] = fake_client.instances
    assert client.kwargs["api_key"] == "lsv2-test"
    assert client.kwargs["tracing_sampling_rate"] == 0.25
    assert (client.kwargs["hide_inputs"], client.kwargs["hide_outputs"]) == (False, False)

    first, second = tracing.callbacks(), tracing.callbacks()
    assert isinstance(first[0], LangChainTracer)
    assert first[0].project_name == "my-project"
    assert first[0] is not second[0]


def test_prod_masks_inputs_and_outputs(fake_client: type[FakeClient]) -> None:
    Tracing().configure(_settings(APP_ENV="prod", LANGSMITH_TRACING=True, LANGSMITH_API_KEY="k"))

    [client] = fake_client.instances
    assert (client.kwargs["hide_inputs"], client.kwargs["hide_outputs"]) == (True, True)


def test_shutdown_flushes_pending_traces(fake_client: type[FakeClient]) -> None:
    tracing = Tracing()
    tracing.configure(_settings(LANGSMITH_TRACING=True, LANGSMITH_API_KEY="k"))

    tracing.shutdown()

    assert fake_client.instances[0].flushed is True
