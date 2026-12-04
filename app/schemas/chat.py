"""물어보기(Chat) 요청·응답·대화 맥락 DTO. api·services·agents 공용.

대화 기록은 서버에 저장하지 않는다. 서버는 응답(`done`)에 갱신된 `ChatContext`를 돌려주고,
클라이언트는 다음 질문에 그것을 그대로 실어 보낸다. 후속 질문("그럼 평균 타정 압력은?")은
이 맥락의 배치·비교 기준을 이어받고, 질문에 대상을 명시하면 그쪽이 우선한다.
"""

from typing import Literal

from pydantic import BaseModel, Field

from app.core.llm_models import OpenAIModelName

MAX_CONTEXT_BATCHES = 10
MAX_HISTORY_TURNS = 6

type ChatIntent = Literal["lookup", "compare", "analysis", "knowledge", "cause", "other"]
"""lookup: 운영 값 조회, compare: 배치 간 비교, analysis: 통계 분석(평소 값·상관·중요도),
knowledge: 전문 지식·규정, cause: 원인 질문(…때문이야?), other: 그 밖"""


class ChatContext(BaseModel):
    """현재 대화의 대상. 이전 응답의 `done.context`를 그대로 보낸다."""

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


class ChatTurn(BaseModel):
    """최근 대화 한 턴 (선택). 대명사·생략을 해석하는 데만 쓴다."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


type ChatIssueKind = Literal[
    "batch_not_found",  # DB에 없는 배치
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
    """배치 비교 한 줄 (compare_batches 결과). diff = value − base_value, 기록 없으면 null."""

    variable: str
    label: str
    unit: str | None = None
    base_batch: str
    base_value: float | None
    batch: str
    value: float | None
    diff: float | None
    pct_change: float | None


class ChatResult(BaseModel):
    answer: str
    intent: ChatIntent
    needs_clarification: bool = False
    context: ChatContext = Field(description="다음 질문에 그대로 보낼 대화 맥락")
    sources: list[ChatSource] = []
    issues: list[ChatIssue] = []
    comparisons: list[ChatComparison] = []
    tools_used: list[str] = []


# ── 요청 · SSE 이벤트 ──────────────────────────────────────────────────────────


class ChatMessageRequest(BaseModel):
    message: str = Field(
        min_length=1, max_length=2000, examples=["850번과 851번의 타정 수율을 비교해 줘"]
    )
    context: ChatContext | None = Field(
        default=None, description="이전 응답 done.context를 그대로. 첫 질문이면 생략"
    )
    history: list[ChatTurn] = Field(
        default=[], max_length=MAX_HISTORY_TURNS, description="최근 대화 (선택, 최대 6턴)"
    )
    model: OpenAIModelName | None = Field(
        default=None, description="사용할 LLM. 없으면 서버의 DEFAULT_MODEL"
    )
    user_id: str | None = Field(
        default=None,
        max_length=100,
        description="서비스 사용자 내부 ID (트레이싱용). 인증이 붙으면 무시. 개인정보 금지",
    )


class ChatStatus(BaseModel):
    """조회 진행 상태 한 줄 (예: 배치 값을 조회하고 있어요)."""

    stage: int
    text: str
    data: dict = {}


class ChatDelta(BaseModel):
    """답변 텍스트 조각. 순서대로 이어 붙인다."""

    text: str


class ChatDone(ChatResult):
    """완료. 답 전체·출처·데이터 상태·다음 맥락."""

    run_id: str


class ChatError(BaseModel):
    """스트리밍 중 오류. 내부 오류 내용은 담지 않는다."""

    message: str
    run_id: str | None = None


type ChatEventType = Literal["status", "delta", "done", "error"]


class ChatStreamEvent(BaseModel):
    """SSE 이벤트 한 건 (`event: <type>` + `data: <이 JSON>`). 스트림은 done 또는 error로 끝난다."""

    type: ChatEventType
    content: ChatStatus | ChatDelta | ChatDone | ChatError
