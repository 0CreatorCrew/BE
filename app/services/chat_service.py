"""물어보기(Chat) — 질문 하나를 Chat Agent로 답하고 진행·답변을 이벤트로 내보낸다.

```
create_thread     [요청 세션] chat_thread 행 (소유자 = 요청 사용자)
get_thread        [요청 세션] 소유 확인 → checkpointer의 최근 대화·세션 (다시 열기)
prepare(thread_id, request)
                  [요청 세션] 에이전트·모델 검증 → 소유 확인(404) → 대화 차지(진행 중이면 409)
                              → 세션 읽기(checkpointer) → 질문의 배치 후보 + 관심 배치
                              → build_batch_contexts (제품·공정별) → 최근 질문 일시·제목
                              → 턴 태스크 시작
턴 태스크         [요청 세션 없음] AgentService.stream_state("chat", thread_id, durability=exit)
                              → 큐에 status · delta · done | error → (done 뒤) 압축·저장
stream(prepared)  큐를 읽어 내보낸다 (done 또는 error에서 끝)
```
- 데이터 적재는 스트림 전에 끝난다. 스트림 동안 요청 DB 세션·트랜잭션을 붙잡지 않는다
  (라우터가 `scope="function"` 세션을 쓴다). 세션 저장은 checkpointer가 자기 풀로 한다.
- 대화 맥락(focus·관심 배치·대화·요약)은 서버가 `thread_id` 단위로 관리한다.
- **턴은 연결과 분리된 태스크로 돈다.** `done`은 답이 나오자마자(finalize 직후) 보내고, 압축·저장은
  그 뒤에 이어진다. `durability="exit"`라 턴이 중간에 취소되면 그 턴 전체가 저장되지 않으므로,
  `done`을 받고 연결을 닫는 클라이언트가 턴을 잃지 않게 한다.
- 한 대화에 질문은 하나씩: 답을 만드는 중이면 409, 답을 보낸 뒤 압축 중이면 끝날 때까지 기다린다.
  워커 프로세스 안에서만 막는다 (워커가 여럿이면 같은 대화의 동시 질문을 막지 못한다).
- 질문에 배치가 없고 세션에도 관심 배치가 없으면 배치 데이터를 적재하지 않는다 (지식 질문).
- 이 모듈은 SSE를 모른다. `ChatStreamEvent`만 내보내고 직렬화는 api 레이어(`app.api.sse`)가 한다.
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Coroutine, Iterable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.messages import AnyMessage, HumanMessage

from app.agents.chat.nodes import (
    MAX_TOOL_CALLS_KEY,
    MEMORY_KEEP_TURNS_KEY,
    MEMORY_MAX_TOKENS_KEY,
    turn_input,
)
from app.agents.progress import ANSWER_DELTA_TYPE, CUSTOM_TYPE
from app.core.config import Settings
from app.core.exceptions import ChatThreadBusyError, ChatThreadNotFoundError
from app.models import ChatThread
from app.repositories.chat_thread_repository import ChatThreadRepository
from app.repositories.incident_repository import IncidentRepository
from app.schemas.agent import EndUser
from app.schemas.auth import UserProfile
from app.schemas.chat import (
    DEFAULT_THREAD_TITLE,
    MAX_CONTEXT_BATCHES,
    TITLE_CHARS,
    ChatDelta,
    ChatDone,
    ChatError,
    ChatHistoryMessage,
    ChatMessageRequest,
    ChatResult,
    ChatSessionMemory,
    ChatSessionView,
    ChatStatus,
    ChatStreamEvent,
    ChatThreadCreate,
    ChatThreadDetail,
    ChatThreadResponse,
)
from app.services import report_workflow as wf
from app.services.agent_service import AgentService, PreparedRun
from app.services.investigation_context_service import InvestigationContextService

logger = logging.getLogger(__name__)
PAST_CASES_LIMIT = 20
"""턴마다 그래프에 넘기는 사건 수 (발생 일시 최신순, 상태 무관)."""
CASE_TEXT_CHARS = 300
"""사건 툴 결과의 서술 칸(원인·조치·근거) 최대 글자 수."""

AGENT_ID = "chat"
ERROR_MESSAGE = "답변을 만드는 중 오류가 났습니다. 잠시 후 다시 시도해 주세요."

# 배치 번호 후보: 'Batch 851', '851번', 'X01' 같은 토큰. 단위가 붙은 수(10개, 97%, 2021년)는 뺀다.
# 후보는 DB에서 존재 여부만 확인하는 데 쓰고, 실제 대상은 LLM(understand)이 정한다.
# 한국어 단위는 수가 그 단위로 끝날 때만 뺀다 — 뒤에 조사(에·의·간·차 …)·공백·문장 끝이 오면
# 단위, 다른 글자가 이어지면 단어의 첫 글자다 ('851 분말', '851 일탈', '851 정제'는 후보).
_KOREAN_UNITS = "개|년|월|일|시|분|초|회|정"
_UNIT_ENDINGS = "에|의|은|는|이|가|을|를|도|만|째|간|전|후|당|차|동|부|까"
_BATCH_CANDIDATE = re.compile(
    r"(?<![A-Za-z0-9.])(?:batch\s*)?(?P<no>[A-Za-z]{1,3}-?\d{1,6}|\d{2,6})"
    r"(?![\d.])(?!\s*(?:%|kN|mm|rpm|kg)(?![A-Za-z]))"
    rf"(?!\s*(?:{_KOREAN_UNITS})(?:{_UNIT_ENDINGS}|[^가-힣]|$))",
    re.IGNORECASE,
)


def extract_batch_candidates(message: str, session_batches: Iterable[str] = ()) -> list[str]:
    """질문의 배치 번호 후보(최대 MAX_CONTEXT_BATCHES개) + 세션의 관심 배치. 순서 유지."""
    found = list(dict.fromkeys(m["no"] for m in _BATCH_CANDIDATE.finditer(message)))
    return list(dict.fromkeys([*found[:MAX_CONTEXT_BATCHES], *session_batches]))


COMPACT_WAIT_SECONDS = 30.0
"""다음 질문이 앞 턴의 압축·저장을 기다리는 최대 시간. 넘으면 409."""


@dataclass(eq=False)
class ChatTurn:
    """대화 하나에서 진행 중인 턴. `events`의 None은 스트림 끝."""

    thread_id: str
    events: asyncio.Queue[ChatStreamEvent | None] = field(default_factory=asyncio.Queue)
    answered: bool = False  # done을 보냈다 (이제 압축·저장만 남음)
    task: asyncio.Task[None] | None = None  # None = 아직 준비 중 (prepare)

    @property
    def finished(self) -> bool:
        return self.task is not None and self.task.done()


class ChatTurnRegistry:
    """워커 프로세스 안의 대화별 진행 중인 턴. 턴 태스크는 SSE 연결과 무관하게 끝까지 돈다."""

    def __init__(self) -> None:
        self._turns: dict[str, ChatTurn] = {}

    def _active(self, thread_id: str) -> ChatTurn | None:
        """진행 중인 턴. 끝난 턴은 정리한다 (done 콜백이 아직 안 돌았어도)."""
        turn = self._turns.get(thread_id)
        if turn is not None and turn.finished:
            self.release(turn)
            return None
        return turn

    async def claim(
        self, thread_id: str, *, wait_seconds: float = COMPACT_WAIT_SECONDS
    ) -> ChatTurn:
        """대화에 새 턴을 잡는다. 앞 턴이 답을 만드는 중이면 409, 압축 중이면 끝나길 기다린다."""
        current = self._active(thread_id)
        if current is not None:
            if not current.answered or current.task is None:
                raise ChatThreadBusyError(thread_id)
            try:
                await asyncio.wait_for(asyncio.shield(current.task), wait_seconds)
            except TimeoutError as exc:
                raise ChatThreadBusyError(thread_id) from exc
            if self._active(thread_id) is not None:  # 기다리는 동안 다른 요청이 잡았다
                raise ChatThreadBusyError(thread_id)
        turn = ChatTurn(thread_id)
        self._turns[thread_id] = turn
        return turn

    def start(self, turn: ChatTurn, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro, name=f"chat:{turn.thread_id}")
        turn.task = task
        task.add_done_callback(lambda _t: self.release(turn))

    def release(self, turn: ChatTurn) -> None:
        if self._turns.get(turn.thread_id) is turn:
            del self._turns[turn.thread_id]

    def is_running(self, thread_id: str) -> bool:
        return self._active(thread_id) is not None

    async def wait(self, thread_id: str) -> None:
        """테스트용. 턴(압축·저장 포함)이 끝날 때까지 기다린다."""
        turn = self._active(thread_id)
        if turn is not None and turn.task is not None:
            await asyncio.gather(turn.task, return_exceptions=True)
            self.release(turn)

    async def cancel_all(self) -> None:
        """종료 시 남은 턴을 취소한다. 답을 보내기 전이면 error 이벤트로 스트림을 닫는다."""
        tasks = [t.task for t in self._turns.values() if t.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


chat_turns = ChatTurnRegistry()


@dataclass
class PreparedChat:
    run: PreparedRun
    thread_id: str
    turn: ChatTurn


def _number(value: Any) -> float | None:
    return float(value) if value is not None else None


def _day(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _clip(text: str | None) -> str | None:
    """사건 툴 결과가 길어지지 않게 서술 칸을 자른다 (툴 결과 상한 `TOOL_RESULT_CHARS`)."""
    if text is None or len(text) <= CASE_TEXT_CHARS:
        return text
    return text[: CASE_TEXT_CHARS - 1] + "…"


def _review_view(review: dict[str, Any] | None) -> dict[str, Any] | None:
    if review is None or (review["overall_judgment"] is None and not review["evidence_summary"]):
        return None
    return {
        "result": "승인" if review["approved_at"] is not None else "초안(승인 전)",
        "overall_judgment": review["overall_judgment"],
        "evidence_summary": _clip(review["evidence_summary"]),
    }


def _factor_views(rows: list[dict[str, Any]], adopted: set[str]) -> list[dict[str, Any]]:
    """RCA 조사 데이터 중 채택 원인과 연결된 것. 값은 RCA 화면에 저장된 표시값 그대로."""
    return [
        {
            "causes": causes,
            "variable": r["variable_name"],
            "label": r["data_item"],
            "current_value": r["current_value"],
            "usual_value": r["usual_value"],
        }
        for r in rows
        if (causes := [c for c in wf.related_causes(r["related_causes"]) if c in adopted])
    ]


def case_view(row: dict[str, Any]) -> dict[str, Any]:
    """`IncidentRepository.list_cases` 한 행 → 사건 툴이 읽는 값.

    - `rca_approved`: RCA 보고서가 승인돼(CAPA 보고서 작성 중 이후) 근본원인이 확정된 사건.
      승인 전 근본원인은 `rca_result: "초안(승인 전)"`으로 넘긴다
      — 답이 확정된 결과처럼 말하지 않게.
    - `closed`: 종결된 사건. "저번" 사건은 이것만 고른다 (RCA만 승인된 진행 중 사건은 아니다).
    - `next_role`: 지금 단계를 처리할 역할, `display_status`: 보고서 관리 화면의 상태.
    - 유효성 평가(`effectiveness_review`)도 품질 담당자 승인 전이면 초안이다.
    - `factors`: 채택 원인(R*)과 연결된 측정값. 보류·기각 가설의 값은 뺀다. 원인이 비슷한
      사건(`find_similar_cases`)은 6M이나 원인 문장이 아니라 이 변수가 겹치는지로 찾는다.
    """
    status = row["status"]
    approved = wf.stage_of(status) > wf.stage_of(wf.RCA_REVIEW)
    causes = row["root_causes"]
    return {
        "incident_no": row["incident_no"],
        "batch_no": row["batch_no"],
        "product_code": row["product_code"],
        "process_name": row["process_name"],
        "incident_type": row["incident_type"],
        "occurred_at": _day(row["occurred_from"]),
        "yield_pct": _number(row["yield_pct"]),
        "yield_lower_limit": _number(row["yield_lower_limit"]),
        "status": status,
        "display_status": wf.display_status(status),
        "next_role": None if status == wf.CLOSED else wf.stage_owner_role(status),
        "closed": status == wf.CLOSED,
        "rca_no": row["rca_no"],
        "rca_run_status": row["rca_run_status"],
        "rca_approved": approved,
        "rca_result": ("확정" if approved else "초안(승인 전)") if causes else "없음",
        "root_causes": [
            {
                "cause": f"R{c['cause_no']}",
                "category_6m": c["category_6m"],
                "cause_desc": _clip(c["cause_desc"]),
            }
            for c in causes
        ],
        "factors": _factor_views(row["factors"], {f"R{c['cause_no']}" for c in causes}),
        "capa_no": row["capa_no"],
        "capa_approved_date": _day(row["capa_approved_date"]),
        "capa_report_approved": row["capa_report_approved_at"] is not None,
        "capa_actions": [
            {
                "action_id": wf.action_code(a["action_type"], a["cause_no"]),
                "action_type": a["action_type"],
                "cause": f"R{a['cause_no']}",
                "action_desc": _clip(a["action_desc"]),
                "assignee": a["assignee_name"],
                "due_date": _day(a["due_date"]),
                "status": a["status"],
                "actual_done_date": _day(a["actual_done_date"]),
                "execution_evidence": _clip(a["execution_evidence"]),
                "effectiveness": a["effectiveness"],
                "judgment_basis": _clip(a["judgment_basis"]),
            }
            for a in row["actions"]
        ],
        "effectiveness_review": _review_view(row["review"]),
        "eval_batches": [
            {
                "batch_no": b["batch_no"],
                "yield_pct": _number(b["yield_pct"]),
                "yield_lower_limit": _number(b["yield_lower_limit"]),
            }
            for b in row["eval_batches"]
        ],
        "completion_no": row["completion_no"],
        "completion_approved": row["completion_approved_at"] is not None,
    }


def my_tasks(profile: UserProfile, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """내가 담당자인 사건 중 내 역할의 처리 대기 상태에 있는 것 (보고서 관리 카드와 같은 기준).

    `rows`: `IncidentRepository.list_assigned`. 역할이 없거나 카드가 없는 역할이면 빈 목록.
    """
    role = profile.role
    tasks = [
        {
            "task": card.label,
            "incident_no": row["incident_no"],
            "batch_no": row["batch_no"],
            "product_code": row["product_code"],
            "display_status": wf.display_status(row["status"]),
        }
        for card in wf.SUMMARY_CARDS.get(role, ())  # type: ignore[call-overload]
        for row in rows
        if row["status"] in card.statuses
        and wf.is_assignee(profile, role, engineer_id=row["engineer_id"], qa_id=row["qa_id"])  # type: ignore[arg-type]
    ]
    return {"role": role, "tasks": tasks}


async def load_my_tasks(incidents: IncidentRepository, profile: UserProfile) -> dict[str, Any]:
    if not wf.pending_statuses(profile.role):
        return {"role": profile.role, "tasks": []}
    return my_tasks(profile, await incidents.list_assigned(profile.person_id))


async def load_cases(
    incidents: IncidentRepository, *, limit: int = PAST_CASES_LIMIT
) -> list[dict[str, Any]]:
    """최근 사건 `limit`건 (발생 일시 최신순) → 사건 툴이 읽는 값."""
    return [case_view(r) for r in await incidents.list_cases(limit=limit)]


class ChatService:
    def __init__(
        self,
        context_service: InvestigationContextService,
        threads: ChatThreadRepository,
        agent_service: AgentService,
        settings: Settings,
        turns: ChatTurnRegistry = chat_turns,
        *,
        incidents: IncidentRepository | None = None,
    ) -> None:
        """`incidents`: 지난 사건(근본원인·실제 수행한 CAPA)을 읽는다.
        없으면 지난 사건 없이 답한다."""
        self._incidents = incidents
        self._context_service = context_service
        self._threads = threads
        self._agent_service = agent_service
        self._settings = settings
        self._turns = turns

    async def create_thread(self, request: ChatThreadCreate, person_id: int) -> ChatThreadResponse:
        thread = await self._threads.create(
            owner_person_id=person_id, title=request.title or DEFAULT_THREAD_TITLE
        )
        return ChatThreadResponse.model_validate(thread)

    async def get_thread(self, thread_id: UUID, person_id: int) -> ChatThreadDetail:
        """대화 다시 열기 (새로고침·재접속): 요약되지 않은 최근 대화 + 세션."""
        thread = await self._owned_thread(thread_id, person_id)
        state = await self._agent_service.get_state(AGENT_ID, str(thread_id))
        session = ChatSessionMemory.model_validate(state.get("session") or {})
        return ChatThreadDetail(
            **ChatThreadResponse.model_validate(thread).model_dump(),
            messages=[_history(m) for m in state.get("messages") or []],
            session=ChatSessionView(
                focus=session.focus,
                interest_batches=session.interest,
                summarized=bool(state.get("summary")),
            ),
            answering=self._turns.is_running(str(thread_id)),
        )

    async def _past_cases(self) -> list[dict[str, Any]]:
        """사건 목록 → `get_past_cases`가 읽는 JSON 값. 저장소가 없으면 사건 없이 답한다."""
        if self._incidents is None:
            return []
        return await load_cases(self._incidents)

    async def _owned_thread(self, thread_id: UUID, person_id: int) -> ChatThread:
        thread = await self._threads.get(thread_id)
        if thread is None or thread.owner_person_id != person_id:
            raise ChatThreadNotFoundError(thread_id)
        return thread

    async def prepare(
        self, thread_id: UUID, request: ChatMessageRequest, profile: UserProfile
    ) -> PreparedChat:
        """스트림 전에 끝낼 일: 검증(404/503) → 소유 확인(404) → 대화 차지(409) → 세션 읽기
        → 배치 데이터·지난 사건 적재 → 최근 질문 일시·제목 → 턴 태스크 시작.
        이벤트는 태스크가 큐에 쌓고 `stream`이 읽는다."""
        self._agent_service.check_runnable(AGENT_ID)
        person_id = profile.person_id
        thread = await self._owned_thread(thread_id, person_id)
        turn = await self._turns.claim(str(thread_id))
        try:
            state = await self._agent_service.get_state(AGENT_ID, turn.thread_id)
            session = ChatSessionMemory.model_validate(state.get("session") or {})
            data = await self._context_service.build_batch_contexts(
                extract_batch_candidates(request.message, session.interest_batch_nos()),
                process_name=session.focus.process_name if session.focus else None,
                max_batches=self._settings.CHAT_MAX_REFERENCE_BATCHES,
            )
            past_cases = await self._past_cases()
            tasks = (
                await load_my_tasks(self._incidents, profile)
                if self._incidents is not None
                else None
            )
            first = session.turn == 0 and thread.title == DEFAULT_THREAD_TITLE
            await self._threads.touch(thread_id, title=_title(request.message) if first else None)
            run = self._agent_service.prepare_state(
                AGENT_ID,
                turn_input(
                    request.message,
                    data,
                    past_cases,
                    asker_role=profile.role,
                    my_tasks=tasks,
                ),
                end_user=EndUser(id=str(person_id), source="auth"),
                agent_config={
                    MAX_TOOL_CALLS_KEY: self._settings.CHAT_MAX_TOOL_CALLS,
                    MEMORY_MAX_TOKENS_KEY: self._settings.CHAT_MEMORY_MAX_TOKENS,
                    MEMORY_KEEP_TURNS_KEY: self._settings.CHAT_MEMORY_KEEP_TURNS,
                },
                thread_id=turn.thread_id,
                durability="exit",
            )
            self._turns.start(turn, self._run_turn(run, turn))
        except BaseException:
            self._turns.release(turn)
            raise
        return PreparedChat(run=run, thread_id=turn.thread_id, turn=turn)

    async def stream(self, prepared: PreparedChat) -> AsyncIterator[ChatStreamEvent]:
        """status·delta를 순서대로, 마지막은 done 또는 error 한 건.

        연결이 끊겨 이 제너레이터가 닫혀도 턴 태스크는 계속 돈다 (답·세션 저장까지).
        """
        while (event := await prepared.turn.events.get()) is not None:
            yield event

    async def _run_turn(self, run: PreparedRun, turn: ChatTurn) -> None:
        """그래프 한 턴. 결과가 나오면 done을 보내고 스트림을 닫은 뒤 나머지(압축·저장)를 마친다."""
        run_id = str(run.run_id)
        put = turn.events.put_nowait
        try:
            async for item in self._agent_service.stream_state(run):
                if turn.answered:
                    continue  # 답을 보낸 뒤(압축)의 이벤트는 보내지 않는다
                if item.kind == "token":
                    put(ChatStreamEvent(type="delta", content=ChatDelta(text=item.data)))
                elif item.kind == "custom":
                    event = _custom_event(item.data)
                    if event is not None:
                        put(event)
                elif (result := item.data.get("result")) is not None:
                    put(_done(result, run_id, turn.thread_id))
                    put(None)
                    turn.answered = True
            if not turn.answered:
                raise RuntimeError("chat graph finished without result")
        except asyncio.CancelledError:
            if not turn.answered:
                put(_error(run_id))
            raise
        except Exception:
            if turn.answered:
                # 답은 나갔지만 압축·세션 저장이 실패 — 이 턴은 세션에 남지 않는다
                logger.exception("chat turn failed after answer")
            else:
                logger.exception("chat stream failed")
                put(_error(run_id))
        finally:
            if not turn.answered:
                put(None)


def _title(message: str) -> str:
    text = " ".join(message.split())
    return text if len(text) <= TITLE_CHARS else text[: TITLE_CHARS - 1] + "…"


def _history(message: AnyMessage) -> ChatHistoryMessage:
    role = "user" if isinstance(message, HumanMessage) else "assistant"
    return ChatHistoryMessage(role=role, content=str(message.content))


def _done(result: ChatResult, run_id: str, thread_id: str) -> ChatStreamEvent:
    return ChatStreamEvent(
        type="done", content=ChatDone(**result.model_dump(), run_id=run_id, thread_id=thread_id)
    )


def _error(run_id: str) -> ChatStreamEvent:
    return ChatStreamEvent(type="error", content=ChatError(message=ERROR_MESSAGE, run_id=run_id))


def _custom_event(data: dict) -> ChatStreamEvent | None:
    if data.get("type") == CUSTOM_TYPE:
        return ChatStreamEvent(
            type="status",
            content=ChatStatus(stage=data["stage"], text=data["text"], data=data.get("data", {})),
        )
    if data.get("type") == ANSWER_DELTA_TYPE:
        return ChatStreamEvent(type="delta", content=ChatDelta(text=data["text"]))
    return None
