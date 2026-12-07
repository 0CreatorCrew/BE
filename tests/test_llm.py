from collections.abc import Iterator

import pytest
from langchain_openai import ChatOpenAI

from app.core import config, llm
from app.core.config import Settings
from app.core.exceptions import ModelNotAvailableError
from app.core.llm_models import OpenAIModelName


@pytest.fixture
def use_settings() -> Iterator[None]:
    llm.get_model.cache_clear()
    yield
    llm.get_model.cache_clear()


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
