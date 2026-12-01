from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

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

    # Logging. 배포(EKS)는 LOG_FORMAT=json.
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    LOG_FORMAT: Literal["text", "json"] = "text"

    # LLM / Agent
    OPENAI_API_KEY: SecretStr | None = None
    DEFAULT_MODEL: OpenAIModelName = OpenAIModelName.GPT_6_LUNA

    # LangSmith 트레이싱. 서비스 전체가 API 키 1개를 쓰고
    # End-User는 run metadata(user_id)로 구분한다.
    LANGSMITH_TRACING: bool = False
    LANGSMITH_API_KEY: SecretStr | None = None
    LANGSMITH_PROJECT: str | None = None  # 없으면 creatorcrew-be-{APP_ENV}
    LANGSMITH_ENDPOINT: str = "https://api.smith.langchain.com"
    # 입력/출력 내용을 LangSmith로 보내지 않음. None이면 prod에서만 True.
    LANGSMITH_HIDE_CONTENT: bool | None = None
    LANGSMITH_SAMPLING_RATE: float = Field(default=1.0, ge=0.0, le=1.0)
    # 에이전트 대화 메모리(checkpointer/store) 저장소. postgres는 DB 연동 시 구현.
    AGENT_MEMORY_BACKEND: Literal["memory", "postgres"] = "memory"

    # Database (PostgreSQL). 로컬은 compose.yaml의 postgres:18, 배포는 RDS.
    # 값이 하나라도 비어 있으면 DB 없이 기동한다 (DB 의존 API는 503).
    POSTGRES_HOST: str | None = None
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str | None = None
    POSTGRES_PASSWORD: SecretStr | None = None
    POSTGRES_DB: str | None = None
    # RDS는 기본적으로 SSL을 강제하므로 require 이상을 쓴다.
    POSTGRES_SSLMODE: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = "prefer"

    @property
    def available_models(self) -> set[AllModelEnum]:
        """API 키가 설정된 프로바이더의 모델만 허용한다."""
        models: set[AllModelEnum] = set()
        if self.OPENAI_API_KEY:
            models.update(OpenAIModelName)
        return models

    @property
    def langsmith_enabled(self) -> bool:
        return self.LANGSMITH_TRACING and self.LANGSMITH_API_KEY is not None

    @property
    def langsmith_project(self) -> str:
        return self.LANGSMITH_PROJECT or f"creatorcrew-be-{self.APP_ENV}"

    @property
    def langsmith_hide_content(self) -> bool:
        if self.LANGSMITH_HIDE_CONTENT is not None:
            return self.LANGSMITH_HIDE_CONTENT
        return self.APP_ENV == "prod"

    @property
    def database_url(self) -> URL | None:
        """DB 접속 정보가 모두 설정된 경우에만 SQLAlchemy URL을 반환한다.

        LangGraph Postgres checkpointer가 psycopg3 전용이라 SQLAlchemy도 같은 드라이버를 쓴다.
        URL.create는 비밀번호의 특수문자를 이스케이프한다.
        """
        if not (
            self.POSTGRES_HOST
            and self.POSTGRES_USER
            and self.POSTGRES_PASSWORD
            and self.POSTGRES_DB
        ):
            return None
        return URL.create(
            "postgresql+psycopg",
            username=self.POSTGRES_USER,
            password=self.POSTGRES_PASSWORD.get_secret_value(),
            host=self.POSTGRES_HOST,
            port=self.POSTGRES_PORT,
            database=self.POSTGRES_DB,
            query={"sslmode": self.POSTGRES_SSLMODE},
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
