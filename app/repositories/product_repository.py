from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Product


class ProductRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self, *, limit: int, offset: int) -> list[Product]:
        stmt = select(Product).order_by(Product.product_id).limit(limit).offset(offset)
        return list(await self._session.scalars(stmt))

    async def count(self) -> int:
        return await self._session.scalar(select(func.count()).select_from(Product)) or 0

    async def get(self, product_id: int) -> Product | None:
        return await self._session.get(Product, product_id)
