"""물어보기(Chat) 그래프 내부 모델. 응답 DTO(ChatResult 등)는 `app.schemas.chat`.

- LLM 구조화 출력: `ChatPlan` (질문에서 읽은 대상·의도)
- 결정적으로 해석한 대상: `ChatTargets`
"""

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.chat import ChatIntent

type BatchRef = Literal["focus", "interest_all", "none"]


class ChatPlan(BaseModel):
    """질문 이해 (LLM 구조화 출력). 질문에 **명시된 것만** 채운다 — 이전 맥락은 서버가 합친다."""

    intent: ChatIntent = Field(
        description="lookup 값 조회, compare 배치 비교, analysis 통계 분석, "
        "knowledge 규정·전문 지식, cause '…때문이야?' 같은 이 배치의 원인 질문, "
        "history 지난 사건의 원인·조치 ('저번에 수율이 떨어졌을 때 원인', '지난번 일탈 조치', "
        "'717 때 원인'), similar 원인이 비슷한 다른 배치·사건이 있었는지 ('851과 비슷한 배치가 "
        "이전에 있었나?', '유사 사례 있어?', '이 원인으로 떨어진 적 있어?'), "
        "report 사건 진행·보고서 결과 ('RCA 결과는?', '조치 다 끝났어?', "
        "'CA-R1-01 담당자·기한', '유효성 평가 결과', '이번 사건 요약', '지금 어느 단계야?'), "
        "other 그 밖"
    )
    batch_nos: list[str] = Field(
        default=[], description="질문에 쓰인 배치 번호만 (예: ['850', '851']). 언급 순서대로"
    )
    batch_ref: BatchRef = Field(
        default="focus",
        description="배치를 쓰지 않은 질문이 가리키는 대상. focus: 지금 보던 배치(기본), "
        "interest_all: '지금까지 본 배치 모두'처럼 대화에서 다룬 배치 전체, "
        "none: 배치와 무관한 질문 (규정·일반 지식 등)",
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
        "없으면 표현 그대로 (예: '외기 온도')",
    )
    clarification: str | None = Field(
        default=None,
        description="대상이 불분명해 되물어야 할 때만 그 질문 (이전 맥락으로 알 수 있으면 null)",
    )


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
    batch_scopes: dict[str, str] = Field(
        default={}, description="배치 → 제품 · 공정 (여러 제품을 함께 다룰 때 구별용)"
    )
    cross_scope: bool = Field(
        default=False,
        description="대상 배치가 둘 이상의 제품·공정에 걸침 → compare_across_products",
    )
