"""알림."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

NOTIFICATION_TYPES = ("수율 이상", "수율 일탈")
"""수율 감지 알림의 notification.notification_type 저장값 (incident_report.incident_type과 같은 값).
보고서 검토 요청 알림(RCA 보고서·CAPA 보고서·유효성 평가 보고서)은 `app.schemas.notification`.
화면 이름(수율 이상 → 이상 추세)은 API에서 바꾼다."""


class Notification(Base):
    """알림"""

    __tablename__ = "notification"
    __table_args__ = (
        PrimaryKeyConstraint("notification_id", name="notification_pkey"),
        ForeignKeyConstraint(
            ["recipient_id"], ["people.person_id"], name="notification_recipient_id_fkey"
        ),
        ForeignKeyConstraint(
            ["order_id"], ["manufacturing_order.order_id"], name="notification_order_id_fkey"
        ),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["mo_step.step_no", "mo_step.order_id"],
            name="notification_step_no_fkey",
        ),
        UniqueConstraint(
            "recipient_id",
            "order_id",
            "step_no",
            "notification_type",
            name="notification_dedup_key",
            postgresql_nulls_not_distinct=True,
        ),
    )

    notification_id: Mapped[int] = mapped_column(Integer, comment="알림 ID")
    notification_type: Mapped[str] = mapped_column(String(20), comment="알림 유형")
    title: Mapped[str] = mapped_column(String(100), comment="제목")
    summary: Mapped[str] = mapped_column(String(200), comment="한 줄 설명")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP"), comment="생성 일시"
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="읽은 일시")
    recipient_id: Mapped[int] = mapped_column(Integer, comment="수신자 ID")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    dismissed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="사용하지 않음"
    )
    step_no: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="공정 순서")
    yield_pct: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 3), nullable=True, comment="감지 당시 실제 수율(%)"
    )
    yield_lower_limit: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 3), nullable=True, comment="감지 당시 적용 하한(%)"
    )
