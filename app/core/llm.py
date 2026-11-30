from functools import cache

from langchain_openai import ChatOpenAI

from app.core.config import get_settings
from app.core.exceptions import ModelNotAvailableError
from app.core.llm_models import AllModelEnum, OpenAIModelName

type ModelT = ChatOpenAI


@cache
def get_model(model_name: AllModelEnum, /) -> ModelT:
    """LangChain chat model 생성. 에이전트는 모델을 직접 만들지 않고 이 함수를 쓴다."""
    settings = get_settings()
    if model_name not in settings.available_models:
        raise ModelNotAvailableError(model_name)

    if model_name in OpenAIModelName:
        # pydantic-settings는 .env 값을 os.environ에 넣지 않으므로 키를 명시적으로 넘긴다.
        return ChatOpenAI(model=model_name.value, api_key=settings.OPENAI_API_KEY, streaming=True)

    raise ModelNotAvailableError(model_name)
