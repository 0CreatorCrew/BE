import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from secrets import token_urlsafe

import anyio
from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.agents import agent_registry
from app.agents.memory import open_memory
from app.api import health
from app.api.deps import build_capa_agent_service
from app.api.errors import register_exception_handlers
from app.api.middleware import REQUEST_ID_HEADER, RequestLoggingMiddleware
from app.api.v1 import demo
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.embeddings import get_embedder
from app.core.logging_config import configure_logging
from app.core.tracing import tracing
from app.db import database, vector_database
from app.schemas.error import ErrorResponse
from app.services.agent_service import AgentService
from app.services.capa_agent_service import capa_runs, watch_capa_actions
from app.services.chat_service import chat_turns
from app.services.rca_service import rca_runs

logger = logging.getLogger(__name__)

# 이 환경에서만 /docs, /redoc, /openapi.json 노출
SHOW_DOCS_IN = {"local", "dev"}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    capa_watch: asyncio.Task[None] | None = None
    # uvicorn.run(app)처럼 앱 import 후 uvicorn이 로깅을 다시 설정하는 경우에도 우리 설정이 이기도록
    configure_logging(settings)
    tracing.configure(settings)
    if settings.database_url is not None:
        database.connect(settings.database_url)
    else:
        logger.warning("POSTGRES_* settings are missing; starting without a database")
    if settings.qdrant_configured:
        vector_database.connect(
            settings.QDRANT_URL,
            settings.QDRANT_API_KEY.get_secret_value(),
            timeout=settings.QDRANT_TIMEOUT_SECONDS,
        )
        try:
            # 모델 로드(첫 기동 시 다운로드 포함)는 블로킹이라 스레드에서. 실패해도 기동은 계속한다.
            await anyio.to_thread.run_sync(get_embedder)
        except Exception:
            logger.exception("Failed to load embedding model")
    else:
        logger.warning("QDRANT_* settings are missing; starting without a vector store")
    try:
        async with open_memory(settings) as memory:
            await agent_registry.load_all()
            agent_registry.attach_memory(memory.checkpointer, memory.store)
            if settings.database_url is not None:
                # CAPA 조치가 모두 완료되면 유효성 평가를 시작한다
                agent_service = AgentService(
                    agent_registry, settings, tracing_callbacks=tracing.callbacks
                )
                capa_watch = asyncio.create_task(
                    watch_capa_actions(build_capa_agent_service(database, agent_service, settings))
                )
            yield
    finally:
        if capa_watch is not None:
            capa_watch.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await capa_watch
        # 남은 RCA·CAPA 실행을 cancelled로 기록하고 남은 채팅 턴을 닫은 뒤 DB 연결을 닫는다.
        await rca_runs.cancel_all()
        await capa_runs.cancel_all()
        await chat_turns.cancel_all()
        tracing.shutdown()
        await database.disconnect()
        await vector_database.disconnect()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        debug=settings.DEBUG,
        lifespan=lifespan,
        openapi_url="/openapi.json" if settings.APP_ENV in SHOW_DOCS_IN else None,
    )

    if settings.SESSION_SECRET is None and settings.APP_ENV != "local":
        raise ValueError("SESSION_SECRET is required in dev and prod")
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.SESSION_SECRET.get_secret_value()
        if settings.SESSION_SECRET
        else token_urlsafe(32),
        max_age=8 * 60 * 60,
        https_only=settings.APP_ENV == "prod",
    )

    if settings.CORS_ORIGINS:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.CORS_ORIGINS,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            # 프론트가 응답의 요청 ID를 읽어 문의 시 전달할 수 있게
            expose_headers=[REQUEST_ID_HEADER],
        )
    # 마지막에 추가한 미들웨어가 가장 바깥 → CORS preflight까지 모든 요청을 기록
    app.add_middleware(RequestLoggingMiddleware)

    register_exception_handlers(app)
    app.include_router(health.router)
    # FastAPI 기본 422(HTTPValidationError)는 실제 응답과 모양이 달라 바꿔 적는다
    invalid_input = {
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": ErrorResponse,
            "description": "입력값이 올바르지 않음",
        }
    }
    app.include_router(api_router, prefix=settings.API_V1_PREFIX, responses=invalid_input)
    if settings.APP_ENV in SHOW_DOCS_IN:  # 데이터를 지우는 시연용 API라 운영에는 없다
        app.include_router(demo.router, prefix=settings.API_V1_PREFIX, responses=invalid_input)

    return app


app = create_app()
