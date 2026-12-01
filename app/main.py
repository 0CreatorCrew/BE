import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agents import agent_registry
from app.agents.memory import open_checkpointer, open_store
from app.api import health
from app.api.errors import register_exception_handlers
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.db import database

logger = logging.getLogger(__name__)

# 이 환경에서만 /docs, /redoc, /openapi.json 노출
SHOW_DOCS_IN = {"local", "dev"}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.database_url is not None:
        database.connect(settings.database_url)
    else:
        logger.warning("POSTGRES_* settings are missing; starting without a database")
    try:
        async with open_checkpointer(settings) as checkpointer, open_store(settings) as store:
            await agent_registry.load_all()
            agent_registry.attach_memory(checkpointer, store)
            yield
    finally:
        await database.disconnect()


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        debug=settings.DEBUG,
        lifespan=lifespan,
        openapi_url="/openapi.json" if settings.APP_ENV in SHOW_DOCS_IN else None,
    )

    if settings.CORS_ORIGINS:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.CORS_ORIGINS,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(api_router, prefix=settings.API_V1_PREFIX)

    return app


app = create_app()
