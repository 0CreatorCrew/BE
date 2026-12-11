from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from app.core.llm_models import (
    TASK_TIERS,
    AllModelEnum,
    ModelPrice,
    ModelSpec,
    ModelTask,
    ModelTier,
    OpenAIModelName,
    ReasoningEffort,
)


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
    SESSION_SECRET: SecretStr | None = Field(default=None, min_length=32)
    CORS_ORIGINS: list[str] = []

    # Logging. 배포(EKS)는 LOG_FORMAT=json.
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    LOG_FORMAT: Literal["text", "json"] = "text"

    # LLM / Agent
    OPENAI_API_KEY: SecretStr | None = None
    DEFAULT_MODEL: OpenAIModelName = OpenAIModelName.GPT_6_LUNA
    # 작업 등급별 모델 (app/core/llm_models.TASK_TIERS). 비우면 DEFAULT_MODEL.
    MODEL_LIGHT: OpenAIModelName | None = None
    MODEL_STANDARD: OpenAIModelName | None = None
    MODEL_TOOL: OpenAIModelName | None = None
    MODEL_HEAVY: OpenAIModelName | None = None
    # 등급별 reasoning effort. 비우면 모델 기본값.
    MODEL_LIGHT_REASONING_EFFORT: ReasoningEffort | None = None
    MODEL_STANDARD_REASONING_EFFORT: ReasoningEffort | None = None
    MODEL_TOOL_REASONING_EFFORT: ReasoningEffort | None = None
    MODEL_HEAVY_REASONING_EFFORT: ReasoningEffort | None = None
    # 작업 하나만 다른 모델로 (실험·롤백용). JSON: {"chat.respond": "gpt-6-luna"}.
    # 모델만 바꾸고 reasoning effort는 그 작업 등급의 값을 쓴다.
    MODEL_TASK_OVERRIDES: dict[ModelTask, OpenAIModelName] = {}
    # LLM API 오류(429·5xx·타임아웃) 재시도 횟수.
    LLM_MAX_RETRIES: int = Field(default=2, ge=0, le=10)
    # 추정 비용 계산용 단가 (USD / 1M 토큰). JSON: {"gpt-6-luna": {"input": 0.1, "output": 0.5}}.
    # 단가가 없는 모델을 쓴 실행은 cost_usd가 null이다.
    MODEL_PRICING: dict[OpenAIModelName, ModelPrice] = {}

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

    # RCA Agent. 가설 하나의 5 Why에서 부를 수 있는 툴 호출 수, 동시에 도는 5 Why 수,
    # running으로 남은 실행을 실패로 볼 시간(워커가 죽은 경우).
    RCA_MAX_TOOL_CALLS_PER_HYPOTHESIS: int = Field(default=10, ge=1, le=30)
    RCA_MAX_CONCURRENCY: int = Field(default=3, ge=1, le=8)
    RCA_RUN_TIMEOUT_SECONDS: int = Field(default=900, ge=60)
    # 진행 SSE(GET /rca/{id}/events)가 DB의 진행 기록을 확인하는 간격(초).
    RCA_PROGRESS_POLL_SECONDS: float = Field(default=1.0, gt=0, le=10)

    # CAPA Agent. 조치 한 건(원인 × 조치 유형 × 단계)을 쓰는 동안 부를 수 있는 툴 호출 수,
    # 동시에 쓰는 조치 수.
    CAPA_MAX_TOOL_CALLS_PER_ACTION: int = Field(default=6, ge=1, le=20)
    CAPA_MAX_CONCURRENCY: int = Field(default=3, ge=1, le=8)
    # 진행 기록 없이 이만큼 지난 running 실행을 실패로 본다(워커가 죽은 경우).
    # 전체 경과 시간이 아니다.
    CAPA_RUN_TIMEOUT_SECONDS: int = Field(default=600, ge=60)

    # 물어보기(Chat). 질문 하나의 툴 호출 한도, 배치 비교 표에 넣을 같은 제품·공정 최근 배치 수.
    CHAT_MAX_TOOL_CALLS: int = Field(default=8, ge=1, le=20)
    CHAT_MAX_REFERENCE_BATCHES: int = Field(default=200, ge=10, le=1000)
    # 대화 압축: 대화가 이 토큰 수(근사)를 넘으면 최근 CHAT_MEMORY_KEEP_TURNS턴만 남기고 요약.
    CHAT_MEMORY_MAX_TOKENS: int = Field(default=3000, ge=500, le=50000)
    CHAT_MEMORY_KEEP_TURNS: int = Field(default=3, ge=1, le=20)

    # 알림 SSE(GET /notifications/events)가 DB에서 새 알림을 확인하는 간격(초).
    NOTIFICATION_POLL_SECONDS: float = Field(default=2.0, gt=0, le=10)

    # 보고서 목록 SSE(GET /incidents/events)가 DB에서 내 목록이 바뀌었는지 확인하는 간격(초).
    INCIDENT_POLL_SECONDS: float = Field(default=2.0, gt=0, le=10)

    # Database (PostgreSQL). 로컬은 compose.yaml의 postgres:18, 배포는 RDS.
    # 값이 하나라도 비어 있으면 DB 없이 기동한다 (DB 의존 API는 503).
    POSTGRES_HOST: str | None = None
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str | None = None
    POSTGRES_PASSWORD: SecretStr | None = None
    POSTGRES_DB: str | None = None
    # RDS는 기본적으로 SSL을 강제하므로 require 이상을 쓴다.
    POSTGRES_SSLMODE: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = "prefer"

    # Vector DB (Qdrant Cloud, 읽기 전용 키). URL/키가 없으면 vector store 없이 기동한다.
    QDRANT_URL: str | None = None
    QDRANT_API_KEY: SecretStr | None = None
    QDRANT_TIMEOUT_SECONDS: int = Field(default=10, gt=0)
    # KGMP 고시(GMP 고시 + 허가·심사 고시) 청크 컬렉션의 alias.
    # 실제 컬렉션(capa_kgmp_<해시>)은 재적재마다 이름이 바뀌고,
    # 적재 쪽이 alias를 새 컬렉션으로 옮긴다.
    QDRANT_COLLECTION_KGMP: str = "capa_kgmp"
    # 규정 검색 최소 점수(코사인). 비우면 거르지 않는다. 이보다 낮으면 '문헌 결과 없음'으로 본다.
    KGMP_SEARCH_MIN_SCORE: float | None = Field(default=None, ge=0, le=1)
    # 수율 일탈 원인 논문 청크 컬렉션의 alias (영어 논문). KGMP와 같은 임베딩 모델로 적재되어 있다.
    QDRANT_COLLECTION_REASON: str = "capa_reason"
    # 논문 검색 최소 점수(코사인). 비우면 거르지 않는다. 점수가 0.9대에 몰려 KGMP 값과 따로 둔다.
    REASON_SEARCH_MIN_SCORE: float | None = Field(default=None, ge=0, le=1)
    # 사내 SOP(타정 수율 일탈 대응 표준작업절차서) 청크 컬렉션의 alias. 같은 임베딩 모델.
    QDRANT_COLLECTION_SOP: str = "capa_sop"
    # SOP 검색 최소 점수(코사인). 비우면 거르지 않는다.
    SOP_SEARCH_MIN_SCORE: float | None = Field(default=None, ge=0, le=1)

    # 쿼리 임베딩 (onnxruntime CPU). 컬렉션 적재에 쓴 모델과 반드시 같아야 한다.
    EMBEDDING_MODEL: str = "intfloat/multilingual-e5-small"
    # HF 레포 안의 FP32 ONNX 파일 경로
    EMBEDDING_ONNX_FILE: str = "onnx/model.onnx"
    # tokenizer.json과 ONNX 파일을 미리 받아둔 디렉터리(배포 이미지용). 없으면 HF 캐시로 다운로드.
    EMBEDDING_MODEL_DIR: str | None = None
    # onnxruntime intra-op 스레드 수. None이면 ORT 기본값(물리 코어 수).
    EMBEDDING_THREADS: int | None = Field(default=None, gt=0)

    @property
    def qdrant_configured(self) -> bool:
        return bool(self.QDRANT_URL and self.QDRANT_API_KEY)

    @property
    def available_models(self) -> set[AllModelEnum]:
        """API 키가 설정된 프로바이더의 모델만 허용한다."""
        models: set[AllModelEnum] = set()
        if self.OPENAI_API_KEY:
            models.update(OpenAIModelName)
        return models

    def tier_spec(self, tier: ModelTier) -> ModelSpec:
        name = tier.value.upper()
        model = getattr(self, f"MODEL_{name}") or self.DEFAULT_MODEL
        return ModelSpec(model, getattr(self, f"MODEL_{name}_REASONING_EFFORT"))

    @property
    def model_routes(self) -> dict[ModelTask, ModelSpec]:
        """작업 → 모델 프로필. 서버가 정하며 요청으로 바꿀 수 없다."""
        routes: dict[ModelTask, ModelSpec] = {}
        for task, tier in TASK_TIERS.items():
            spec = self.tier_spec(tier)
            if override := self.MODEL_TASK_OVERRIDES.get(task):
                spec = ModelSpec(override, spec.reasoning_effort)
            routes[task] = spec
        return routes

    @model_validator(mode="after")
    def _routed_models_available(self) -> Self:
        """API 키가 있는 프로바이더가 있는데 그 밖의 모델로 라우팅하면 기동하지 않는다."""
        available = self.available_models
        if available:
            missing = {str(s.model) for s in self.model_routes.values()} - set(map(str, available))
            if missing:
                raise ValueError(f"API 키가 설정되지 않은 모델로 라우팅함: {sorted(missing)}")
        return self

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
