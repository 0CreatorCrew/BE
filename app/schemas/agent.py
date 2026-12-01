from typing import Any, Literal, NotRequired

from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from app.core.llm_models import OpenAIModelName


class AgentInfo(BaseModel):
    key: str = Field(examples=["chatbot"])
    description: str = Field(examples=["A simple chatbot."])


class AgentsInfoResponse(BaseModel):
    agents: list[AgentInfo]
    models: list[OpenAIModelName] = Field(description="현재 사용 가능한 LLM (API 키가 설정된 것만)")
    default_model: OpenAIModelName


class UserInput(BaseModel):
    message: str = Field(examples=["What is the weather in Tokyo?"])
    model: OpenAIModelName | None = Field(
        default=None, description="사용할 LLM. 없으면 서버의 DEFAULT_MODEL"
    )
    thread_id: str | None = Field(
        default=None, description="멀티턴 대화를 이어가기 위한 thread ID. 없으면 새로 생성"
    )
    user_id: str | None = Field(
        default=None,
        description=(
            "서비스 사용자(End-User) 내부 ID. 트레이싱·장기 메모리에서 사용자를 구분한다. "
            "인증이 붙으면 무시되고 토큰의 사용자 ID가 쓰인다. 이메일·이름 등 개인정보 금지"
        ),
    )
    agent_config: dict[str, Any] = Field(
        default_factory=dict,
        description="에이전트에 그대로 전달할 추가 설정 (thread_id, user_id, model 키는 예약됨)",
    )


class EndUser(BaseModel):
    """실행을 요청한 서비스 사용자. source로 ID의 신뢰도를 구분한다."""

    id: str
    source: Literal["auth", "client", "anonymous"]


class StreamInput(UserInput):
    stream_tokens: bool = Field(default=True, description="LLM 토큰 단위 스트리밍 여부")


class ToolCall(TypedDict):
    name: str
    args: dict[str, Any]
    id: str | None
    type: NotRequired[Literal["tool_call"]]


class ChatMessage(BaseModel):
    type: Literal["human", "ai", "tool", "custom"]
    content: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    run_id: str | None = None
    thread_id: str | None = None
    response_metadata: dict[str, Any] = Field(default_factory=dict)
    custom_data: dict[str, Any] = Field(default_factory=dict)


class StreamEvent(BaseModel):
    """SSE `data:` 한 줄에 해당하는 이벤트."""

    type: Literal["message", "token", "error"]
    content: ChatMessage | str
