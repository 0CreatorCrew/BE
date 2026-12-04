"""물어보기(Chat) — 질문 하나를 Chat Agent로 답하고 진행·답변을 이벤트로 내보낸다.

```
prepare(request)  [요청 세션] 에이전트·모델 검증 → 세션 읽기(checkpointer)
                              → 질문의 배치 후보 + 관심 배치 → build_batch_contexts (제품·공정별)
stream(prepared)  [요청 세션 없음] AgentService.stream_state("chat", thread_id)
                              → status · delta · done | error
```
- 데이터 적재는 스트림 전에 끝난다. 스트림 동안 요청 DB 세션·트랜잭션을 붙잡지 않는다
  (라우터가 `scope="function"` 세션을 쓴다). 세션 저장은 checkpointer가 자기 풀로 한다.
- 대화 맥락(focus·관심 배치·대화·요약)은 서버가 `thread_id` 단위로 관리한다.
- 질문에 배치가 없고 세션에도 관심 배치가 없으면 배치 데이터를 적재하지 않는다 (지식 질문).
- 이 모듈은 SSE를 모른다. `ChatStreamEvent`만 내보내고 직렬화는 api 레이어(`app.api.sse`)가 한다.
"""

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass

from app.agents.chat.nodes import MAX_TOOL_CALLS_KEY
from app.agents.chat.state import CONTEXTS_KEY
from app.agents.progress import ANSWER_DELTA_TYPE, CUSTOM_TYPE
from app.core.config import Settings
from app.schemas.agent import EndUser
from app.schemas.chat import (
    MAX_CONTEXT_BATCHES,
    ChatDelta,
    ChatDone,
    ChatError,
    ChatMessageRequest,
    ChatResult,
    ChatSessionMemory,
    ChatStatus,
    ChatStreamEvent,
)
from app.services.agent_service import AgentService, PreparedRun
from app.services.investigation_context_service import InvestigationContextService

logger = logging.getLogger(__name__)

AGENT_ID = "chat"
ERROR_MESSAGE = "답변을 만드는 중 오류가 났습니다. 잠시 후 다시 시도해 주세요."

# 배치 번호 후보: 'Batch 851', '851번', 'X01' 같은 토큰. 단위가 붙은 수(10개, 97%, 2021년)는 뺀다.
# 후보는 DB에서 존재 여부만 확인하는 데 쓰고, 실제 대상은 LLM(understand)이 정한다.
_BATCH_CANDIDATE = re.compile(
    r"(?<![A-Za-z0-9.])(?:batch\s*)?(?P<no>[A-Za-z]{1,3}-?\d{1,6}|\d{2,6})"
    r"(?![\d.])(?!\s*(?:%|개|년|월|일|시|분|초|회|kN|mm|rpm|정|kg))",
    re.IGNORECASE,
)


def extract_batch_candidates(message: str, session_batches: Iterable[str] = ()) -> list[str]:
    """질문의 배치 번호 후보(최대 MAX_CONTEXT_BATCHES개) + 세션의 관심 배치. 순서 유지."""
    found = list(dict.fromkeys(m["no"] for m in _BATCH_CANDIDATE.finditer(message)))
    return list(dict.fromkeys([*found[:MAX_CONTEXT_BATCHES], *session_batches]))


@dataclass
class PreparedChat:
    run: PreparedRun
    thread_id: str


class ChatService:
    def __init__(
        self,
        context_service: InvestigationContextService,
        agent_service: AgentService,
        settings: Settings,
    ) -> None:
        self._context_service = context_service
        self._agent_service = agent_service
        self._settings = settings

    @staticmethod
    def resolve_end_user(authenticated_user_id: str | None, request: ChatMessageRequest) -> EndUser:
        return AgentService.end_user_from(authenticated_user_id, request.user_id)

    async def prepare(self, request: ChatMessageRequest, end_user: EndUser) -> PreparedChat:
        """스트림 전에 끝낼 일: 검증(404/400/503) → 세션 읽기 → 배치 데이터 적재 → 실행 구성."""
        self._agent_service.check_runnable(AGENT_ID, request.model)
        thread_id = request.thread_id or str(uuid.uuid4())
        state = await self._agent_service.get_state(AGENT_ID, thread_id)
        session = ChatSessionMemory.model_validate(state.get("session") or {})
        data = await self._context_service.build_batch_contexts(
            extract_batch_candidates(request.message, session.interest_batch_nos()),
            process_name=session.focus.process_name if session.focus else None,
            max_batches=self._settings.CHAT_MAX_REFERENCE_BATCHES,
        )
        run = self._agent_service.prepare_state(
            AGENT_ID,
            {
                "question": request.message,
                CONTEXTS_KEY: data.contexts,
                "missing_batch_nos": data.missing_batch_nos,
                "excluded_batches": data.excluded_batches,
                "tool_calls_used": 0,
            },
            end_user=end_user,
            model=request.model,
            agent_config={MAX_TOOL_CALLS_KEY: self._settings.CHAT_MAX_TOOL_CALLS},
            thread_id=thread_id,
        )
        return PreparedChat(run=run, thread_id=thread_id)

    async def stream(self, prepared: PreparedChat) -> AsyncIterator[ChatStreamEvent]:
        """status·delta를 순서대로, 마지막은 done 또는 error 한 건."""
        run_id = str(prepared.run.run_id)
        try:
            result: ChatResult | None = None
            async for item in self._agent_service.stream_state(prepared.run):
                if item.kind == "token":
                    yield ChatStreamEvent(type="delta", content=ChatDelta(text=item.data))
                elif item.kind == "custom":
                    event = _custom_event(item.data)
                    if event is not None:
                        yield event
                else:
                    result = item.data.get("result")
            if result is None:
                raise RuntimeError("chat graph finished without result")
            done = ChatDone(**result.model_dump(), run_id=run_id, thread_id=prepared.thread_id)
            yield ChatStreamEvent(type="done", content=done)
        except (asyncio.CancelledError, GeneratorExit):
            raise  # 클라이언트가 연결을 끊음 — 보낼 곳이 없다
        except Exception:
            logger.exception("chat stream failed")
            yield ChatStreamEvent(
                type="error", content=ChatError(message=ERROR_MESSAGE, run_id=run_id)
            )


def _custom_event(data: dict) -> ChatStreamEvent | None:
    if data.get("type") == CUSTOM_TYPE:
        return ChatStreamEvent(
            type="status",
            content=ChatStatus(stage=data["stage"], text=data["text"], data=data.get("data", {})),
        )
    if data.get("type") == ANSWER_DELTA_TYPE:
        return ChatStreamEvent(type="delta", content=ChatDelta(text=data["text"]))
    return None
