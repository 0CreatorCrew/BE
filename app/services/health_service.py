from app.core.config import Settings
from app.schemas.health import HealthResponse


class HealthService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def check(self) -> HealthResponse:
        # TODO: DB 연동 후 repository를 통한 DB ping(readiness) 체크 추가
        return HealthResponse(
            status="ok",
            app_name=self._settings.APP_NAME,
            env=self._settings.APP_ENV,
            version=self._settings.APP_VERSION,
        )
