from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.llm_models import AllModelEnum, OpenAIModelName


class Settings(BaseSettings):
    """애플리케이션 설정. 환경변수 또는 프로젝트 루트의 .env 파일에서 로드된다."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # .env.example의 `KEY=` 같은 빈 값은 미설정(None/기본값)으로 취급
        env_ignore_empty=True,
        extra="ignore",
    )

    # App
    APP_NAME: str = "CreatorCrew API"
    APP_ENV: Literal["local", "dev", "prod"] = "local"
    APP_VERSION: str = "0.1.0"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"
    CORS_ORIGINS: list[str] = []

    # LLM / Agent
    OPENAI_API_KEY: SecretStr | None = None
    DEFAULT_MODEL: OpenAIModelName = OpenAIModelName.GPT_6_LUNA
    # 에이전트 대화 메모리(checkpointer/store) 저장소. postgres는 DB 연동 시 구현.
    AGENT_MEMORY_BACKEND: Literal["memory", "postgres"] = "memory"

    # Database (PostgreSQL / RDS) - 아직 미사용. 연동 시 .env에 값을 채운다.
    POSTGRES_HOST: str | None = None
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str | None = None
    POSTGRES_PASSWORD: SecretStr | None = None
    POSTGRES_DB: str | None = None

    @property
    def available_models(self) -> set[AllModelEnum]:
        """API 키가 설정된 프로바이더의 모델만 허용한다."""
        models: set[AllModelEnum] = set()
        if self.OPENAI_API_KEY:
            models.update(OpenAIModelName)
        return models

    @property
    def database_url(self) -> str | None:
        """DB 접속 정보가 모두 설정된 경우에만 SQLAlchemy async URL을 반환한다.

        LangGraph Postgres checkpointer가 psycopg3 전용이라 SQLAlchemy도 같은 드라이버를 쓴다.
        """
        if not all(
            [self.POSTGRES_HOST, self.POSTGRES_USER, self.POSTGRES_PASSWORD, self.POSTGRES_DB]
        ):
            return None
        password = self.POSTGRES_PASSWORD.get_secret_value()  # type: ignore[union-attr]
        return (
            f"postgresql+psycopg://{self.POSTGRES_USER}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
