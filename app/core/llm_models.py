"""LLM 모델 이름 enum. config.py와 llm.py가 함께 쓰므로 순환 import를 피하려고 분리한다."""

from enum import StrEnum


class OpenAIModelName(StrEnum):
    """https://developers.openai.com/api/docs/models"""

    GPT_6_LUNA = "gpt-6-luna"
    GPT_61_TERRA = "gpt-6.1-terra"


# 프로바이더 추가 시 `type AllModelEnum = OpenAIModelName | AnthropicModelName` 형태로 확장
type AllModelEnum = OpenAIModelName
