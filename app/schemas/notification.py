"""알림 DTO (화면 1 수율 일탈 알림 창, 2 알림 센터, 종 배지).

- 감지 모듈 → `YieldEventRequest` (수신자별 알림 생성)
- 목록·SSE·읽음 응답은 모두 같은 `NotificationItem` (같은 `notification_id`)
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

type YieldNotificationType = Literal["수율 일탈", "수율 이상"]
"""수율 감지 알림 저장값 (incident_report.incident_type과 같은 값)."""

type NotificationType = Literal[
    "수율 일탈", "수율 이상", "RCA 보고서", "CAPA 보고서", "유효성 평가 보고서"
]
"""알림 저장값. 수율 감지 2종 + 보고서 검토 요청 3종 (저장값 = 보고서 이름):
`RCA 보고서`(공정 엔지니어가 발송 → 품질 담당자), `CAPA 보고서`(CAPA Agent가 만듦 → 품질 담당자),
`유효성 평가 보고서`(조치 완료 뒤 CAPA Agent가 평가 → 공정 엔지니어·품질 담당자)."""

TYPE_LABELS: dict[str, str] = {
    "수율 일탈": "수율 일탈",
    "수율 이상": "이상 추세",
    "RCA 보고서": "RCA 보고서 검토 요청",
    "CAPA 보고서": "CAPA 보고서 검토 요청",
    "유효성 평가 보고서": "유효성 평가 보고서 검토 요청",
}
"""화면 이름. 저장값 `수율 이상`은 화면에서 `이상 추세`로 보인다."""

DEVIATION: NotificationType = "수율 일탈"
RCA_REPORT: NotificationType = "RCA 보고서"
CAPA_REPORT: NotificationType = "CAPA 보고서"
EFFECTIVENESS_REPORT: NotificationType = "유효성 평가 보고서"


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
        default=None, description="감지 일시 (알림 발생 시각). 생략하면 서버 시각"
    )
    recipient_ids: list[int] = Field(
        min_length=1, max_length=100, description="수신자 ID (people.person_id)"
    )

    @field_validator("recipient_ids")
    @classmethod
    def _dedupe(cls, ids: list[int]) -> list[int]:
        return list(dict.fromkeys(ids))


class NotificationTarget(BaseModel):
    """대시보드에서 해당 배치를 여는 데 필요한 식별자."""

    order_id: int
    batch_no: str
    step_no: int | None
    process_name: str | None


class YieldDetail(BaseModel):
    """일탈 팝업 데이터. 감지 당시 값."""

    process_name: str | None
    yield_pct: Decimal = Field(description="감지 당시 실제 수율(%)")
    yield_lower_limit: Decimal = Field(description="적용 하한(%)")
    shortfall: Decimal | None = Field(
        description="하한 대비 부족분 = 적용 하한 − 실제 수율 (%p). 수율 일탈만, 이상 추세는 null"
    )
    unit: Literal["%p"] = "%p"


class NotificationItem(BaseModel):
    notification_id: int
    recipient_id: int
    notification_type: NotificationType
    type_label: str = Field(description="화면 이름 (수율 일탈 | 이상 추세 | RCA 보고서 검토 요청)")
    title: str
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
    unread_count: int = Field(description="종 배지: 이 수신자의 미읽음 건수")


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
