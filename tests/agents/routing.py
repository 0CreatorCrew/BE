"""작업별 모델 선택 검사 도구 — 노드가 자기 작업의 모델을 요청하고 `task:` tag를 붙이는지.

작업마다 서로 다른 프로필(모델 2개 × reasoning effort 6개 = 12개)을
`configurable["models"]`에 넣는다.
factory가 받은 프로필로 노드가 어느 작업의 모델을 찾았는지 알 수 있다.
"""

from itertools import product
from typing import Any

from langchain_core.callbacks import AsyncCallbackHandler

from app.agents.model_routing import MODELS_KEY, task_of
from app.core.llm_models import ModelSpec, ModelTask, OpenAIModelName

_EFFORTS = (None, "none", "minimal", "low", "medium", "high")

ROUTES: dict[ModelTask, ModelSpec] = dict(
    zip(
        ModelTask,
        (ModelSpec(m, e) for m, e in product(OpenAIModelName, _EFFORTS)),  # type: ignore[arg-type]
        strict=True,
    )
)
_TASK_OF_SPEC = {spec: task for task, spec in ROUTES.items()}


class _TaskTags(AsyncCallbackHandler):
    def __init__(self) -> None:
        self.tasks: set[str] = set()

    async def on_chain_start(self, serialized: Any, inputs: Any, **kwargs: Any) -> None:
        if task := task_of(kwargs.get("tags")):
            self.tasks.add(task)

    async def on_chat_model_start(self, serialized: Any, messages: Any, **kwargs: Any) -> None:
        if task := task_of(kwargs.get("tags")):
            self.tasks.add(task)


class RoutingProbe:
    """대본 모델을 감싸는 factory + tag 기록 콜백."""

    def __init__(self, model: Any) -> None:
        self.model = model
        self.requested: set[ModelTask] = set()
        self._tags = _TaskTags()

    def factory(self, spec: ModelSpec) -> Any:
        self.requested.add(_TASK_OF_SPEC[spec])
        return self.model

    def config(self, **configurable: Any) -> dict[str, Any]:
        models = {str(task): spec.to_config() for task, spec in ROUTES.items()}
        return {
            "configurable": {"model": "fake", MODELS_KEY: models, **configurable},
            "callbacks": [self._tags],
        }

    @property
    def tagged(self) -> set[str]:
        return self._tags.tasks
