from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import AgentRegistry, agent_registry
from app.core.config import Settings, get_settings
from app.db import Database, database
from app.repositories.health_repository import HealthRepository
from app.repositories.product_repository import ProductRepository
from app.services.agent_service import AgentService
from app.services.health_service import HealthService
from app.services.product_service import ProductService

SettingsDep = Annotated[Settings, Depends(get_settings)]


# --- Database ---------------------------------------------------------------


async def get_database() -> Database:
    return database


DatabaseDep = Annotated[Database, Depends(get_database)]


async def get_db_session(db: DatabaseDep) -> AsyncIterator[AsyncSession]:
    """요청 단위 세션/트랜잭션. DB 미설정이면 DatabaseNotConfiguredError(503)."""
    async for session in db.session():
        yield session


DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]


async def get_optional_db_session(db: DatabaseDep) -> AsyncIterator[AsyncSession | None]:
    if not db.configured:
        yield None
        return
    async for session in db.session():
        yield session


# --- Health -----------------------------------------------------------------


async def get_health_service(
    settings: SettingsDep,
    session: Annotated[AsyncSession | None, Depends(get_optional_db_session)],
) -> HealthService:
    repository = HealthRepository(session) if session is not None else None
    return HealthService(settings, repository)


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]


# --- Products ---------------------------------------------------------------


async def get_product_service(session: DbSessionDep) -> ProductService:
    return ProductService(ProductRepository(session))


ProductServiceDep = Annotated[ProductService, Depends(get_product_service)]


# --- Agents -----------------------------------------------------------------


async def get_agent_registry() -> AgentRegistry:
    return agent_registry


AgentRegistryDep = Annotated[AgentRegistry, Depends(get_agent_registry)]


async def get_agent_service(registry: AgentRegistryDep, settings: SettingsDep) -> AgentService:
    # LLM 트레이싱(LangSmith/Langfuse) 연동 시 콜백 핸들러를 callbacks=[...]로 넘긴다.
    return AgentService(registry, settings, callbacks=())


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]
