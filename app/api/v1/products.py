from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import ProductServiceDep
from app.schemas.error import ErrorResponse
from app.schemas.product import ProductListResponse, ProductResponse

router = APIRouter(prefix="/products", tags=["products"])

_DB_UNAVAILABLE = {
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": "DB 미설정·접속 실패",
    }
}


@router.get("", summary="제품 목록", responses=_DB_UNAVAILABLE)
async def list_products(
    service: ProductServiceDep,
    product_code: Annotated[
        str | None,
        Query(min_length=1, max_length=20, description="제품 코드가 같은 제품만 (예: 13)"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProductListResponse:
    return await service.list_products(limit=limit, offset=offset, product_code=product_code)


@router.get(
    "/{product_id}",
    summary="제품 단건 조회",
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "제품 없음"},
        **_DB_UNAVAILABLE,
    },
)
async def get_product(product_id: int, service: ProductServiceDep) -> ProductResponse:
    return await service.get_product(product_id)
