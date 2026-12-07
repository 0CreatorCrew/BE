from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Product


def _filtered[T: Select](stmt: T, product_code: str | None) -> T:
    return stmt if product_code is None else stmt.where(Product.product_code == product_code)


class ProductRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(
        self, *, limit: int, offset: int, product_code: str | None = None
    ) -> list[Product]:
        stmt = select(Product).order_by(Product.product_id).limit(limit).offset(offset)
        return list(await self._session.scalars(_filtered(stmt, product_code)))

    async def count(self, *, product_code: str | None = None) -> int:
        stmt = select(func.count()).select_from(Product)
        return await self._session.scalar(_filtered(stmt, product_code)) or 0

    async def get(self, product_id: int) -> Product | None:
        return await self._session.get(Product, product_id)
