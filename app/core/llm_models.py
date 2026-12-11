"""LLM 모델 이름·작업·등급. config.py와 llm.py가 함께 쓰므로 순환 import를 피하려고 분리한다.

모델은 서버가 정한다. LLM을 부르는 곳마다 작업(`ModelTask`)이 있고,
작업은 등급(`ModelTier`)에 묶인다.
등급별 모델·reasoning effort는 설정(`MODEL_*`)이 정한다 → `Settings.model_routes`.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class OpenAIModelName(StrEnum):
    """https://developers.openai.com/api/docs/models"""

    GPT_6_LUNA = "gpt-6-luna"
    GPT_61_TERRA = "gpt-6.1-terra"


# 프로바이더 추가 시 `type AllModelEnum = OpenAIModelName | AnthropicModelName` 형태로 확장
type AllModelEnum = OpenAIModelName

# 허용 모델이 모두 받는 값만 둔다 (`minimal`은 두 모델 모두 400 invalid_request_error).
type ReasoningEffort = Literal["none", "low", "medium", "high"]


class ModelTask(StrEnum):
    """LLM을 부르는 곳. 값은 LangSmith tag(`task:<값>`)와 실행 로그의 `tasks` 키가 된다."""

    CHAT_UNDERSTAND = "chat.understand"
    CHAT_AGENT = "chat.agent"
    CHAT_RESPOND = "chat.respond"
    CHAT_COMPACT = "chat.compact"
    RCA_HYPOTHESIZE = "rca.hypothesize"
    RCA_FIVE_WHY_INVESTIGATE = "rca.five_why.investigate"
    RCA_FIVE_WHY_CONCLUDE = "rca.five_why.conclude"
    RCA_CONSOLIDATE = "rca.consolidate"
    RCA_PRIORITIZE = "rca.prioritize"
    RCA_DRAFT = "rca.draft"
    CAPA_WRITE_RESEARCH = "capa.write.research"
    CAPA_WRITE_DRAFT = "capa.write.draft"


class ModelTier(StrEnum):
    """작업 등급. 네 기준(난이도·응답 속도·도구 호출 정확도·비용) 중 무엇을 우선하는지."""

    LIGHT = "light"  # 분류·요약 — 속도·비용 우선
    STANDARD = "standard"  # 답 작성·일반 구조화
    TOOL = "tool"  # 툴 루프·근거 인용 — 도구 호출 정확도 우선
    HEAVY = "heavy"  # 가설·판정·보고서 — 품질 우선


TASK_TIERS: dict[ModelTask, ModelTier] = {
    ModelTask.CHAT_UNDERSTAND: ModelTier.LIGHT,
    ModelTask.CHAT_COMPACT: ModelTier.LIGHT,
    ModelTask.CHAT_RESPOND: ModelTier.STANDARD,
    ModelTask.RCA_CONSOLIDATE: ModelTier.STANDARD,
    ModelTask.CHAT_AGENT: ModelTier.TOOL,
    ModelTask.RCA_FIVE_WHY_INVESTIGATE: ModelTier.TOOL,
    ModelTask.RCA_FIVE_WHY_CONCLUDE: ModelTier.TOOL,
    ModelTask.CAPA_WRITE_RESEARCH: ModelTier.TOOL,
    ModelTask.CAPA_WRITE_DRAFT: ModelTier.TOOL,
    ModelTask.RCA_HYPOTHESIZE: ModelTier.HEAVY,
    ModelTask.RCA_PRIORITIZE: ModelTier.HEAVY,
    ModelTask.RCA_DRAFT: ModelTier.HEAVY,
}


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """모델 프로필. `get_model()`의 캐시 키라 hashable이어야 한다."""

    model: AllModelEnum
    reasoning_effort: ReasoningEffort | None = None

    def to_config(self) -> dict[str, str | None]:
        """RunnableConfig.configurable에 넣는 JSON 값."""
        return {"model": str(self.model), "reasoning_effort": self.reasoning_effort}

    @classmethod
    def from_config(cls, value: dict[str, str | None]) -> "ModelSpec":
        effort = value.get("reasoning_effort")
        return cls(model=OpenAIModelName(value["model"]), reasoning_effort=effort)  # type: ignore[arg-type]


class ModelPrice(BaseModel):
    """USD / 1M 토큰. 캐시 입력 단가를 모르면 입력 단가로 계산한다."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cached_input: float | None = Field(default=None, ge=0)
