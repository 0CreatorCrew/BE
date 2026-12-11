"""작업별 모델 선택 — LLM을 부르는 노드의 공용 진입점.

`AgentService`가 `configurable["models"]`에 작업 → 모델 프로필 표(`Settings.model_routes`)를 넣는다.
노드는 `task_model`로 그 작업의 모델을 얻고, `task_config`로 호출에 `task:<작업>` tag를 붙인다
(LangSmith 필터, `AgentRunLogger`의 작업별 집계).

표가 없으면(테스트·직접 실행) `configurable["model"]`의 기본 프로필을 쓴다.
"""

from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs

from app.core.llm_models import ModelSpec, ModelTask

MODELS_KEY = "models"
"""configurable 키. {작업: ModelSpec.to_config()} — JSON 값만 둔다 (checkpoint 메타데이터)."""

TASK_TAG_PREFIX = "task:"

type ModelFactory = Callable[[ModelSpec], BaseChatModel]


def task_spec(config: RunnableConfig, task: ModelTask) -> ModelSpec:
    configurable: dict[str, Any] = config.get("configurable") or {}
    route = (configurable.get(MODELS_KEY) or {}).get(str(task))
    if route:
        return ModelSpec.from_config(route)
    return ModelSpec(configurable["model"])


def task_model(factory: ModelFactory, config: RunnableConfig, task: ModelTask) -> BaseChatModel:
    return factory(task_spec(config, task))


def task_config(config: RunnableConfig, task: ModelTask, *tags: str) -> RunnableConfig:
    """`task:<작업>`(과 추가 tag)를 붙인 호출 config."""
    return merge_configs(config, {"tags": [f"{TASK_TAG_PREFIX}{task}", *tags]})


def task_of(tags: list[str] | None) -> str | None:
    """콜백이 받은 tag에서 작업 이름. 없으면 None."""
    for tag in tags or ():
        if tag.startswith(TASK_TAG_PREFIX):
            return tag.removeprefix(TASK_TAG_PREFIX)
    return None
