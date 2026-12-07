from app.core.exceptions import ProductNotFoundError
from app.repositories.product_repository import ProductRepository
from app.schemas.product import ProductListResponse, ProductResponse


class ProductService:
    def __init__(self, repository: ProductRepository) -> None:
        self._repository = repository

    async def list_products(
        self, *, limit: int, offset: int, product_code: str | None = None
    ) -> ProductListResponse:
        products = await self._repository.list(
            limit=limit, offset=offset, product_code=product_code
        )
        return ProductListResponse(
            items=[ProductResponse.model_validate(p) for p in products],
            total=await self._repository.count(product_code=product_code),
            limit=limit,
            offset=offset,
        )

    async def get_product(self, product_id: int) -> ProductResponse:
        product = await self._repository.get(product_id)
        if product is None:
            raise ProductNotFoundError(product_id)
        return ProductResponse.model_validate(product)
