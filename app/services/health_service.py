import logging

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.repositories.health_repository import HealthRepository
from app.schemas.health import DatabaseStatus, HealthResponse

logger = logging.getLogger(__name__)


class HealthService:
    def __init__(self, settings: Settings, repository: HealthRepository | None) -> None:
        self._settings = settings
        self._repository = repository

    async def check(self) -> HealthResponse:
        return HealthResponse(
            status="ok",
            app_name=self._settings.APP_NAME,
            env=self._settings.APP_ENV,
            version=self._settings.APP_VERSION,
            database=await self._check_database(),
        )

    async def _check_database(self) -> DatabaseStatus:
        if self._repository is None:
            return "not_configured"
        try:
            await self._repository.ping()
        except (SQLAlchemyError, OSError) as exc:
            # probe가 수시로 호출하므로 traceback 없이 한 줄만 남긴다.
            logger.warning("Database health check failed", extra={"error_type": type(exc).__name__})
            return "unavailable"
        return "ok"
