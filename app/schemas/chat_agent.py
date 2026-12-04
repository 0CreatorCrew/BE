"""물어보기(Chat) 그래프 내부 모델.

- LLM 구조화 출력: `ChatPlan` (질문에서 읽은 대상·의도)
- 결정적으로 해석한 대상: `ChatTargets`
- 최종 결과: `ChatResult` (서비스가 SSE `done`으로 보낸다)
"""

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.chat import ChatContext, ChatIntent

type ChatIssueKind = Literal[
    "batch_not_found",  # DB에 없는 배치
    "batch_out_of_scope",  # 있지만 분석 범위 밖 (다른 제품, 공정 기록 없음)
    "missing_value",  # 배치는 있지만 그 측정값 기록이 없음 (0으로 계산하지 않음)
    "unknown_metric",  # 분석 데이터에 없는 지표
    "no_documents",  # 문헌 검색 결과 없음
    "tool_failed",  # 도구 호출 실패 (검색 저장소 장애, 예상 못한 오류)
    "insufficient_evidence",  # 원인을 확정할 근거 부족
]


class ChatPlan(BaseModel):
    """질문 이해 (LLM 구조화 출력). 질문에 **명시된 것만** 채운다 — 이전 맥락은 서버가 합친다."""

    intent: ChatIntent = Field(
        description="lookup 값 조회, compare 배치 비교, analysis 통계 분석, "
        "knowledge 규정·전문 지식, cause '…때문이야?' 같은 원인 질문, other 그 밖"
    )
    batch_nos: list[str] = Field(
        default=[], description="질문에 쓰인 배치 번호만 (예: ['850', '851']). 언급 순서대로"
    )
    base_batch_no: str | None = Field(
        default=None,
        description="비교 기준 배치. 'A와 B 비교'는 A, 'B를 A 대비'는 A. 비교가 아니면 null",
    )
    process_name: str | None = Field(default=None, description="질문에 쓰인 공정 (예: 타정)")
    metrics: list[str] = Field(
        default=[],
        description="물은 지표의 변수 이름 (변수 목록의 name). 목록에 없으면 질문의 표현 그대로",
    )
    factors: list[str] = Field(
        default=[],
        description="원인 질문에서 원인으로 지목한 요인. 변수 목록에 있으면 name, "
        "없으면 표현 그대로 (예: '습도')",
    )
    clarification: str | None = Field(
        default=None,
        description="대상이 불분명해 되물어야 할 때만 그 질문 (이전 맥락으로 알 수 있으면 null)",
    )


class ChatIssue(BaseModel):
    """답에 영향을 준 데이터 상태. 화면은 이것으로 '기록 없음', '배치 없음' 등을 구별해 보인다."""

    kind: ChatIssueKind
    message: str
    batches: list[str] = []
    variables: list[str] = []
    tool: str | None = None


class ChatTargets(BaseModel):
    """질문 + 이전 맥락을 합쳐 확정한 대상 (분석 표에 있는 것만)."""

    intent: ChatIntent
    batch_nos: list[str] = []
    base_batch_no: str | None = None
    process_name: str | None = None
    metrics: list[str] = Field(default=[], description="변수 이름 (표에 있는 것만)")
    factors: list[str] = Field(default=[], description="변수로 해석된 원인 요인")
    unknown_factors: list[str] = Field(default=[], description="분석 데이터에 없는 원인 요인")
    carried_over: bool = Field(default=False, description="배치를 이전 맥락에서 이어받았는지")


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
