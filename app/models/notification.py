"""알림."""

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    Integer,
    PrimaryKeyConstraint,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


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
        DateTime, nullable=True, comment="목록에서 뺀 일시"
    )
