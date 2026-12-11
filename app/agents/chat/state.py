"""물어보기(Chat) 그래프 state.

checkpointer(`thread_id`)에 남는 **세션** 필드와 턴마다 새로 쓰는 **임시** 필드로 나뉜다.

| 구분 | 필드 | 내용 |
|---|---|---|
| 세션 | `messages` | 대화만 — 턴마다 질문(HumanMessage) + 최종 답(AIMessage) |
| 세션 | `summary` | 압축된 이전 대화 요약 |
| 세션 | `session` | `ChatSessionMemory`를 dict로 (focus·관심 배치·최근 출처) |
| 입력 | `question`, `chat_contexts`, `missing_batch_nos`, `excluded_batches` | 서비스가 넣음 |
| 입력 | `past_cases`(사건 툴), `asker_role`·`my_tasks`(질문자 역할·처리 대기) | 서비스 |
| 임시 | `chat_context`, `work`, `plan`, `targets`, `issues`, `past_only` … | finalize가 비움 |
| 출력 | `result` | `finalize`가 쓰고 `compact`가 비운다 (ChatResult를 세션에 남기지 않음) |

- 실행은 `durability="exit"`(서비스): 턴이 끝날 때 한 번만 저장된다. 중간 state(컨텍스트·툴 결과)는
  저장되지 않고, 실패한 턴은 세션을 바꾸지 않는다.
- `summary`: `compact`가 대화가 길어지면 오래된 턴을 요약으로 접고 그 메시지를 지운다.

- 공용 툴은 `InjectedState(CONTEXT_KEY)`로 이번 턴의 활성 컨텍스트 하나만 읽고,
  `compare_across_products`는 `CONTEXTS_KEY`의 목록을 읽는다.
- `session`을 dict로 두는 이유: 스키마가 바뀌어도 저장된 세션을 `model_validate`로
  관대하게 읽기 위해.
"""

from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.schemas.chat import ChatIssue, ChatResult, ChatSessionMemory
from app.schemas.chat_agent import ChatPlan, ChatTargets
from app.schemas.investigation import InvestigationContext

CONTEXT_KEY = "chat_context"
CONTEXTS_KEY = "chat_contexts"
PAST_CASES_KEY = "past_cases"
CASE_EXCLUDE_KEY = "case_exclude"
PAST_ONLY_KEY = "past_only"
MY_TASKS_KEY = "my_tasks"

type ChatRoute = Literal["direct", "agent"]


class ChatState(TypedDict, total=False):
    # 세션 (checkpointer에 남는다)
    messages: Annotated[list[AnyMessage], add_messages]
    summary: str  # compact가 접은 이전 대화 요약
    session: dict[str, Any]
    # 턴 입력 (서비스가 넣는다)
    question: str
    chat_contexts: list[InvestigationContext]
    missing_batch_nos: list[str]
    excluded_batches: dict[str, str]
    past_cases: list[dict[str, Any]]  # 사건 목록 (발생 최신순, get_past_cases가 읽음)
    asker_role: str | None  # 질문자 역할 (공정 엔지니어 | 품질 담당자). 이름·ID는 넣지 않는다
    my_tasks: dict[str, Any]  # 질문자의 처리 대기 (get_my_tasks가 읽음)
    tool_calls_used: int
    # 턴 진행 (finalize가 비운다)
    chat_context: InvestigationContext | None  # 이번 턴의 활성 컨텍스트 (공용 툴이 읽음)
    plan: ChatPlan | None
    targets: ChatTargets | None
    route: ChatRoute
    needs_clarification: bool
    direct_answer: str  # route=direct일 때의 결정적 답
    issues: list[ChatIssue]  # resolve만 쓴다
    case_exclude: list[str]  # '저번' 사건에서 뺄 배치 / 비슷한 사건의 기준 배치 (resolve가 쓴다)
    past_only: bool  # 배치를 쓰지 않은 지난 사건 질문 — 종결된 사건만 본다 (resolve가 쓴다)
    work: Annotated[list[AnyMessage], add_messages]  # 툴 루프 (대화 messages와 분리)
    answer: str
    # 출력
    result: ChatResult | None


def session_of(state: ChatState) -> ChatSessionMemory:
    return ChatSessionMemory.model_validate(state.get("session") or {})
