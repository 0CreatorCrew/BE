"""물어보기(Chat) 요청·응답·세션 DTO. api·services·agents 공용.

대화 맥락은 서버가 thread 단위로 관리한다 (에이전트 checkpointer). 세션에는
- `focus`: 지금 보고 있는 대상(배치·비교 기준·지표).
  후속 질문("그럼 평균 타정 압력은?")이 이어받는다.
- `interest`: 대화 중 다룬 배치 목록 (여러 제품 가능). "지금까지 본 배치 모두"가 이것을 쓴다.
- `recent_sources`: 최근 인용한 문헌.
이 남고, 대화 메시지는 길어지면 요약(summary)으로 압축된다. 질문에 대상을 명시하면 그쪽이 우선한다.

대화 목록(`chat_thread`: 소유자·제목)은 DB에, 대화 내용은 checkpointer에 있다 (같은 `thread_id`).
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.llm_models import OpenAIModelName

MAX_CONTEXT_BATCHES = 10
MAX_RECENT_SOURCES = 5
DEFAULT_THREAD_TITLE = "새 대화"
TITLE_CHARS = 50
"""제목을 주지 않은 대화는 첫 질문 앞부분(이 글자 수)으로 제목을 정한다."""

type ChatIntent = Literal["lookup", "compare", "analysis", "knowledge", "cause", "other"]
"""lookup: 운영 값 조회, compare: 배치 간 비교, analysis: 통계 분석(평소 값·상관·중요도),
knowledge: 전문 지식·규정, cause: 원인 질문(…때문이야?), other: 그 밖"""


class ChatFocus(BaseModel):
    """지금 보고 있는 대상. 배치를 명시하지 않은 후속 질문이 이어받는다."""

    batch_nos: list[str] = Field(
        default=[], max_length=MAX_CONTEXT_BATCHES, description="대화 중인 배치 번호"
    )
    base_batch_no: str | None = Field(
        default=None, description="비교 기준 배치. 차이 = 대상 배치 값 − 기준 배치 값"
    )
    process_name: str | None = Field(default=None, description="공정 이름 (예: 타정)")
    metrics: list[str] = Field(
        default=[], max_length=MAX_CONTEXT_BATCHES, description="지표 변수 이름 (예: yield_pct)"
    )
    intent: ChatIntent | None = Field(default=None, description="직전 질문의 의도")


type ChatIssueKind = Literal[
    "batch_not_found",  # DB에 없는 배치
    "batch_unchecked",  # 질문에서 번호를 읽지 못해 DB 확인을 못 한 배치
    "batch_out_of_scope",  # 있지만 분석 범위 밖 (다른 제품, 공정 기록 없음)
    "missing_value",  # 배치는 있지만 그 측정값 기록이 없음 (0으로 계산하지 않음)
    "unknown_metric",  # 분석 데이터에 없는 지표
    "no_documents",  # 문헌 검색 결과 없음
    "tool_failed",  # 도구 호출 실패 (검색 저장소 장애, 예상 못한 오류)
    "insufficient_evidence",  # 원인을 확정할 근거 부족
]


class ChatIssue(BaseModel):
    """답에 영향을 준 데이터 상태. 화면은 이것으로 '기록 없음', '배치 없음' 등을 구별해 보인다."""

    kind: ChatIssueKind
    message: str
    batches: list[str] = []
    variables: list[str] = []
    tool: str | None = None


class ChatSource(BaseModel):
    """문헌 출처. 이번 답에서 성공한 규정 검색 결과 그대로."""

    document: str
    heading: str | None = None
    location: str | None = None
    excerpt: str
    chunk_id: str
    score: float


class ChatComparison(BaseModel):
    """배치 비교 한 줄 (compare_batches·compare_across_products 결과).

    diff = value − base_value, 기록 없으면 null. 제품·공정이 다르면 `same_scope=false`.
    """

    variable: str
    label: str
    unit: str | None = None
    base_batch: str
    base_value: float | None
    batch: str
    value: float | None
    diff: float | None
    pct_change: float | None
    base_scope: str | None = Field(default=None, description="기준 배치의 제품 · 공정")
    scope: str | None = Field(default=None, description="대상 배치의 제품 · 공정")
    same_scope: bool = True


class InterestBatch(BaseModel):
    """대화 중 다룬 배치 (관심 배치)."""

    batch_no: str
    product_code: str | None = None
    process_name: str | None = None
    last_turn: int = Field(default=0, description="마지막으로 다룬 턴 번호")


class ChatSessionMemory(BaseModel):
    """thread 단위 세션 메모리 (checkpointer에 dict로 저장). 압축과 무관하게 보존된다."""

    turn: int = 0
    focus: ChatFocus | None = None
    interest: list[InterestBatch] = []
    recent_sources: list[ChatSource] = []

    def interest_batch_nos(self) -> list[str]:
        return [b.batch_no for b in self.interest]


class ChatSessionView(BaseModel):
    """화면용 세션 요약 (done·스레드 조회)."""

    focus: ChatFocus | None = None
    interest_batches: list[InterestBatch] = []
    summarized: bool = Field(default=False, description="이전 대화가 요약으로 압축됐는지")


class ChatResult(BaseModel):
    answer: str
    intent: ChatIntent
    needs_clarification: bool = False
    session: ChatSessionView = Field(description="이번 답 뒤의 세션 (지금 대상, 관심 배치)")
    sources: list[ChatSource] = []
    issues: list[ChatIssue] = []
    comparisons: list[ChatComparison] = []
    tools_used: list[str] = []


# ── 대화(thread) ──────────────────────────────────────────────────────────────

_USER_ID_DESCRIPTION = (
    "서비스 사용자 내부 ID. 인증이 붙으면 무시하고 토큰의 사용자를 쓴다. 개인정보 금지"
)


class ChatThreadCreate(BaseModel):
    title: str | None = Field(
        default=None, min_length=1, max_length=200, description="없으면 첫 질문으로 정한다"
    )
    user_id: str | None = Field(default=None, max_length=100, description=_USER_ID_DESCRIPTION)


class ChatThreadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    thread_id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime = Field(description="최근 질문 일시")


class ChatHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatThreadDetail(ChatThreadResponse):
    """대화 다시 열기: 요약되지 않은 최근 대화 + 세션(지금 대상·관심 배치)."""

    messages: list[ChatHistoryMessage] = Field(
        description="최근 대화. 그 이전은 요약으로 압축되어 있다 (`session.summarized`)"
    )
    session: ChatSessionView
    answering: bool = Field(description="이 대화의 질문을 지금 처리하고 있는지")


# ── 요청 · SSE 이벤트 ──────────────────────────────────────────────────────────


class ChatMessageRequest(BaseModel):
    message: str = Field(
        min_length=1, max_length=2000, examples=["850번과 851번의 타정 수율을 비교해 줘"]
    )
    model: OpenAIModelName | None = Field(
        default=None, description="사용할 LLM. 없으면 서버의 DEFAULT_MODEL"
    )
    user_id: str | None = Field(default=None, max_length=100, description=_USER_ID_DESCRIPTION)


class ChatStatus(BaseModel):
    """조회 진행 상태 한 줄 (예: 배치 값을 조회하고 있어요)."""

    stage: int
    text: str
    data: dict = {}


class ChatDelta(BaseModel):
    """답변 텍스트 조각. 순서대로 이어 붙인다."""

    text: str


class ChatDone(ChatResult):
    """완료. 답 전체·출처·데이터 상태·세션."""

    run_id: str
    thread_id: str


class ChatError(BaseModel):
    """스트리밍 중 오류. 내부 오류 내용은 담지 않는다."""

    message: str
    run_id: str | None = None


type ChatEventType = Literal["status", "delta", "done", "error"]


class ChatStreamEvent(BaseModel):
    """SSE 이벤트 한 건 (`event: <type>` + `data: <이 JSON>`). 스트림은 done 또는 error로 끝난다."""

    type: ChatEventType
    content: ChatStatus | ChatDelta | ChatDone | ChatError
