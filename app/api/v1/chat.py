"""물어보기(Chat) — 질문 하나를 받아 같은 요청에서 SSE로 답한다.

검증·데이터 적재(`ChatService.prepare`)는 스트림 전에 끝나므로 404/400/422/503은 일반 JSON 응답이다.
세션은 `scope="function"`이라 스트림이 시작되기 전에 닫힌다.
"""

from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.api import sse
from app.api.deps import AuthenticatedUserIdDep, ChatServiceDep
from app.schemas.chat import ChatMessageRequest, ChatStreamEvent

router = APIRouter(prefix="/chat", tags=["chat"])


@router.post(
    "/messages",
    summary="질문하고 답변 받기 (SSE)",
    description=(
        "운영 값 조회·배치 비교·통계·전문 지식(KGMP) 질문에 답한다. 대화 맥락은 서버에 저장하지 "
        "않는다 — 이전 응답의 `done.context`를 다음 요청의 `context`로 보낸다."
    ),
    responses=sse.response_doc(
        "SSE. `event: <type>` + `data: <ChatStreamEvent JSON>`. "
        "`status`(조회 진행) · `delta`(답변 조각, 순서대로 이어 붙인다)가 오고, "
        "마지막은 `done`(답 전체·출처·데이터 상태·다음 context) 또는 `error` 한 건. "
        "`[DONE]` 줄은 없다."
    ),
)
async def post_message(
    request: ChatMessageRequest,
    service: ChatServiceDep,
    authenticated_user_id: AuthenticatedUserIdDep,
) -> StreamingResponse:
    prepared = await service.prepare(
        request, service.resolve_end_user(authenticated_user_id, request)
    )
    return sse.sse_response(_lines(service.stream(prepared)))


async def _lines(events: AsyncIterator[ChatStreamEvent]) -> AsyncIterator[str]:
    async for event in events:
        yield sse.event(event.type, event)
