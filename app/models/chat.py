"""물어보기 대화 목록. 메시지는 에이전트 checkpointer에 있고, 여기는 목록·제목만 둔다."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, PrimaryKeyConstraint, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ChatThread(Base):
    """물어보기 대화 목록"""

    __tablename__ = "chat_thread"
    __table_args__ = (PrimaryKeyConstraint("thread_id", name="chat_thread_pkey"),)

    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid, comment="대화 ID")
    user_id: Mapped[str] = mapped_column(String(100), comment="사용자 ID")
    title: Mapped[str] = mapped_column(String(200), comment="제목")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP"), comment="생성 일시"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP"),
        onupdate=func.now(),
        comment="최근 대화 일시",
    )
    owner_person_id: Mapped[int | None] = mapped_column(
        ForeignKey("people.person_id", ondelete="SET NULL"), comment="소유자 ID"
    )
