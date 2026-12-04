from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import People


class PeopleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def by_login_id(self, login_id: str) -> People | None:
        return await self._session.scalar(select(People).where(People.login_id == login_id))

    async def by_id(self, person_id: int) -> People | None:
        return await self._session.get(People, person_id)
