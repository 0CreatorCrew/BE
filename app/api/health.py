from fastapi import APIRouter

from app.api.deps import HealthServiceDep
from app.schemas.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", summary="Health check")
async def health_check(service: HealthServiceDep) -> HealthResponse:
    return await service.check()
