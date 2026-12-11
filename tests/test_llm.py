from collections.abc import Iterator

import pytest
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from app.core import config, llm
from app.core.config import Settings
from app.core.exceptions import ModelNotAvailableError
from app.core.llm_models import (
    TASK_TIERS,
    ModelSpec,
    ModelTask,
    ModelTier,
    OpenAIModelName,
)

LUNA, TERRA = OpenAIModelName.GPT_6_LUNA, OpenAIModelName.GPT_61_TERRA


@pytest.fixture
def use_settings() -> Iterator[None]:
    llm._build.cache_clear()
    yield
    llm._build.cache_clear()


def _settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_get_model_without_api_key_raises(
    monkeypatch: pytest.MonkeyPatch, use_settings: None
) -> None:
    monkeypatch.setattr(llm, "get_settings", lambda: Settings(OPENAI_API_KEY=None))

    with pytest.raises(ModelNotAvailableError):
        llm.get_model(OpenAIModelName.GPT_6_LUNA)


def test_get_model_with_api_key_returns_chat_openai(
    monkeypatch: pytest.MonkeyPatch, use_settings: None
) -> None:
    monkeypatch.setattr(llm, "get_settings", lambda: Settings(OPENAI_API_KEY="sk-test"))

    model = llm.get_model(OpenAIModelName.GPT_6_LUNA)

    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "gpt-6-luna"


def test_empty_env_value_is_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "")

    assert config.Settings(_env_file=None).available_models == set()


# ── 작업별 모델 ─────────────────────────────────────────────────────────────


def test_every_task_has_a_tier() -> None:
    assert set(TASK_TIERS) == set(ModelTask)


def test_empty_tier_settings_route_every_task_to_default_model() -> None:
    routes = _settings(DEFAULT_MODEL=TERRA).model_routes

    assert set(routes) == set(ModelTask)
    assert set(routes.values()) == {ModelSpec(TERRA)}


def test_tier_settings_route_tasks_of_that_tier() -> None:
    settings = _settings(
        MODEL_LIGHT="gpt-6-luna",
        MODEL_LIGHT_REASONING_EFFORT="low",
        MODEL_HEAVY="gpt-6.1-terra",
        MODEL_HEAVY_REASONING_EFFORT="high",
    )
    routes = settings.model_routes

    for task, tier in TASK_TIERS.items():
        expected = {
            ModelTier.LIGHT: ModelSpec(LUNA, "low"),
            ModelTier.HEAVY: ModelSpec(TERRA, "high"),
        }.get(tier, ModelSpec(LUNA))
        assert routes[task] == expected, task


def test_task_override_changes_model_and_keeps_tier_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODEL_TASK_OVERRIDES", '{"rca.five_why.conclude": "gpt-6-luna"}')
    settings = _settings(MODEL_TOOL="gpt-6.1-terra", MODEL_TOOL_REASONING_EFFORT="medium")

    assert settings.model_routes[ModelTask.RCA_FIVE_WHY_CONCLUDE] == ModelSpec(LUNA, "medium")
    assert settings.model_routes[ModelTask.RCA_FIVE_WHY_INVESTIGATE] == ModelSpec(TERRA, "medium")


@pytest.mark.parametrize(
    "values",
    [
        {"MODEL_LIGHT": "gpt-unknown"},
        {"MODEL_TASK_OVERRIDES": '{"rca.unknown": "gpt-6-luna"}'},
        {"MODEL_TASK_OVERRIDES": '{"chat.respond": "gpt-unknown"}'},
        {"MODEL_HEAVY_REASONING_EFFORT": "extreme"},
        # 모델이 받지 않는 값 (OpenAI 400). 실행 중이 아니라 기동할 때 걸러야 한다.
        {"MODEL_LIGHT_REASONING_EFFORT": "minimal"},
        {"MODEL_PRICING": '{"gpt-6-luna": {"input": -1, "output": 0.5}}'},
    ],
)
def test_invalid_model_settings_fail_at_startup(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str]
) -> None:
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(ValidationError):
        _settings()


def test_routing_to_a_model_without_api_key_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 키가 있는 프로바이더가 OpenAI의 일부 모델만 허용하는 상황을 흉내 낸다.
    monkeypatch.setattr(Settings, "available_models", property(lambda self: {LUNA}))

    with pytest.raises(ValidationError, match="gpt-6.1-terra"):
        _settings(OPENAI_API_KEY="sk-test", MODEL_HEAVY="gpt-6.1-terra")
    assert _settings(OPENAI_API_KEY="sk-test", MODEL_HEAVY="gpt-6-luna")


def test_model_pricing_parses_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "MODEL_PRICING", '{"gpt-6-luna": {"input": 0.1, "output": 0.5, "cached_input": 0.01}}'
    )
    pricing = _settings().MODEL_PRICING

    assert pricing[LUNA].input == 0.1
    assert pricing[LUNA].cached_input == 0.01


def test_get_model_passes_reasoning_effort_and_retries(
    monkeypatch: pytest.MonkeyPatch, use_settings: None
) -> None:
    monkeypatch.setattr(
        llm, "get_settings", lambda: _settings(OPENAI_API_KEY="sk-test", LLM_MAX_RETRIES=5)
    )

    model = llm.get_model(ModelSpec(TERRA, "low"))

    assert model.model_name == "gpt-6.1-terra"
    assert model.reasoning_effort == "low"
    assert model.max_retries == 5


def test_get_model_caches_per_spec(monkeypatch: pytest.MonkeyPatch, use_settings: None) -> None:
    monkeypatch.setattr(llm, "get_settings", lambda: _settings(OPENAI_API_KEY="sk-test"))

    assert llm.get_model(LUNA) is llm.get_model(ModelSpec(LUNA))
    assert llm.get_model(ModelSpec(LUNA, "low")) is llm.get_model(ModelSpec(LUNA, "low"))
    assert llm.get_model(ModelSpec(LUNA, "low")) is not llm.get_model(ModelSpec(LUNA, "high"))


def test_model_spec_round_trips_through_config() -> None:
    spec = ModelSpec(TERRA, "high")

    assert ModelSpec.from_config(spec.to_config()) == spec
    assert ModelSpec.from_config(ModelSpec(LUNA).to_config()) == ModelSpec(LUNA)
