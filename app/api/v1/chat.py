"""물어보기(Chat) — 대화(thread)를 만들고, 그 대화에 질문하면 같은 요청에서 SSE로 답한다.

| Method | Path | 설명 |
|---|---|---|
| POST | `/chat/threads` | 대화 만들기 (201) |
| GET | `/chat/threads/{thread_id}` | 대화 다시 열기: 최근 대화·세션(지금 대상·관심 배치) |
| POST | `/chat/threads/{thread_id}/messages` | 질문 → SSE `status`·`delta` … `done` / `error` |

- 대화 맥락(대화·요약·관심 배치·지금 대상)은 서버가 `thread_id` 단위로 관리한다.
- 검증·데이터 적재(`ChatService.prepare`)는 스트림 전에 끝나므로 404/400/409/422/503은 일반 JSON
  응답이다. 세션은 `scope="function"`이라 스트림이 시작되기 전에 닫힌다.
- 답을 받은 뒤 연결을 닫아도 그 턴은 서버에서 끝까지 저장된다.
"""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status
from fastapi.responses import StreamingResponse

from app.api import sse
from app.api.deps import AuthenticatedUserIdDep, ChatServiceDep
from app.schemas.chat import (
    ChatMessageRequest,
    ChatStreamEvent,
    ChatThreadCreate,
    ChatThreadDetail,
    ChatThreadResponse,
)

router = APIRouter(prefix="/chat", tags=["chat"])

_NOT_FOUND = {status.HTTP_404_NOT_FOUND: {"description": "없는 대화이거나 다른 사용자의 대화"}}


@router.post(
    "/threads",
    status_code=status.HTTP_201_CREATED,
    summary="대화 만들기",
    description="질문을 보낼 대화를 만든다. 제목을 주지 않으면 첫 질문으로 정한다.",
)
async def create_thread(
    request: ChatThreadCreate,
    service: ChatServiceDep,
    authenticated_user_id: AuthenticatedUserIdDep,
) -> ChatThreadResponse:
    end_user = service.resolve_end_user(authenticated_user_id, request.user_id)
    return await service.create_thread(request, end_user)


@router.get(
    "/threads/{thread_id}",
    summary="대화 다시 열기",
    description=(
        "새로고침·재접속 뒤 화면을 다시 그릴 때 쓴다. 요약되지 않은 최근 대화, "
        "지금 대상(focus)·관심 배치, 이전 대화가 요약됐는지, 지금 답을 만드는 중인지."
    ),
    responses=_NOT_FOUND,
)
async def get_thread(
    thread_id: UUID,
    service: ChatServiceDep,
    authenticated_user_id: AuthenticatedUserIdDep,
    user_id: Annotated[
        str | None, Query(max_length=100, description="대화를 만든 사용자 (인증 전)")
    ] = None,
) -> ChatThreadDetail:
    return await service.get_thread(
        thread_id, service.resolve_end_user(authenticated_user_id, user_id)
    )


@router.post(
    "/threads/{thread_id}/messages",
    summary="질문하고 답변 받기 (SSE)",
    description=(
        "운영 값 조회·배치 비교·통계·전문 지식(KGMP) 질문에 답한다. "
        "같은 대화의 이전 질문·관심 배치에 이어서 답하고, "
        "대화가 길어지면 서버가 이전 대화를 요약해 둔다. "
        "한 대화에는 질문을 하나씩 보낸다 (앞 질문의 답을 만드는 중이면 409)."
    ),
    responses={
        **sse.response_doc(
            "SSE. `event: <type>` + `data: <ChatStreamEvent JSON>`. "
            "`status`(조회 진행) · `delta`(답변 조각, 순서대로 이어 붙인다)가 오고, "
            "마지막은 `done`(답 전체·출처·데이터 상태·세션) 또는 `error` 한 건. "
            "`[DONE]` 줄은 없다."
        ),
        **_NOT_FOUND,
        status.HTTP_409_CONFLICT: {"description": "이 대화의 앞 질문에 아직 답하는 중"},
    },
)
async def post_message(
    thread_id: UUID,
    request: ChatMessageRequest,
    service: ChatServiceDep,
    authenticated_user_id: AuthenticatedUserIdDep,
) -> StreamingResponse:
    end_user = service.resolve_end_user(authenticated_user_id, request.user_id)
    prepared = await service.prepare(thread_id, request, end_user)
    return sse.sse_response(_lines(service.stream(prepared)))


async def _lines(events: AsyncIterator[ChatStreamEvent]) -> AsyncIterator[str]:
    async for event in events:
        yield sse.event(event.type, event)
