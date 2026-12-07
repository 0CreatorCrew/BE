"""물어보기 대화 목록(`chat_thread`). 대화 내용은 에이전트 checkpointer에 있다."""

import uuid

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChatThread


class ChatThreadRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, *, owner_person_id: int, title: str) -> ChatThread:
        thread = ChatThread(
            thread_id=uuid.uuid4(),
            user_id=str(owner_person_id),
            owner_person_id=owner_person_id,
            title=title,
        )
        self._session.add(thread)
        await self._session.flush()
        await self._session.refresh(thread)  # created_at·updated_at (DB 기본값)
        return thread

    async def get(self, thread_id: uuid.UUID) -> ChatThread | None:
        return await self._session.get(ChatThread, thread_id)

    async def touch(self, thread_id: uuid.UUID, *, title: str | None = None) -> None:
        """최근 질문 일시를 갱신한다. title을 주면 제목도 바꾼다."""
        values: dict[str, object] = {"updated_at": func.now()}
        if title is not None:
            values["title"] = title
        await self._session.execute(
            update(ChatThread).where(ChatThread.thread_id == thread_id).values(**values)
        )
