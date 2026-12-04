"""물어보기(Chat) 대화 맥락 DTO. api·services·agents 공용.

대화 기록은 서버에 저장하지 않는다. 서버는 응답(`done`)에 갱신된 `ChatContext`를 돌려주고,
클라이언트는 다음 질문에 그것을 그대로 실어 보낸다. 후속 질문("그럼 평균 타정 압력은?")은
이 맥락의 배치·비교 기준을 이어받고, 질문에 대상을 명시하면 그쪽이 우선한다.
"""

from typing import Literal

from pydantic import BaseModel, Field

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
