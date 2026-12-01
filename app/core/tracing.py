"""LangSmith 트레이싱.

- 서비스 전체가 LangSmith API 키 1개, 프로젝트 1개를 쓴다.
  End-User 구분은 run metadata(user_id)로 한다.
- SDK의 환경변수 자동 인식(LANGSMITH_TRACING 등)에 기대지 않고 Settings 값으로
  Client/Tracer를 만든다 (pydantic-settings는 .env 값을 os.environ에 넣지 않는다).
"""

import logging

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tracers.langchain import LangChainTracer, wait_for_all_tracers
from langsmith import Client

from app.core.config import Settings

logger = logging.getLogger(__name__)


class Tracing:
    """LangSmith Client 홀더. lifespan에서 configure / shutdown 한다."""

    def __init__(self) -> None:
        self._client: Client | None = None
        self._project: str | None = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @property
    def client(self) -> Client | None:
        return self._client

    def configure(self, settings: Settings) -> None:
        self._client = None
        self._project = None
        if not settings.LANGSMITH_TRACING:
            logger.info("LangSmith tracing disabled")
            return
        if settings.LANGSMITH_API_KEY is None:
            logger.warning("LANGSMITH_API_KEY is missing; LangSmith tracing disabled")
            return

        hide = settings.langsmith_hide_content
        self._client = Client(
            api_key=settings.LANGSMITH_API_KEY.get_secret_value(),
            api_url=settings.LANGSMITH_ENDPOINT,
            hide_inputs=hide,
            hide_outputs=hide,
            tracing_sampling_rate=settings.LANGSMITH_SAMPLING_RATE,
        )
        self._project = settings.langsmith_project
        logger.info(
            "LangSmith tracing enabled",
            extra={
                "project": self._project,
                "hide_content": hide,
                "sampling_rate": settings.LANGSMITH_SAMPLING_RATE,
            },
        )

    def callbacks(self) -> list[BaseCallbackHandler]:
        """실행 1건에 붙일 콜백. 비활성이면 빈 리스트. tags/metadata는 RunnableConfig로 전달된다."""
        if self._client is None:
            return []
        return [LangChainTracer(project_name=self._project, client=self._client)]

    def shutdown(self) -> None:
        """종료 전에 아직 전송되지 않은 트레이스를 보낸다 (K8s 종료 시 유실 방지)."""
        if self._client is None:
            return
        wait_for_all_tracers()
        self._client.flush()


tracing = Tracing()
