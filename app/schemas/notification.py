"""알림 DTO (화면 1 수율 일탈 알림 창, 2 알림 센터, 종 배지).

- 감지 모듈 → `YieldEventRequest` (수신자별 알림 생성)
- 목록·SSE·읽음 응답은 모두 같은 `NotificationItem` (같은 `notification_id`)
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.timezone import to_naive_kst
from app.schemas.base import CustomModel
from app.schemas.incident import ReportKind

type YieldNotificationType = Literal["수율 일탈", "수율 이상"]
"""수율 감지 알림 저장값 (incident_report.incident_type과 같은 값)."""

type NotificationType = Literal[
    "수율 일탈",
    "수율 이상",
    "RCA 완료",
    "RCA 승인",
    "CAPA 완료",
    "CAPA 승인",
    "유효성 평가",
    "CAPA 보고서 승인",
    "완료보고서 승인",
    # 더 만들지 않는 유형. 지우면 이미 저장된 알림이 있는 사람의 목록 조회가 실패한다
    "RCA 보고서",
    "CAPA 보고서",
    "CAPA 수행 완료",
    "완료 보고서",
]
"""알림 저장값. 수율 감지 2종(→ 공정 엔지니어·품질 담당자) + 진행 알림 7종.

- Agent 작업이 끝나면 공정 엔지니어·품질 담당자: `RCA 완료`, `CAPA 완료`, `유효성 평가`
- 품질 담당자가 승인하면 공정 엔지니어: `RCA 승인`, `CAPA 승인`(조치 시작),
  `CAPA 보고서 승인`(유효성 평가 뒤), `완료보고서 승인`(사건 종결)
"""

TYPE_LABELS: dict[str, str] = {
    "수율 일탈": "수율 일탈",
    "수율 이상": "이상 추세",
    "RCA 완료": "RCA 보고서 작성 완료",
    "RCA 승인": "RCA 보고서 승인 완료",
    "CAPA 완료": "CAPA 분석 완료",
    "CAPA 승인": "CAPA 분석 승인 완료",
    "유효성 평가": "조치 후 유효성 평가 완료",
    "CAPA 보고서 승인": "CAPA 보고서 승인 완료",
    "완료보고서 승인": "완료보고서 승인 완료",
    "RCA 보고서": "RCA 보고서 작성 완료",
    "CAPA 보고서": "CAPA 보고서 작성 완료",
    "CAPA 수행 완료": "CAPA 수행 완료",
    "완료 보고서": "유효성 평가 완료",
}
"""화면 이름. 저장값 `수율 이상`은 화면에서 `이상 추세`로 보인다."""

REPORT_SUMMARIES: dict[str, str] = {
    "RCA 완료": "{process} {doc} 작성이 끝났습니다. RCA 보고서를 확인해 주세요",
    "RCA 승인": "{process} {doc} 승인됐습니다. CAPA 분석을 시작합니다",
    "CAPA 완료": "{process} {doc} 분석이 끝났습니다. CAPA 보고서를 확인해 주세요",
    "CAPA 승인": "{process} {doc} 승인됐습니다. CAPA 조치를 시작합니다",
    "유효성 평가": "{process} {doc} 조치 후 유효성 평가가 끝났습니다. 평가 결과를 확인해 주세요",
    "CAPA 보고서 승인": "{process} {doc} CAPA 보고서가 승인됐습니다",
    "완료보고서 승인": "{process} {doc} 완료보고서가 승인되어 사건이 종결됐습니다",
    "RCA 보고서": "{process} {doc} 작성이 끝났습니다. 검토·승인해 주세요",
    "CAPA 보고서": "{process} {doc} 작성이 끝났습니다. 검토·승인해 주세요",
    "CAPA 수행 완료": "{process} {doc} 조치 수행이 모두 끝났습니다. 유효성 평가를 시작합니다",
    "완료 보고서": "{process} {doc} 유효성 평가가 끝났습니다. 완료 보고서를 승인해 주세요",
}
"""진행 알림 한 줄 요약 ({process} 공정 이름, {doc} 문서 번호).

두 사람이 받는 알림에는 한쪽만 할 수 있는 일(승인 등)을 쓰지 않는다."""

TARGET_REPORTS: dict[str, ReportKind] = {
    "수율 일탈": "incident",
    "수율 이상": "incident",
    "RCA 완료": "rca",
    "RCA 승인": "rca",
    "CAPA 완료": "capa",
    "CAPA 승인": "capa",
    "유효성 평가": "effectiveness",
    "CAPA 보고서 승인": "capa",
    "완료보고서 승인": "completion",
    "RCA 보고서": "rca",
    "CAPA 보고서": "capa",
    "CAPA 수행 완료": "capa",
    "완료 보고서": "completion",
}
"""알림 버튼이 여는 보고서."""

DEVIATION: NotificationType = "수율 일탈"
RCA_DONE: NotificationType = "RCA 완료"
RCA_APPROVED: NotificationType = "RCA 승인"
CAPA_DONE: NotificationType = "CAPA 완료"
CAPA_APPROVED: NotificationType = "CAPA 승인"
EFFECTIVENESS_REPORT: NotificationType = "유효성 평가"
CAPA_REPORT_APPROVED: NotificationType = "CAPA 보고서 승인"
COMPLETION_APPROVED: NotificationType = "완료보고서 승인"
RCA_REPORT: NotificationType = "RCA 보고서"
CAPA_REPORT: NotificationType = "CAPA 보고서"
CAPA_EXECUTED: NotificationType = "CAPA 수행 완료"
COMPLETION_REPORT: NotificationType = "완료 보고서"


class YieldEventRequest(BaseModel):
    """수율 감지 결과 한 건. 수신자마다 알림 1건을 만든다."""

    notification_type: YieldNotificationType = Field(description="수율 일탈 | 수율 이상(이상 추세)")
    order_id: int = Field(description="제조 ID (배치)")
    step_no: int = Field(description="감지된 공정 순서 (mo_step)")
    yield_pct: Decimal = Field(ge=0, le=999, decimal_places=3, description="감지 당시 실제 수율(%)")
    yield_lower_limit: Decimal | None = Field(
        default=None,
        ge=0,
        le=999,
        decimal_places=3,
        description="감지에 적용한 하한(%). 생략하면 제조지시서 공정 기준(mo_step) 하한",
    )
    detected_at: datetime | None = Field(
        default=None,
        description="감지 일시 (알림 발생 시각). 시간대가 없으면 KST. 생략하면 서버 시각",
    )
    recipient_ids: list[int] | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="수신자 ID (people.person_id). "
        "생략하면 그 배치의 담당 공정 엔지니어·품질 담당자",
    )

    @field_validator("recipient_ids")
    @classmethod
    def _dedupe(cls, ids: list[int] | None) -> list[int] | None:
        return list(dict.fromkeys(ids)) if ids is not None else None

    @field_validator("detected_at")
    @classmethod
    def _naive_kst(cls, value: datetime | None) -> datetime | None:
        return to_naive_kst(value) if value is not None else None


class NotificationTarget(BaseModel):
    """대시보드에서 해당 배치를 여는 데 필요한 식별자."""

    order_id: int
    batch_no: str
    step_no: int | None
    process_name: str | None
    incident_id: int | None = Field(
        description=(
            "이 배치·공정의 사건 ID (RCA·보고서 API 경로). 사건은 알림보다 늦게 생길 수 있어 "
            "그 전에는 null이다. 배치를 열 때 부르는 읽음 응답에서 다시 확인한다"
        )
    )
    report: ReportKind | None = Field(
        description="알림 버튼이 여는 보고서 "
        "(incident | rca | capa | effectiveness | completion). 경로는 incident_id로 만든다"
    )


class YieldDetail(BaseModel):
    """일탈 팝업 데이터. 감지 당시 값."""

    process_name: str | None
    yield_pct: Decimal = Field(description="감지 당시 실제 수율(%)")
    yield_lower_limit: Decimal = Field(description="적용 하한(%)")
    shortfall: Decimal | None = Field(
        description="하한 대비 부족분 = 적용 하한 − 실제 수율 (%p). "
        "하한에 못 미친 수율 일탈만. 이상 추세·상한 초과는 null"
    )
    unit: Literal["%p"] = "%p"


class NotificationItem(CustomModel):
    notification_id: int
    recipient_id: int
    notification_type: NotificationType
    type_label: str = Field(description="화면 이름 (수율 일탈 | 이상 추세 | CAPA 분석 완료 …)")
    title: str = Field(description="알림 센터 제목 (예: 수율 일탈, Batch 851)")
    popup_title: str = Field(description="알림 창 제목 (예: Batch 851 수율 일탈)")
    summary: str = Field(description="한 줄 요약")
    created_at: datetime = Field(description="발생 시각")
    read: bool
    read_at: datetime | None
    target: NotificationTarget
    yield_detail: YieldDetail | None = Field(
        description="감지 값이 있는 알림만. 수율 일탈 팝업은 이 값으로 그린다"
    )


class NotificationListResponse(BaseModel):
    items: list[NotificationItem] = Field(description="최신순")
    unread_count: int = Field(description="종 배지: 이 수신자의 미읽음 건수 (쪽과 무관한 전체)")
    next_before_id: int | None = Field(
        description="이전 알림이 더 있으면 다음 요청의 `before_id`. 마지막 쪽이면 null"
    )


class UnreadCountResponse(BaseModel):
    unread_count: int


class NotificationReadResponse(BaseModel):
    notification: NotificationItem
    unread_count: int


class YieldEventResult(BaseModel):
    notifications: list[NotificationItem] = Field(
        description="수신자별 알림. 이미 있던 알림(같은 배치·공정·유형)도 그대로 포함"
    )
    created: int = Field(description="이번에 새로 만든 알림 수")


class NotificationStreamEvent(BaseModel):
    """알림 SSE(`GET /notifications/events`)의 `event: notification` 한 건."""

    type: Literal["notification"] = "notification"
    content: NotificationItem
    unread_count: int
