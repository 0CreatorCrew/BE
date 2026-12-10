from functools import cache

from langchain_openai import ChatOpenAI

from app.core.config import get_settings
from app.core.exceptions import ModelNotAvailableError
from app.core.llm_models import AllModelEnum, ModelSpec, OpenAIModelName

type ModelT = ChatOpenAI


def get_model(spec: ModelSpec | AllModelEnum, /) -> ModelT:
    """LangChain chat model 생성. 에이전트는 모델을 직접 만들지 않고 이 함수를 쓴다.

    작업별 모델은 `ModelSpec`(모델 + reasoning effort)으로, 모델 이름만 주면 기본 프로필이다.
    """
    if not isinstance(spec, ModelSpec):
        spec = ModelSpec(spec)
    return _build(spec)


@cache
def _build(spec: ModelSpec) -> ModelT:
    settings = get_settings()
    if spec.model not in settings.available_models:
        raise ModelNotAvailableError(spec.model)

    if spec.model in OpenAIModelName:
        # pydantic-settings는 .env 값을 os.environ에 넣지 않으므로 키를 명시적으로 넘긴다.
        options = {"reasoning_effort": spec.reasoning_effort} if spec.reasoning_effort else {}
        return ChatOpenAI(
            model=spec.model.value,
            api_key=settings.OPENAI_API_KEY,
            streaming=True,
            max_retries=settings.LLM_MAX_RETRIES,
            **options,
        )

    raise ModelNotAvailableError(spec.model)
