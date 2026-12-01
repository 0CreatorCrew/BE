from collections.abc import AsyncIterator

from fastapi import APIRouter, status
from fastapi.responses import StreamingResponse

from app.api.deps import AgentServiceDep, AuthenticatedUserIdDep
from app.schemas.agent import AgentsInfoResponse, ChatMessage, StreamEvent, StreamInput, UserInput

router = APIRouter(prefix="/agents", tags=["agents"])

_SSE_RESPONSE = {
    status.HTTP_200_OK: {
        "description": "SSE. 각 줄은 `data: <StreamEvent JSON>`, 마지막은 `data: [DONE]`",
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


@router.get("", summary="사용 가능한 에이전트/모델 목록")
async def list_agents(service: AgentServiceDep) -> AgentsInfoResponse:
    return service.list_agents()


@router.post("/{agent_id}/invoke", summary="에이전트 실행 후 최종 메시지 반환")
async def invoke(
    agent_id: str,
    user_input: UserInput,
    service: AgentServiceDep,
    authenticated_user_id: AuthenticatedUserIdDep,
) -> ChatMessage:
    end_user = service.resolve_end_user(authenticated_user_id, user_input)
    return await service.invoke(agent_id, user_input, end_user)


@router.post(
    "/{agent_id}/stream",
    summary="에이전트 응답을 SSE로 스트리밍",
    response_class=StreamingResponse,
    responses=_SSE_RESPONSE,
)
async def stream(
    agent_id: str,
    user_input: StreamInput,
    service: AgentServiceDep,
    authenticated_user_id: AuthenticatedUserIdDep,
) -> StreamingResponse:
    end_user = service.resolve_end_user(authenticated_user_id, user_input)
    events = await service.stream(agent_id, user_input, end_user)
    return StreamingResponse(_to_sse(events), media_type="text/event-stream")


async def _to_sse(events: AsyncIterator[StreamEvent]) -> AsyncIterator[str]:
    async for event in events:
        yield f"data: {event.model_dump_json()}\n\n"
    yield "data: [DONE]\n\n"
