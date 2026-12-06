"""CAPA 에이전트 등록과 설정."""

import pytest
from pydantic import ValidationError

from app.agents.registry import agent_registry
from app.core.config import Settings
from app.core.exceptions import AgentNotFoundError


def test_capa_is_registered_but_hidden_from_the_chat_api() -> None:
    ids = {agent_id for agent_id, _ in agent_registry.items()}
    assert {"rca", "capa", "chat"} <= ids
    # 입력 state를 서비스가 만들어야 해서 /agents/*로는 열지 않는다
    assert "capa" not in {agent_id for agent_id, _ in agent_registry.items(chat_only=True)}
    with pytest.raises(AgentNotFoundError):
        agent_registry.get_chat("capa")
    assert agent_registry.get("capa") is not None


def test_capa_runs_without_a_checkpointer() -> None:
    # 한 번에 끝까지 도는 실행이라 메모리를 붙이지 않는다 (큰 입력 state가 쌓이지 않게)
    agent = dict(agent_registry.items())["capa"]
    assert agent.uses_memory is False
    assert agent_registry.get("capa").checkpointer is None


def test_capa_settings_defaults_and_bounds() -> None:
    settings = Settings(_env_file=None)
    assert settings.CAPA_MAX_TOOL_CALLS_PER_ACTION == 6
    assert settings.CAPA_MAX_CONCURRENCY == 3
    for bad in ({"CAPA_MAX_TOOL_CALLS_PER_ACTION": 0}, {"CAPA_MAX_CONCURRENCY": 9}):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **bad)
